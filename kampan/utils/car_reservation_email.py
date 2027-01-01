"""แจ้งเตือนอีเมลของระบบจองรถออนไลน์

notify() คำนวณผู้รับตามเหตุการณ์แล้วส่ง job เข้าคิว (ส่งเฉพาะ id/string ไม่ส่ง document)
"""

import logging
import pathlib

from flask import current_app, has_app_context, has_request_context, url_for
from flask_login import current_user
from jinja2 import Environment, FileSystemLoader, TemplateError
from jinja2.sandbox import SandboxedEnvironment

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
    "time_changed",
    "inserted",
    "reimbursement_sent",
    "reimbursement_completed",
)

# เรื่องภายในระหว่างผู้จัดรถกับการเงิน: ผู้ติดต่อของคำขอไม่ได้อีเมล แม้ผู้ขอเป็นผู้รับในฐานะการเงินหรือผู้ส่งเบิก
INTERNAL_EVENTS = ("reimbursement_sent", "reimbursement_completed")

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


# เหตุการณ์ที่บอกผลของคำขอที่ยังดำเนินการอยู่ ต้องไม่ถึงผู้ขอก่อนที่เขาจะเห็นความคืบหน้า
PROGRESS_REVEALING_EVENTS = ("active", "vehicle_count_reduced")


def people_for(reservation, event):
    """ผู้ใช้ที่ต้องรู้เหตุการณ์นี้ (อีเมลใช้ตรง ๆ ส่วนแจ้งเตือนในระบบผ่าน in_app_people_for)

    คำขอหลายคันมี พขร. หลายคน: เหตุการณ์ที่ถึง พขร. ส่งถึงทุกคน ส่วน completed ส่งถึงผู้ขอครั้งเดียว
    (view เรียกเมื่อชุดสุดท้ายปิดงาน)
    """
    if event == "submitted":
        people = _division_heads(reservation)
    elif event == "approved":
        key = car_reservation_flow.current_step_key(reservation)
        people = _role_members(reservation, key) if key else []
    elif event in ("active", "time_changed", "inserted"):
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
    elif event in ("reimbursement_sent", "reimbursement_cancelled"):
        people = _role_members(reservation, "finance")
    elif event == "reimbursement_completed":
        people = [reservation.reimbursement_sent_by]
    else:
        people = []
    if event in PROGRESS_REVEALING_EVENTS and not car_reservation_flow.can_see_progress(
        reservation, reservation.creator
    ):
        # ผู้ขอยังไม่เห็นความคืบหน้า: เหตุการณ์ที่เปิดเผยผลไม่ถึงผู้ขอ (และผู้ติดต่อ เพราะ recipients_for ตามผู้ขอ)
        people = [person for person in people if person != reservation.creator]
    return people


def in_app_people_for(reservation, event):
    """ผู้รับแจ้งเตือนในระบบ ต่างจากอีเมลสองเรื่อง: เรื่องที่รออนุมัติถึงเฉพาะคนที่ถูกเลือกให้ขั้นปัจจุบัน
    (อีเมลยังถึงทุกคนใน role) และการโต้แย้งเวลาของใบที่ส่งเบิกแล้วถึงการเงินด้วย (อีเมลถึงผู้จัดรถอย่างเดียว)
    """
    if event in ("approved", "approver_changed"):
        approver = car_reservation_flow.current_approver(reservation)
        return [approver] if approver else []
    people = people_for(reservation, event)
    if event == "close_disputed" and reservation.reimbursement_sent_at is not None:
        # ใบที่ส่งเบิกแล้ว: การเงินต้องรู้ว่าเวลาที่ใช้คิดเงินถูกโต้แย้ง
        people = [*people, *_role_members(reservation, "finance")]
    return people


def recipients_for(reservation, event):
    """อีเมลผู้รับของเหตุการณ์ (ไม่ซ้ำ ข้ามคนไม่มีอีเมล) เรียงตามลำดับที่พบ"""
    people = people_for(reservation, event)
    emails = []
    for person in people:
        email = getattr(person, "email", None)
        if email and email not in emails:
            emails.append(email)
    if event in INTERNAL_EVENTS:
        return emails
    # ผู้ติดต่อรับแจ้งสถานะได้รับทุกอีเมลที่ส่งถึงผู้ขอ
    if reservation.creator in people and reservation.contact_email:
        if reservation.contact_email not in emails:
            emails.append(reservation.contact_email)
    return emails


def settle_stuck_completion(reservation):
    """ซ่อมคำขอที่ค้างเป็น active ทั้งที่ทุกชุดปิดแล้ว (ดู complete_if_all_closed) แล้วส่งอีเมล "completed" ที่ตกหล่น

    เรียกตอนเปิดหน้า: ไม่ทำให้หน้าล้มถ้าส่งอีเมลไม่ได้ คืน True ถ้าการเรียกนี้เป็นตัวที่พลิกสถานะ
    """
    if not car_reservation_flow.complete_if_all_closed(reservation):
        return False
    try:
        notify(reservation, "completed")
    except Exception:
        logger.exception("completed notification failed for reservation %s", reservation.id)
    return True


def notify(reservation, event, actor=None, previous_times=None, inserted=None):
    """previous_times = เวลาเดิม (flow.TripTimes) ของ time_changed และ inserted ที่แก้เวลาด้วย

    inserted = งานแทรก (InsertedJob) ของเหตุการณ์ inserted
    """
    notify_in_app(reservation, event, actor, previous_times=previous_times, inserted=inserted)

    recipients = recipients_for(reservation, event)
    if not recipients:
        return None
    host_url = email_utils.get_host_url(current_app.config)
    job = None
    for emails, variables in email_batches(
        reservation, recipients, template_variables(reservation, host_url, previous_times, inserted), event
    ):
        try:
            # ส่งค่าตัวแปร ณ ตอนเกิดเหตุการณ์ไปด้วย อีเมลจึงไม่เล่าสถานะที่เปลี่ยนไปแล้วตอน worker ทำงาน
            job = redis_rq.redis_queue.queue.enqueue(
                send_car_reservation_email,
                args=(str(reservation.id), event, emails, host_url, variables),
                timeout=600,
                job_timeout=600,
            )
        except Exception:
            # การกระทำบันทึกไปแล้ว: คิวอีเมลล่มต้องไม่กลายเป็น 500 ที่ทำให้ผู้ใช้กดซ้ำ
            logger.exception("cannot enqueue car reservation email %s for %s", event, reservation.id)
    return job


def email_batches(reservation, recipients, variables, event=None):
    """[(อีเมลผู้รับ, ตัวแปร)] ของเหตุการณ์หนึ่ง

    ก่อนถึงวันที่ผู้ขอเห็นรถ (car_reservation_flow.assignment_reveal_date) ผู้ขอและผู้ติดต่อได้อีเมลที่ไม่มีทะเบียนรถ
    และชื่อ พขร. แต่บอกวันที่จะเห็นแทน ส่วนผู้รับอื่น (พขร. ฝ่ายจัดรถ) ได้ข้อมูลครบ
    time_changed และ inserted ส่งถึงผู้ขอก่อนวันนั้นได้ จึงไม่บอกสถานะและจำนวนรถที่จัดด้วย
    """
    if not car_reservation_flow.assignment_hidden_from_requester(reservation):
        return [(recipients, variables)]
    waiting = []
    creator = reservation.creator
    if creator is not None and not car_reservation_flow.can_see_assignment(reservation, creator):
        waiting.append(creator.email)
    waiting.append(reservation.contact_email)
    waiting = [email for email in recipients if email in waiting]
    if not waiting:
        return [(recipients, variables)]
    masked = {
        **variables,
        "car_plate": "",
        "driver_name": "",
        "insert_car_plate": "",
        "assignment_reveal_date": template_filters.format_thai_date(
            car_reservation_flow.assignment_reveal_date(reservation)
        ),
    }
    if event in ("time_changed", "inserted"):
        masked.update(status_label="", step_label="-", assigned_vehicle_count="", feedback_url="", feedback_links=[])
    others = [email for email in recipients if email not in waiting]
    return [(waiting, masked)] + ([(others, variables)] if others else [])


# หัวข้อแจ้งเตือนในระบบของแต่ละเหตุการณ์
IN_APP_TITLES = {
    "submitted": "มีคำขอใช้รถรอการอนุมัติ",
    "approved": "มีคำขอใช้รถรอการอนุมัติ",
    "approver_changed": "มีคำขอใช้รถรอการอนุมัติ",
    "approver_lost": "ผู้อนุมัติไม่ได้ดำรงตำแหน่งแล้ว กรุณาเลือกคนใหม่",
    "active": "คำขอใช้รถได้รับการอนุมัติ",
    "denied": "คำขอใช้รถไม่ได้รับการอนุมัติ",
    "cancel_requested": "มีคำขอยกเลิกการใช้รถ",
    "cancelled": "คำขอใช้รถถูกยกเลิก",
    "completed": "ปิดงานเที่ยวรถแล้ว",
    "close_disputed": "ผู้ขอโต้แย้งการปิดงาน",
    "driver_assigned": "คุณได้รับมอบหมายงานขับรถ",
    "vehicle_count_reduced": "ผู้จัดรถจัดรถให้น้อยกว่าที่ขอ",
    "time_changed": "เวลาเดินทางเปลี่ยน",
    "inserted": "มีงานแทรก",
    "reimbursement_sent": "มีคำขอรอเบิก",
    "reimbursement_cancelled": "ผู้จัดรถยกเลิกการส่งเบิก",
    "reimbursement_completed": "การเงินเบิกแล้ว",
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
    "time_changed": "คุณแก้เวลางานแล้ว",
    "inserted": "คุณแทรกงานแล้ว",
}


def _message_with_reason(place, reason):
    """สถานที่ + เหตุผล ไม่เกินความยาวของ Notification.message (ตัดสถานที่ เหตุผลอยู่ครบ)"""
    if not reason:
        return place
    return _message_with_change(place, f"(เหตุผล: {reason})", separator=" ")


def _message_with_change(place, text, separator=": "):
    text = separator + text
    return place[: models.Notification.message.max_length - len(text)] + text


def _time_change_text(reservation, previous_times):
    times = car_reservation_flow.TripTimes.of(reservation)
    parts = []
    if (previous_times.departure, previous_times.return_) != (times.departure, times.return_):
        parts.append(f"เดิม {previous_times.window} ใหม่ {times.window}")
    if previous_times.pickup_time != times.pickup_time:
        parts.append(f"เวลารับเดิม {previous_times.pickup_time or '-'} ใหม่ {times.pickup_time or '-'}")
    return " · ".join(parts)


def _notice_message(reservation, reason, previous_times, inserted):
    place = inserted.summary if inserted else reservation.location
    if previous_times:
        return _message_with_change(place, _time_change_text(reservation, previous_times))
    if inserted:
        return place[: models.Notification.message.max_length]
    return _message_with_reason(place, reason)


def _notice_of(reservation, event, reason="", previous_times=None, inserted=None):
    return dict(
        module="car_reservation",
        event=event,
        ref=reservation,
        message=_notice_message(reservation, reason, previous_times, inserted),
        url=url_for(
            "car_reservation.requests.detail",
            request_id=reservation.id,
            organization_id=reservation.organization.id,
        ),
    )


def notify_in_app(reservation, event, actor=None, reason="", previous_times=None, inserted=None):
    """แจ้งเตือนในระบบอย่างเดียว (driver_assigned, approver_changed, reimbursement_cancelled ไม่มีอีเมล)"""
    if actor is None and has_request_context() and current_user.is_authenticated:
        actor = current_user._get_current_object()
    common = _notice_of(reservation, event, reason, previous_times, inserted)
    utils_notifications.send(
        reservation.organization,
        in_app_people_for(reservation, event),
        title=IN_APP_TITLES[event],
        actor=actor,
        **common,
    )
    if actor is not None and event in OWN_ACTION_TITLES:
        utils_notifications.record_own_action(
            reservation.organization, actor, title=OWN_ACTION_TITLES[event], **common
        )


def notify_lost_approver(organization, user, lost_roles, division=None):
    """user เพิ่งหลุดจาก lost_roles: แจ้งในระบบถึงคนที่เลือกผู้อนุมัติใหม่ได้ ของคำขอที่ไม่เหลือใครอนุมัติ

    ไม่ส่ง actor: admin ที่ถอดตำแหน่งอาจเป็นคนที่ต้องเลือกใหม่เอง และ send() ข้ามคนที่เป็น actor
    """
    if user is None or not lost_roles:
        return
    for reservation in car_reservation_flow.requests_left_without_approver(
        organization, user, lost_roles, division
    ):
        utils_notifications.send(
            organization,
            car_reservation_flow.approver_choosers(reservation),
            title=IN_APP_TITLES["approver_lost"],
            **_notice_of(reservation, "approver_lost"),
        )


def notify_left_division(organization, org_user, previous):
    """org_user เพิ่งออกจากฝ่าย previous: ถ้าเป็นหัวหน้า เขาไม่ใช่คนเลือกผู้อนุมัติของคำขอฝ่ายนั้นแล้ว"""
    if previous is None or org_user.division == previous:
        return
    if org_user.status == "active" and "head" in org_user.roles:
        notify_lost_approver(organization, org_user.user, {"head"}, previous)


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


def template_variables(reservation, host_url, previous_times=None, inserted=None):
    """ตัวแปรที่ใช้ใน {{ ... }} ของอีเมลระบบจองรถ (ต้องตรง EMAIL_TEMPLATE_VARIABLES)

    car_plate / driver_name คั่นด้วย ", " ตามลำดับชุด (คันเดียวได้ค่าเดียวเหมือนเดิม)
    previous_times = เวลาเดิมเมื่อเวลาเปลี่ยน (ไม่มี = old_* ว่าง) inserted = งานแทรก (ไม่มี = insert_* ว่าง)
    feedback_url = ลิงก์ของรถคันแรก (ไว้ใช้กับ template ที่เขียนไว้แล้ว) feedback_links = ทุกคัน
    """
    step_key = car_reservation_flow.current_step_key(reservation)
    feedback_links = _feedback_links(reservation, host_url)
    insert_assignment = reservation.get_assignment(inserted.assignment_id) if inserted else None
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
        "pickup_time": reservation.pickup_time or "",
        "old_departure": _short_datetime(previous_times.departure) if previous_times else "",
        "old_return_at": _short_datetime(previous_times.return_) if previous_times else "",
        "old_pickup_time": previous_times.pickup_time if previous_times else "",
        "insert_location": inserted.location if inserted else "",
        "insert_reason": inserted.reason if inserted else "",
        "insert_car_plate": insert_assignment.car.license_plate if insert_assignment else "",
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
        # วันที่ผู้ขอจะเห็นรถและ พขร. ในระบบ: มีค่าเฉพาะอีเมลถึงผู้ขอก่อนวันนั้น (ดู email_batches)
        "assignment_reveal_date": "",
    }


def _short_datetime(value):
    return template_filters.format_thai_datetime_short_month(value) if value else "-"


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


def send_car_reservation_email(request_id, event, recipients, host_url, variables=None):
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
        logger.warning("car reservation email cannot login to smtp")
        return False
    # PSUSMTP ส่งได้ทีละผู้รับ จึงส่งแยกฉบับต่อคน
    for recipient in recipients:
        smtp.send_email(
            recipient, subject, body, html=True, app_name=APP_NAME
        )
    smtp.quit()
    return True
