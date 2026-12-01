import datetime

from flask import Blueprint, abort, g, jsonify, render_template, request
from flask_login import current_user

from kampan import models
from kampan.utils import car_reservation_flow as flow
from kampan.web import acl
from kampan.web.views.car_reservation.requests import stepper

module = Blueprint("calendar", __name__, url_prefix="/calendar")

ANY_ORGANIZATION_ROLE = [role for role, _ in models.organizations.ORGANIZATION_ROLES]

# คำขอที่ไม่อนุมัติหรือยกเลิกแล้วไม่จองรถ จึงไม่แสดงบนปฏิทิน
CALENDAR_STATUSES = ["pending", "active", "completed", "cancel_requested"]

EVENT_TONES = {
    "pending": "warning",
    "cancel_requested": "warning",
    "active": "success",
    "completed": "neutral",
}


PLATE_SEPARATOR = ", "
# ฟิลด์ที่ event และกฎการเห็นผลใช้ (ไม่ดึงรายงานปิดงาน ประวัติ และรายละเอียดคำขอ)
EVENT_FIELDS = (
    "status",
    "location",
    "departure_datetime",
    "return_datetime",
    "division",
    "organization",
    "assignments",
)


def event_title(reservation, plates=()):
    """plates = ทะเบียนรถของคำขอที่ผู้ดูเห็นได้ (ว่างถ้ายังไม่จัดรถหรือยังไม่ถึงวันที่ผู้ดูเห็นรถ)"""
    time = reservation.departure_datetime.strftime("%H:%M")
    title = f"{time} น. {reservation.location or '-'}"
    if plates:
        # คำขอหลายคันแสดงทะเบียนทุกคัน คันเดียวหน้าตาเดิม
        title += f" ({PLATE_SEPARATOR.join(plates)})"
    return title


# ผู้ที่ยังไม่เห็นความคืบหน้าได้สีกลางสีเดียว เพื่อไม่ให้สีบอกสถานะ
HIDDEN_EVENT_CLASS = "event-hidden"


def event_of(reservation, plates=(), shows_progress=True):
    departure = reservation.departure_datetime
    return_ = reservation.return_datetime or departure + datetime.timedelta(hours=1)
    return {
        "id": str(reservation.id),
        "title": event_title(reservation, plates),
        "start": departure.isoformat(timespec="seconds"),
        "end": return_.isoformat(timespec="seconds"),
        "allDay": False,
        "classNames": [
            f"event-{EVENT_TONES.get(reservation.status, 'neutral')}"
            if shows_progress
            else HIDDEN_EVENT_CLASS
        ],
    }


@module.route("/")
@acl.organization_roles_required(*ANY_ORGANIZATION_ROLE)
def index():
    return render_template(
        "/car_reservation/calendar/index.html", organization=g.organization
    )


def parse_day(value):
    """วันของพารามิเตอร์ start/end ที่ FullCalendar ส่งมา (ISO date หรือ datetime มี offset)"""
    try:
        return datetime.datetime.strptime((value or "")[:10], "%Y-%m-%d")
    except ValueError:
        return None


@module.route("/events")
@acl.organization_roles_required(*ANY_ORGANIZATION_ROLE)
def events():
    reservations = models.CarReservation.objects(
        organization=g.organization, status__in=CALENDAR_STATUSES
    )
    range_start = parse_day(request.args.get("start"))
    range_end = parse_day(request.args.get("end"))
    if range_start:
        reservations = reservations.filter(return_datetime__gte=range_start)
    if range_end:
        reservations = reservations.filter(departure_datetime__lt=range_end)
    # ไม่ dereference รถ/พขร./ผู้ขอทีละคำขอ: role ของผู้ดูโหลดครั้งเดียว ทะเบียนรถหาด้วย query เดียว
    reservations = list(reservations.only(*EVENT_FIELDS).no_dereference())
    user = current_user._get_current_object()
    roles = flow.viewer_roles(g.organization, user)
    shown_car_ids = {
        reservation.id: [
            assignment.car.id for assignment in reservation.assignments if assignment.car is not None
        ]
        for reservation in reservations
        if flow.can_see_assignment(reservation, user, roles=roles)
    }
    plates = {
        car.id: car.license_plate
        for car in models.Car.objects(
            id__in=[car_id for ids in shown_car_ids.values() for car_id in ids]
        ).only("license_plate")
    }
    return jsonify(
        [
            event_of(
                reservation,
                [plates[car_id] for car_id in shown_car_ids.get(reservation.id, []) if car_id in plates],
                flow.can_see_progress(reservation, user, roles=roles),
            )
            for reservation in reservations
        ]
    )


@module.route("/<reservation_id>/modal")
@acl.organization_roles_required(*ANY_ORGANIZATION_ROLE)
def event_modal(reservation_id):
    try:
        reservation = models.CarReservation.objects(
            id=reservation_id, organization=g.organization
        ).first()
    except Exception:
        reservation = None
    if reservation is None:
        abort(404)
    user = current_user._get_current_object()
    roles = flow.viewer_roles(g.organization, user)
    return render_template(
        "/car_reservation/calendar/event_modal.html",
        organization=g.organization,
        reservation=reservation,
        steps=stepper(reservation),
        shows_progress=flow.can_see_progress(reservation, user, roles=roles),
        shows_assignment=flow.can_see_assignment(reservation, user, roles=roles),
    )
