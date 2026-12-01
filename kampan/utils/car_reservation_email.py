"""แจ้งเตือนอีเมลของระบบจองรถออนไลน์

notify() คำนวณผู้รับตามเหตุการณ์แล้วส่ง job เข้าคิว (ส่งเฉพาะ id/string ไม่ส่ง document)
"""

import logging
import pathlib

from flask import current_app, has_app_context, has_request_context, url_for
from flask_login import current_user
from jinja2 import Environment, FileSystemLoader, TemplateError
from jinja2.sandbox import SandboxedEnvironment
from rq import Retry

from kampan import models
from kampan.web import redis_rq

from . import config, email_utils, car_reservation_flow, template_filters
from . import notifications as utils_notifications

logger = logging.getLogger(__name__)

# ชื่อระบบที่แสดงที่หัวอีเมล (แทนชื่อ DIIS INVENTORY ของระบบอื่น)
APP_NAME = "ระบบจองรถ"

EVENTS = (
    "submitted",
    "approved",
    "active",
    "denied",
    "cancel_requested",
    "cancelled",
    "completed",
    "close_disputed",
    "vehicle_count_reduced",
)

# template ของระบบ (fallback) อยู่ในไฟล์ ส่วน template ที่แอดมินองค์กรแก้ได้
# ต้อง render ด้วย sandbox เท่านั้น กัน SSTI
_TEMPLATE_DIR = (
    pathlib.Path(__file__).resolve().parent.parent / "web" / "templates" / "email"
)
_env = Environment(
    loader=FileSystemLoader(_TEMPLATE_DIR), trim_blocks=True, lstrip_blocks=True
)


def _division_heads(reservation):
    if reservation.division is None:
        return []
    return [
        member.user
        for member in models.OrganizationUserRole.objects(
            organization=reservation.organization,
            status="active",
            roles="head",
            division=reservation.division,
        )
        if member.user is not None and member.user != reservation.creator
    ]


def _role_members(reservation, role):
    return car_reservation_flow.members_with_role(reservation.organization, role)


def _drivers_of(reservation):
    """พขร. ของทุกชุดในคำขอ ไม่ซ้ำ (เรียงตามชุด)"""
    drivers = []
    for driver in reservation.drivers:
        if driver not in drivers:
            drivers.append(driver)
    return drivers


def people_for(reservation, event):
    """ผู้ใช้ที่ต้องรู้เหตุการณ์นี้ (ใช้ทั้งอีเมลและแจ้งเตือนในระบบ)

    คำขอหลายคันมี พขร. หลายคน: เหตุการณ์ที่ถึง พขร. ส่งถึงทุกคน ส่วน completed ส่งถึงผู้ขอครั้งเดียว
    (view เรียกเมื่อชุดสุดท้ายปิดงาน)
    """
    if event == "submitted":
        people = _division_heads(reservation)
    elif event == "approved":
        key = car_reservation_flow.current_step_key(reservation)
        people = _role_members(reservation, key) if key else []
    elif event == "active":
        people = [reservation.creator, *_drivers_of(reservation)]
    elif event == "denied":
        people = [reservation.creator]
    elif event == "cancel_requested":
        people = _role_members(reservation, "dispatcher")
    elif event == "cancelled":
        people = [reservation.creator, *_drivers_of(reservation)]
    elif event == "completed":
        people = [reservation.creator]
    elif event == "close_disputed":
        people = _role_members(reservation, "dispatcher")
    elif event == "driver_assigned":
        people = _drivers_of(reservation)
    elif event == "vehicle_count_reduced":
        people = [reservation.creator]
    elif event == "edited":
        people = _division_heads(reservation)
    else:
        people = []
    return people


_REQUESTER_EVENTS = ("active", "denied", "cancelled", "completed", "vehicle_count_reduced")


def recipients_for(reservation, event, actor=None):
    """อีเมลผู้รับของเหตุการณ์ (ไม่ซ้ำ ข้ามคนไม่มีอีเมลและคนที่ทำ action เอง) เรียงตามลำดับที่พบ"""
    people = people_for(reservation, event)
    if event in _REQUESTER_EVENTS and car_reservation_flow.created_on_behalf(
        reservation
    ):
        # ผู้จัดรถที่สร้างแทนไม่ใช่ผู้ใช้รถ: ฝั่งผู้ขอส่งหาผู้ติดต่อเท่านั้น
        people = [person for person in people if person != reservation.creator]
        requester_told = True
    else:
        requester_told = reservation.creator in people

    actor_email = getattr(actor, "email", None)
    candidates = [getattr(person, "email", None) for person in people]
    # ผู้ติดต่อรับแจ้งสถานะได้รับทุกอีเมลที่ส่งถึงผู้ขอ
    if requester_told:
        candidates.append(reservation.contact_email)
    emails = []
    for email in candidates:
        if email and email != actor_email and email not in emails:
            emails.append(email)
    return emails


def settle_stuck_completion(reservation):
    """ซ่อมคำขอที่ค้างเป็น active ทั้งที่ทุกชุดปิดแล้ว (ดู complete_if_all_closed) แล้วส่งอีเมล "completed" ที่ตกหล่น

    เรียกตอนเปิดหน้า: ไม่ทำให้หน้าล้มถ้าส่งอีเมลไม่ได้ คืน True ถ้าการเรียกนี้เป็นตัวที่พลิกสถานะ
    """
    if not car_reservation_flow.complete_if_all_closed(reservation):
        return False
    try:
        notify(reservation, "completed", actor=SYSTEM)
    except Exception:
        logger.exception("completed notification failed for reservation %s", reservation.id)
    return True


# ระบบทำเอง (เช่นซ่อมคำขอที่ค้างตอนมีคนเปิดหน้า): ผู้ที่เปิดหน้าไม่ใช่คนทำ action
SYSTEM = object()


def _current_actor(actor):
    if actor is SYSTEM:
        return None
    if actor is None and has_request_context() and current_user.is_authenticated:
        return current_user._get_current_object()
    return actor


def notify(reservation, event, actor=None):
    actor = _current_actor(actor)
    _notify_in_app(reservation, event, actor)

    recipients = recipients_for(reservation, event, actor)
    if not recipients:
        return []
    host_url = email_utils.get_host_url(current_app.config)
    # ส่งค่าตัวแปร ณ ตอนเกิดเหตุการณ์ไปด้วย อีเมลจึงไม่เล่าสถานะที่เปลี่ยนไปแล้วตอน worker ทำงาน
    variables = template_variables(reservation, host_url)
    jobs = []
    try:
        # หนึ่ง job ต่อผู้รับ: retry แล้วไม่ส่งซ้ำให้คนที่ได้ไปแล้ว
        for recipient in recipients:
            jobs.append(
                redis_rq.redis_queue.queue.enqueue(
                    send_car_reservation_email,
                    args=(str(reservation.id), event, recipient, host_url, variables),
                    retry=Retry(max=3, interval=RETRY_INTERVALS),
                    timeout=600,
                    job_timeout=600,
                )
            )
    except Exception:
        # การกระทำบันทึกไปแล้ว: คิวอีเมลล่มต้องไม่กลายเป็น 500 ที่ทำให้ผู้ใช้กดซ้ำ
        logger.exception("cannot enqueue car reservation email %s for %s", event, reservation.id)
    return jobs


# หัวข้อแจ้งเตือนในระบบของแต่ละเหตุการณ์
IN_APP_TITLES = {
    "submitted": "มีคำขอใช้รถรอการอนุมัติ",
    "approved": "มีคำขอใช้รถรอการอนุมัติ",
    "active": "คำขอใช้รถได้รับการอนุมัติ",
    "denied": "คำขอใช้รถไม่ได้รับการอนุมัติ",
    "cancel_requested": "มีคำขอยกเลิกการใช้รถ",
    "cancelled": "คำขอใช้รถถูกยกเลิก",
    "completed": "ปิดงานเที่ยวรถแล้ว",
    "close_disputed": "ผู้ขอโต้แย้งการปิดงาน",
    "driver_assigned": "คุณได้รับมอบหมายงานขับรถ",
    "vehicle_count_reduced": "ผู้จัดรถจัดรถให้น้อยกว่าที่ขอ",
    "edited": "คำขอใช้รถที่รออนุมัติถูกแก้ไข",
}


# หัวข้อที่ผู้ทำ action เห็นในแจ้งเตือนของตัวเอง (driver_assigned เกิดพร้อมการอนุมัติ จึงไม่บันทึกซ้ำ)
OWN_ACTION_TITLES = {
    "submitted": "คุณยื่นคำขอใช้รถแล้ว",
    "approved": "คุณอนุมัติคำขอใช้รถแล้ว",
    "active": "คุณอนุมัติคำขอใช้รถแล้ว",
    "denied": "คุณไม่อนุมัติคำขอใช้รถ",
    "cancel_requested": "คุณขอยกเลิกการใช้รถแล้ว",
    "cancelled": "คุณยกเลิกคำขอใช้รถแล้ว",
    "completed": "คุณปิดงานเที่ยวรถแล้ว",
    "close_disputed": "คุณโต้แย้งการปิดงานแล้ว",
    "vehicle_count_reduced": "คุณจัดรถน้อยกว่าที่ผู้ขอขอ",
}


def notify_in_app(reservation, event, actor=None):
    """แจ้งเตือนในระบบอย่างเดียว (driver_assigned ไม่มีอีเมล)"""
    _notify_in_app(reservation, event, _current_actor(actor))


def _notify_in_app(reservation, event, actor):
    common = dict(
        module="car_reservation",
        event=event,
        ref=reservation,
        message=reservation.location,
        url=url_for(
            "car_reservation.requests.detail",
            request_id=reservation.id,
            organization_id=reservation.organization.id,
        ),
    )
    utils_notifications.send(
        reservation.organization,
        people_for(reservation, event),
        title=IN_APP_TITLES[event],
        actor=actor,
        **common,
    )
    if event == "approved" and not car_reservation_flow.created_on_behalf(reservation):
        # ผ่านขั้นกลาง: status ยังไม่เปลี่ยน ผู้ขอจึงรู้ทาง in-app อย่างเดียว ไม่ส่งอีเมล
        utils_notifications.send(
            reservation.organization,
            [reservation.creator],
            title=f"คำขอใช้รถผ่านขั้น{reservation.step_approvals[-1].label}แล้ว",
            actor=actor,
            **{**common, "event": "step_passed"},
        )
    if actor is not None and event in OWN_ACTION_TITLES:
        utils_notifications.record_own_action(
            reservation.organization, actor, title=OWN_ACTION_TITLES[event], **common
        )


_COMMENT_ACTIONS = (
    "denied",
    "cancel_requested",
    "cancelled",
    "close_disputed",
    "vehicle_count_reduced",
)


def _latest_comment(reservation):
    for log in reversed(reservation.audit_logs):
        if log.action in _COMMENT_ACTIONS and log.comment:
            return log.comment
    return "-"


def _requested_vehicle_count(reservation):
    """จำนวนรถที่ผู้ขอขอ: ถ้าผู้จัดรถเคยลดจำนวน ใช้ค่าเดิมในประวัติ ไม่งั้นตามใบขอ"""
    for log in reversed(reservation.audit_logs):
        if log.action == "vehicle_count_reduced":
            for change in log.changes:
                if change.field == "vehicle_count":
                    return int(change.old)
    return models.car_reservations.required_vehicle_count(reservation)


def _feedback_links(reservation, host_url):
    """หน้าประเมินสาธารณะของรถแต่ละคัน เลือกเที่ยวนี้เป็นค่าตั้งต้น (ว่างถ้ายังไม่จัดรถ)"""
    return [
        {
            "car_plate": assignment.car.license_plate,
            "url": (
                f"{host_url}/car_reservation/cars/{assignment.car.id}/feedback"
                f"?reservation_id={reservation.id}"
            ),
        }
        for assignment in reservation.assignments
        if assignment.car is not None
    ]


def template_variables(reservation, host_url):
    """ตัวแปรที่ใช้ใน {{ ... }} ของอีเมลระบบจองรถ (ต้องตรง EMAIL_TEMPLATE_VARIABLES)

    car_plate / driver_name คั่นด้วย ", " ตามลำดับชุด (คันเดียวได้ค่าเดียวเหมือนเดิม)
    feedback_url = ลิงก์ของรถคันแรก (ไว้ใช้กับ template ที่เขียนไว้แล้ว) feedback_links = ทุกคัน
    """
    step_key = car_reservation_flow.current_step_key(reservation)
    feedback_links = _feedback_links(reservation, host_url)
    return {
        "organization_name": reservation.organization.name,
        "requester_name": reservation.creator.get_name(),
        "contact_name": reservation.contact_name or reservation.creator.get_name(),
        "request_type_label": dict(models.car_reservations.RESERVATION_TYPES)[
            reservation.request_type
        ],
        "destination": reservation.location,
        "departure": template_filters.format_thai_datetime_short_month(
            reservation.departure_datetime
        ),
        "return_at": template_filters.format_thai_datetime_short_month(
            reservation.return_datetime
        ),
        "status_label": dict(models.car_reservations.RESERVATION_STATUS)[
            reservation.status
        ],
        "step_label": car_reservation_flow.step_label(step_key) if step_key else "-",
        "car_plate": ", ".join(car.license_plate for car in reservation.cars),
        "driver_name": ", ".join(driver.get_name() for driver in reservation.drivers),
        "requested_vehicle_count": _requested_vehicle_count(reservation),
        "assigned_vehicle_count": len(reservation.assignments),
        "reason": reservation.request_reason,
        "comment": _latest_comment(reservation),
        "request_url": (
            f"{host_url}/car_reservation/requests/{reservation.id}"
            f"?organization_id={reservation.organization.id}"
        ),
        "feedback_url": feedback_links[0]["url"] if feedback_links else "",
        "feedback_links": feedback_links,
    }


_sandbox = SandboxedEnvironment()


def _render_custom(reservation, event, variables):
    email_template = reservation.organization.get_default_email_template(
        f"car_reservation_{event}"
    )
    if email_template is None:
        return None
    try:
        return (
            _sandbox.from_string(email_template.subject).render(variables),
            _sandbox.from_string(email_template.body).render(variables),
        )
    except TemplateError:
        # แอดมินแก้ template ผิดไวยากรณ์ หรือเรียกสิ่งที่ sandbox ห้าม: ใช้ข้อความของระบบแทน
        logger.warning(
            "car reservation email template %s cannot be rendered",
            email_template.id,
            exc_info=True,
        )
        return None


def _render_file(event, variables):
    module = _env.get_template(f"car_reservation/{event}.html").make_module(variables)
    return module.subject, str(module).strip()


class EmailNotSent(Exception):
    """SMTP ไม่รับอีเมล: ให้ job ล้มเพื่อให้ RQ retry"""


RETRY_INTERVALS = [60, 300, 900]


def send_car_reservation_email(request_id, event, recipient, host_url, variables=None):
    if event not in EVENTS:
        raise ValueError(f"unknown car reservation email event: {event}")
    reservation = models.CarReservation.objects(id=request_id).first()
    if reservation is None:
        logger.warning("car reservation %s not found for email", request_id)
        return False

    variables = variables or template_variables(reservation, host_url)
    subject, body = _render_custom(reservation, event, variables) or _render_file(
        event, variables
    )

    setting = current_app.config if has_app_context() else config.get_settings()
    smtp = email_utils.PSUSMTP(setting)
    if not smtp.login():
        raise EmailNotSent(f"cannot login to smtp for {event} of {request_id}")
    try:
        sent = smtp.send_email(recipient, subject, body, html=True, app_name=APP_NAME)
    finally:
        smtp.quit()
    if not sent:
        raise EmailNotSent(f"smtp refused {event} of {request_id}")
    return True
