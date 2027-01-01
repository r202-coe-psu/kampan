"""ขั้นอนุมัติใบขอใช้รถของระบบจองรถออนไลน์

เส้นทางกำหนดในโค้ดตามประเภทใบขอ ตอนยื่นจะตรึงเส้นทางลงคำขอ (route_snapshot)
เปลี่ยน RESERVATION_ROUTES ภายหลังแล้วคำขอเก่ายังเดินตามเส้นทางเดิม
"""

import dataclasses
import datetime

import bson
import mongoengine as me

from kampan import models, utils
from kampan.utils.template_filters import format_amount

RESERVATION_STEP_LABELS = {
    "supervisor": "ผู้บังคับบัญชา",
    **{
        key: label
        for key, label in models.organizations.ORGANIZATION_ROLES
        if key in models.organizations.RESERVATION_APPROVER_ROLE_KEYS
    },
}

RESERVATION_ROUTES = {
    ("domestic", "in_province"): [
        "supervisor",
        "dispatcher",
        "vehicle_unit_head",
        "strategy_head",
    ],
    ("domestic", "out_of_province"): [
        "supervisor",
        "dispatcher",
        "vehicle_unit_head",
        "strategy_head",
        "physical_director",
    ],
    ("airport", None): [
        "supervisor",
        "dispatcher",
        "vehicle_unit_head",
        "strategy_head",
    ],
    ("welfare", None): [
        "supervisor",
        "dispatcher",
        "vehicle_unit_head",
        "strategy_head",
        "physical_director",
    ],
    ("abroad", None): [
        "supervisor",
        "dispatcher",
        "vehicle_unit_head",
        "strategy_head",
        "physical_director",
        "vice_president_hatyai",
        "president",
    ],
}


# คำขอแทรก: ผู้จัดรถเพิ่มเอง ไม่ผ่านการอนุมัติ (ลงชื่อขั้นผู้จัดรถไว้ให้เห็นในหน้ารายละเอียด)
INSERT_ROUTE = ["dispatcher"]
INSERT_REQUEST_TYPE = "domestic"
INSERT_PROVINCE_SCOPE = "in_province"
INSERT_COMMENT = "คำขอแทรก"
INSERT_END_NOT_AFTER_START = "เวลาสิ้นสุดต้องหลังเวลาเริ่ม"
CLOSE_REPORTED_END_REQUIRED = "กรุณาระบุเวลาสิ้นสุดงานจริง"
INSERT_MAIN_JOB_REQUIRED = "กรุณาเลือกงานหลักที่ยังไม่ปิดงาน"
INSERT_NOT_ON_MAIN_JOB_DAY = "งานแทรกต้องอยู่ในวันเดียวกับงานหลักอย่างน้อยหนึ่งวัน"

TRIP_END_NOT_AFTER_START = "เวลากลับต้องหลังเวลาออกเดินทาง"
TRIP_CHANGED_RELOAD = "มีคนแก้เวลาหรือปิดงานนี้ไปก่อนแล้ว ระบบยังไม่ได้บันทึก กรุณาตรวจเวลาล่าสุดแล้วลองใหม่"

MAX_ADVANCE_DAYS = 30
TOO_FAR_AHEAD = "ขอใช้รถล่วงหน้าได้ไม่เกิน 30 วัน"


MIN_BUSINESS_DAYS = {"abroad": 10}
DEFAULT_MIN_BUSINESS_DAYS = 3


CAR_AND_DRIVER_REQUIRED = "กรุณาเลือกรถและพนักงานขับรถ"
DUPLICATE_CAR = "เลือกรถคันเดียวกันซ้ำในคำขอเดียวไม่ได้"
DUPLICATE_DRIVER = "เลือกพนักงานขับรถคนเดียวกันซ้ำในคำขอเดียวไม่ได้"
REDUCE_REASON_REQUIRED = "จัดรถน้อยกว่าที่ผู้ขอขอ ต้องระบุเหตุผลที่ลดจำนวนรถ"
REDUCE_FIELD_LABEL = "จำนวนรถ (คัน)"


CAR_OR_DRIVER_NOT_ASSIGNABLE = "รถหรือพนักงานขับรถที่เลือกไม่พร้อมใช้งาน"


def too_many_vehicles_error(limit):
    return f"จัดรถได้ไม่เกิน {limit} คัน ตามจำนวนรถที่ผู้ขอขอ"


def asks_extra_travelers(app):
    """ผู้จัดรถระบุผู้ร่วมเดินทางเพิ่มได้ตอนจัดรถ (ช่อง (3) ของใบ): เฉพาะในประเทศต่างจังหวัดและต่างประเทศ"""
    return app.request_type == "abroad" or (
        app.request_type == "domestic" and app.province_scope == "out_of_province"
    )

# มินิบัสให้บริการเฉพาะวันหยุด (รถเก๋งจองได้ทุกวัน ตัดสินใจ 2569-12-01)
# ระบบไม่ตรวจวันให้ เพราะวันหยุดเปลี่ยนทุกปี: ฟอร์มแค่เตือนตอนเลือก ผู้ขอตรวจวันเองก่อนยื่น
HOLIDAY_ONLY_VEHICLES = ("มินิบัส",)
HOLIDAY_ONLY_VEHICLE_NOTICE = (
    "รถมินิบัสให้บริการเฉพาะวันเสาร์-อาทิตย์และวันหยุดนักขัตฤกษ์ "
    "กรุณาตรวจสอบวันเดินทางกับวันหยุดจริงก่อนยื่นคำขอ"
)


class FlowError(Exception):
    pass


class ApproverError(FlowError):
    """เลือกผู้อนุมัติขั้นถัดไปไม่ถูกต้อง (ยังไม่เลือก ไม่มีสิทธิ์ หรือไม่มีใครดำรงตำแหน่ง)"""


class MileageError(FlowError):
    pass


class ConcurrentChangeError(FlowError):
    """มีคนอื่นเปลี่ยนคำขอนี้ไปก่อนระหว่างที่เรากำลังบันทึก"""


class CarConflictError(FlowError):
    """รถคันนี้มีคำขอ (CarReservation) อื่นในช่วงเวลาที่ทับกัน: เก็บคำขอที่ชนไว้ให้ view ทำลิงก์ไปหน้ารายละเอียด"""

    def __init__(self, car, conflict):
        self.car = car
        self.conflict = conflict
        super().__init__(
            f"รถ {car.license_plate} มีงานช่วงเวลานี้แล้ว "
            f"(ผู้ขอ {self.requester_name} เวลา {self.window})"
        )

    @property
    def requester_name(self):
        creator = self.conflict.creator
        return creator.get_name() if creator else self.conflict.contact_name or "-"

    @property
    def window(self):
        departure = self.conflict.departure_datetime
        return_ = self.conflict.return_datetime
        return (
            f"{departure.strftime('%d/%m/%Y %H:%M')} - "
            f"{return_.strftime('%d/%m/%Y %H:%M')} น."
        )


@dataclasses.dataclass(frozen=True)
class ScheduleConflict:
    """งานอื่นที่ใช้รถหรือ พขร. คนเดียวกันในเวลาที่ทับกัน

    car / driver = สิ่งที่ชน (None = ไม่ชน) booking = คำขอที่ชน หรือใบยืมรถ DIIS
    """

    booking: object
    car: "models.Car | None" = None
    driver: "models.User | None" = None

    @property
    def is_diis(self) -> bool:
        return not isinstance(self.booking, models.CarReservation)

    @property
    def subject(self) -> str:
        parts = []
        if self.car is not None:
            parts.append(f"รถ {self.car.license_plate}")
        if self.driver is not None:
            parts.append(f"พขร. {self.driver.get_name()}")
        return " และ ".join(parts)

    @property
    def job(self) -> str:
        if self.is_diis:
            return "ใบยืมรถในระบบยืมรถเดิม"
        return self.booking.request_reason or self.booking.location

    @property
    def window(self) -> str:
        return TripTimes.of(self.booking).window


class ScheduleConflictError(FlowError):
    """เวลาที่จะบันทึกชนกับงานอื่น: เก็บทุกรายการไว้ให้ view ทำลิงก์"""

    def __init__(self, conflicts):
        self.conflicts = conflicts
        super().__init__(
            " / ".join(f"{c.subject} ชนกับงาน {c.job} เวลา {c.window}" for c in conflicts)
        )


TRIP_TIME_FORMAT = "%d/%m/%Y %H:%M"


def _to_minute(value):
    return value.replace(second=0, microsecond=0) if value else value


@dataclasses.dataclass(frozen=True)
class TripTimes:
    """เวลาของคำขอหนึ่งใบ (ใช้ร่วมกันทุกคัน) ละเอียดถึงนาทีเท่าที่ฟอร์มกรอกได้"""

    departure: datetime.datetime
    return_: datetime.datetime | None
    pickup_time: str = ""  # "HH:MM"

    @classmethod
    def of(cls, booking) -> "TripTimes":
        return cls(
            _to_minute(booking.departure_datetime),
            _to_minute(booking.return_datetime),
            getattr(booking, "pickup_time", "") or "",
        )

    @property
    def token(self) -> str:
        """ฟอร์มส่งกลับมาพร้อมการบันทึก: ไม่ตรงกับเวลาใน DB = มีคนแก้ไปก่อน"""
        return "|".join(
            [
                self.departure.isoformat(),
                self.return_.isoformat() if self.return_ else "",
                self.pickup_time,
            ]
        )

    @property
    def window(self) -> str:
        start = self.departure.strftime(TRIP_TIME_FORMAT)
        if self.return_ is None:
            return start
        same_day = self.return_.date() == self.departure.date()
        return f"{start} - {self.return_.strftime('%H:%M' if same_day else TRIP_TIME_FORMAT)}"


MILEAGE_IN_BELOW_OUT = "เลข กม. กลับต้องไม่น้อยกว่าเลข กม. ออก"


def is_too_far_ahead(departure_date, today=None):
    today = today or datetime.date.today()
    return (departure_date - today).days > MAX_ADVANCE_DAYS


def min_business_days(request_type):
    return MIN_BUSINESS_DAYS.get(request_type, DEFAULT_MIN_BUSINESS_DAYS)


def is_short_notice(request_type, departure_date, today=None):
    today = today or datetime.date.today()
    lead = utils.business_days.business_days_between(today, departure_date)
    return lead < min_business_days(request_type)


def earliest_regular_departure(request_type, today=None):
    """วันออกเดินทางวันแรกที่ไม่นับว่ากระชั้นชิด (ก่อนหน้านี้ต้องยืนยันเป็นคำขอเร่งด่วน)"""
    return utils.business_days.nth_business_day_after(
        today or datetime.date.today(), min_business_days(request_type)
    )


def route_for(request_type, province_scope):
    if request_type == "domestic":
        return list(RESERVATION_ROUTES[(request_type, province_scope)])
    return list(RESERVATION_ROUTES[(request_type, None)])


def step_label(step_key):
    return RESERVATION_STEP_LABELS.get(step_key, step_key)


NO_CHANGES_COMMENT = "ไม่มีการเปลี่ยนแปลง"


def diff_fields(before, after, labels):
    """ช่องที่ค่าเปลี่ยน (before/after = {ชื่อช่อง: ข้อความแสดงผล}) เรียงตาม labels"""
    return [
        models.car_reservations.FieldChange(
            field=name, label=label, old=before[name], new=after[name]
        )
        for name, label in labels.items()
        if before.get(name) != after.get(name)
    ]


NO_VALUE_TEXT = "-"
ASSIGNMENT_LABELS = {
    "car": "รถ",
    "driver": "พนักงานขับรถ",
    "is_overtime": "งานนอกเวลา (OT)",
    "extra_travelers": "ขออนุมัติให้ผู้ร่วมเดินทางไปปฏิบัติงานต่างจังหวัด",
}
TRIP_TIME_LABELS = {
    "departure_datetime": "วัน-เวลา ออกเดินทาง",
    "return_datetime": "วัน-เวลา กลับ",
    "pickup_time": "เวลารับ",
}
TRIP_REPORT_LABELS = {
    "mileage_out": "เลข กม. ออก",
    "mileage_in": "เลข กม. กลับ",
    "fuel_liters": "น้ำมัน (ลิตร)",
    "expense_case": "กรณีค่าใช้จ่าย",
    "cost_baht": "เป็นเงิน (บาท)",
}


def _yes_no(value):
    return "ใช่" if value else "ไม่ใช่"


def _text_or_dash(value):
    return NO_VALUE_TEXT if value in (None, "") else str(value)


def _amount_or_dash(value):
    return NO_VALUE_TEXT if value is None else format_amount(value)


def _plate(assignment):
    car = assignment.car
    return car.license_plate if car else NO_VALUE_TEXT


def _is_multi(app):
    return len(app.assignments) > 1


def _assignment_note(app, assignment):
    """ข้อความระบุรถของชุดนี้ใน log: ใบขอรถคันเดียวไม่ต้องระบุ (ชัดอยู่แล้ว)"""
    return f"รถ {_plate(assignment)}" if _is_multi(app) else ""


def _assignment_snapshot(app, slots=None):
    """ค่าที่ขั้นผู้จัดรถกำหนด (รถ พขร. OT รายชุด และผู้ร่วมเดินทาง) เป็นข้อความแสดงผล

    ชุดที่ n เก็บที่ car_n / driver_n / is_overtime_n (นับจาก 1) slots = จำนวนช่องอย่างน้อยที่ต้องมี
    ช่องที่ยังไม่มีชุดเป็น "-" เพื่อเทียบก่อน/หลังจัดรถได้
    """
    slots = max(slots or 0, len(app.assignments), 1)
    values = {}
    for number in range(1, slots + 1):
        assignment = app.assignments[number - 1] if number <= len(app.assignments) else None
        values[f"car_{number}"] = _plate(assignment) if assignment else NO_VALUE_TEXT
        values[f"driver_{number}"] = (
            assignment.driver.get_name()
            if assignment and assignment.driver
            else NO_VALUE_TEXT
        )
        # ช่องที่ยังไม่มีชุดนับเป็นงานในเวลา (ค่าตั้งต้น) ไม่งั้นการจัดรถครั้งแรกจะลง log ว่า OT เปลี่ยนจาก "-"
        values[f"is_overtime_{number}"] = _yes_no(
            assignment.is_overtime if assignment else False
        )
    values["extra_travelers"] = _text_or_dash(app.extra_travelers)
    return values


def _assignment_labels(slots):
    """ป้ายของ _assignment_snapshot: มีหลายชุดจะต่อท้ายว่า "คันที่ n" ให้รู้ว่าแก้ของชุดไหน"""
    labels = {}
    for number in range(1, max(slots, 1) + 1):
        suffix = f" คันที่ {number}" if slots > 1 else ""
        for name in ("car", "driver", "is_overtime"):
            labels[f"{name}_{number}"] = ASSIGNMENT_LABELS[name] + suffix
    labels["extra_travelers"] = ASSIGNMENT_LABELS["extra_travelers"]
    return labels


def _trip_report_snapshot(assignment):
    """รายงานท้ายใบที่ พขร. กรอกตอนปิดงานของชุดนี้ เป็นข้อความแสดงผล"""
    return {
        "mileage_out": _text_or_dash(assignment.last_mileage_before),
        "mileage_in": _text_or_dash(assignment.last_mileage),
        "fuel_liters": _amount_or_dash(assignment.fuel_liters),
        "expense_case": _text_or_dash(
            dict(models.car_reservations.EXPENSE_CASES).get(
                assignment.expense_case, assignment.expense_case
            )
        ),
        "cost_baht": _amount_or_dash(assignment.cost_baht),
    }


def _trip_report_labels(app, assignment):
    """ป้ายของ _trip_report_snapshot: มีหลายชุดจะต่อท้ายด้วยทะเบียนรถของชุดนั้น"""
    if not _is_multi(app):
        return dict(TRIP_REPORT_LABELS)
    return {
        name: f"{label} ({_plate(assignment)})"
        for name, label in TRIP_REPORT_LABELS.items()
    }


def _new_log(
    action, actor, step_key="", comment="", changes=(), is_acting=False
):
    return models.car_reservations.ReservationAuditLog(
        action=action,
        actor=actor,
        step_key=step_key,
        step_label=step_label(step_key) if step_key else "",
        comment=comment,
        changes=list(changes),
        is_acting=is_acting,
    )


def _log(
    app, action, actor, step_key="", comment="", changes=(), is_acting=False
):
    app.audit_logs.append(
        _new_log(action, actor, step_key, comment, changes, is_acting)
    )


def push_log(app, action, user, comment="", changes=()):
    """เพิ่มประวัติหนึ่งรายการแบบ atomic ($push) ไม่ save ทั้งเอกสาร

    ใช้จากเส้นทางที่ไม่ควรเขียนทับการแก้ไขคำขอของคนอื่นที่เกิดพร้อมกัน (ดาวน์โหลดเอกสาร บันทึกใบเบิก)
    """
    models.CarReservation.objects(id=app.id).update_one(
        push__audit_logs=_new_log(action, user, comment=comment, changes=changes)
    )


def log_document_issued(app, user, comment):
    """บันทึกลงประวัติว่าใครออกเอกสารอะไร"""
    push_log(app, "document_issued", user, comment=comment)


def signature_snapshot(user):
    """bytes ของลายเซ็นปัจจุบันของ user (ไม่มีลายเซ็นคืน None)"""
    if user is None or not user.signature:
        return None
    gridout = user.signature.get()
    gridout.seek(0)
    return gridout.read()


def submit(app, actor):
    app.requester_signature = signature_snapshot(app.creator)
    app.route_snapshot = route_for(app.request_type, app.province_scope)
    app.current_step = 0
    app.status = "pending"
    _log(app, "submitted", actor)
    app.save()


# ผู้ดูตารางรถรวมของ org: ผู้จัดรถและ admin ของ org (admin ของระบบที่ไม่ได้ถือ role ในองค์กรไม่นับ)
TIMELINE_ROLES = ("dispatcher", "admin")


def can_view_timeline(organization, user):
    """เปิดหน้าตารางรถได้เมื่อเป็นสมาชิก active ของ org และถือ role ผู้จัดรถหรือ admin ขององค์กร"""
    return any(has_role(organization, user, role) for role in TIMELINE_ROLES)


# ผู้ขอเห็นรถและ พขร. ที่จัดให้เมื่อเหลือไม่เกินกี่วันทำการก่อนวันออกเดินทาง
ASSIGNMENT_REVEAL_BUSINESS_DAYS = 3
# ฝ่ายจัดรถและผู้อนุมัติของกองเห็นรถและ พขร. ทันที (หัวหน้าฝ่ายของผู้ขอรอเหมือนผู้ขอ)
FLEET_ROLES = ("admin", *models.organizations.RESERVATION_APPROVER_ROLE_KEYS)
# ช่องในประวัติที่บอกว่าส่งต่อให้ใคร (หน้ารายละเอียดแสดงแยกจากการแก้ไขอื่น)
APPROVER_CHANGE_FIELD = "approver"
# ข้อมูลในประวัติที่บอกรถ/พขร.: ซ่อนพร้อมการ์ดรถจนถึงวันเปิดเผย
ASSIGNMENT_LOG_ACTIONS = ("overtime_changed",)
ASSIGNMENT_CHANGE_PREFIXES = ("car_", "driver_", "is_overtime", "extra_travelers")
# สถานะที่ซ่อนความคืบหน้าจากผู้ขอจนถึงวันเปิดเผย (ปฏิเสธ/ยกเลิก/เสร็จแล้วเห็นเสมอ)
HIDDEN_PROGRESS_STATUSES = ("pending", "active", "cancel_requested")
# คำขอที่จบแล้ว: ไม่มีวันเปิดเผยให้รอ ผู้ขอเห็นรถที่จัดไว้ได้เลย
FINISHED_STATUSES = ("completed", "cancelled", "denied")


def assignment_reveal_date(app: "models.CarReservation") -> datetime.date:
    """วันแรกที่เหลือไม่เกิน ASSIGNMENT_REVEAL_BUSINESS_DAYS วันทำการถึงวันออกเดินทาง (นับแบบ business_days_between)"""
    day, counted = app.departure_datetime.date(), 0
    while True:
        if utils.business_days.is_business_day(day):
            counted += 1
            if counted > ASSIGNMENT_REVEAL_BUSINESS_DAYS:
                return day
        day -= datetime.timedelta(days=1)


@dataclasses.dataclass(frozen=True)
class ViewerRoles:
    """role ของผู้ดูที่กฎการเห็นผลใช้ หน้าที่วนหลายคำขอโหลดครั้งเดียวด้วย viewer_roles แล้วส่งต่อ"""

    fleet_staff: bool = False
    head_division_ids: frozenset = frozenset()


def viewer_roles(organization: "models.Organization", user: "models.User | None") -> ViewerRoles:
    """role ของ user ใน org ด้วย query เดียว: ผู้จัดรถ/ผู้อนุมัติของกอง และฝ่ายที่เป็นหัวหน้า"""
    if user is None:
        return ViewerRoles()
    fleet_staff = "admin" in user.roles
    head_division_ids = set()
    for member in (
        models.OrganizationUserRole.objects(organization=organization, user=user, status="active")
        .no_dereference()
        .only("roles", "division")
    ):
        fleet_staff = fleet_staff or any(role in FLEET_ROLES for role in member.roles)
        if "head" in member.roles and member.division is not None:
            head_division_ids.add(_ref_id(member.division))
    return ViewerRoles(fleet_staff, frozenset(head_division_ids))


def _is_assigned_driver(app: "models.CarReservation", user: "models.User") -> bool:
    # เทียบด้วย id: ใช้ได้ทั้งเอกสารปกติและเอกสารที่โหลดแบบ no_dereference (driver เป็น DBRef)
    return any(_ref_id(assignment.driver) == user.id for assignment in app.assignments)


def assignment_hidden_from_requester(
    app: "models.CarReservation", today: datetime.date | None = None
) -> bool:
    """จัดรถแล้วแต่ยังไม่ถึงวันที่ผู้ขอเห็นรถและ พขร.

    เฉพาะคำขอที่ยังดำเนินการ: คำขอที่เสร็จสิ้น ยกเลิก หรือไม่อนุมัติแล้วไม่มีวันเปิดเผยให้รอ
    """
    if not app.assignments or app.status in FINISHED_STATUSES:
        return False
    return (today or datetime.date.today()) < assignment_reveal_date(app)


def can_see_assignment(
    app: "models.CarReservation",
    user: "models.User | None",
    today: datetime.date | None = None,
    roles: ViewerRoles | None = None,
) -> bool:
    """user เห็นรถ/พขร./ผู้ร่วมเดินทางที่ผู้จัดรถจัดให้คำขอนี้ไหม

    roles ส่งมาได้เมื่อโหลด viewer_roles ไว้แล้ว (หน้าที่วนหลายคำขอ เช่นปฏิทิน)
    """
    if user is None:
        return False
    if not assignment_hidden_from_requester(app, today):
        return True
    if _is_assigned_driver(app, user):
        return True
    return (roles or viewer_roles(app.organization, user)).fleet_staff


def can_see_progress(
    app: "models.CarReservation",
    user: "models.User | None",
    today: datetime.date | None = None,
    roles: ViewerRoles | None = None,
) -> bool:
    """user เห็นความคืบหน้า (สถานะ) ของคำขอนี้ไหม

    ผู้ขอและสมาชิกอื่นไม่เห็นขณะคำขอยังดำเนินการและเหลือเกิน 3 วันทำการก่อนออกเดินทาง
    ผู้จัดรถ พขร. ของงาน และหัวหน้าฝ่ายของผู้ขอ (อนุมัติขั้นแรก) เห็นทันที
    roles ส่งมาได้เมื่อโหลด viewer_roles ไว้แล้ว
    """
    if user is None:
        return False
    if app.status not in HIDDEN_PROGRESS_STATUSES:
        return True
    if (today or datetime.date.today()) >= assignment_reveal_date(app):
        return True
    if _is_assigned_driver(app, user):
        return True
    roles = roles or viewer_roles(app.organization, user)
    return roles.fleet_staff or (
        app.division is not None and _ref_id(app.division) in roles.head_division_ids
    )


# ฟิลด์ที่กฎการเห็นผลและใบขอที่ออกได้ของแถวในรายการคำขอใช้ (โหลดแบบ only + no_dereference ทั้งรายการ)
REQUEST_ROW_FIELDS = (
    "status",
    "request_type",
    "departure_datetime",
    "division",
    "creator",
    "organization",
    "assignments",
    "reimbursement_sent_at",
)


def hidden_progress_ids(
    organization: "models.Organization",
    user: "models.User",
    roles: ViewerRoles,
    today: datetime.date | None = None,
) -> set:
    """id คำขอของ user ที่ user ยังไม่เห็นความคืบหน้า (ทุกคำขอ ไม่ใช่เฉพาะหน้าที่แสดง)

    ซ่อนได้เฉพาะคำขอที่ยังดำเนินการและยังไม่ถึงวันเดินทาง จึงโหลดแค่ชุดนั้นแบบเฉพาะฟิลด์และไม่ dereference
    """
    today = today or datetime.date.today()
    candidates = (
        models.CarReservation.objects(
            organization=organization,
            creator=user,
            status__in=HIDDEN_PROGRESS_STATUSES,
            departure_datetime__gte=datetime.datetime.combine(today, datetime.time()),
        )
        .only(*REQUEST_ROW_FIELDS)
        .no_dereference()
    )
    return {app.id for app in candidates if not can_see_progress(app, user, today, roles=roles)}


def car_plates(cars) -> dict:
    """{id รถ: ทะเบียน} ของ reference รถ (DBRef หรือเอกสาร) ด้วย query เดียว"""
    ids = {_ref_id(car) for car in cars if car is not None}
    if not ids:
        return {}
    return {car.id: car.license_plate for car in models.Car.objects(id__in=list(ids)).only("license_plate")}


@dataclasses.dataclass(frozen=True)
class PaperToIssue:
    """ใบขอใช้รถหนึ่งใบที่ผู้ดูออกได้: assignment_id None = ใบของคำขอที่มีรถคันเดียว (หรือยังไม่จัดรถ)"""

    label: str
    assignment_id: object = None


def papers_to_issue(apps, user: "models.User", roles: ViewerRoles) -> dict:
    """{id คำขอ: [PaperToIssue]} เฉพาะคำขอที่ user ออกใบขอได้ (can_print_paper) หนึ่งใบต่อคัน

    apps โหลดแบบ no_dereference ได้ ทะเบียนรถหาด้วย query เดียวเฉพาะคำขอหลายคันที่ user เห็นรถแล้ว
    """
    printable = [app for app in apps if can_print_paper(app, user, roles=roles)]
    labelled = {
        app.id
        for app in printable
        if len(app.assignments) > 1 and can_see_assignment(app, user, roles=roles)
    }
    plates = car_plates(
        assignment.car for app in printable if app.id in labelled for assignment in app.assignments
    )
    papers = {}
    for app in printable:
        if len(app.assignments) <= 1:
            papers[app.id] = [PaperToIssue("ใบขอใช้รถ (PDF)")]
            continue
        papers[app.id] = [
            PaperToIssue(
                f"ใบขอใช้รถ คันที่ {index}"
                + (f" ({plates[_ref_id(a.car)]})" if app.id in labelled and _ref_id(a.car) in plates else ""),
                a.assignment_id,
            )
            for index, a in enumerate(app.assignments, start=1)
        ]
    return papers


def audit_logs_without_assignment(app):
    """ประวัติสำหรับผู้ที่ยังไม่เห็นรถ: รายการจัดรถยังอยู่ แต่ไม่มีข้อความและข้อมูลรถ/พขร."""
    logs = []
    for log in app.audit_logs:
        if (log.step_key == "dispatcher" and log.action == "approved") or log.action in ASSIGNMENT_LOG_ACTIONS:
            log = models.car_reservations.ReservationAuditLog(
                action=log.action,
                actor=log.actor,
                created_date=log.created_date,
                step_key=log.step_key,
                step_label=log.step_label,
                is_acting=log.is_acting,
                comment="",
                changes=[
                    change
                    for change in log.changes
                    if not change.field.startswith(ASSIGNMENT_CHANGE_PREFIXES)
                ],
            )
        logs.append(log)
    return logs


def can_create_insert(organization, user):
    """เฉพาะผู้ที่ถือ role ผู้จัดรถของ org เพิ่มคำขอแทรกได้"""
    return has_role(organization, user, "dispatcher")


def open_assignments(app) -> list:
    """ชุดที่ยังไม่ปิดงานและยังมีทั้งรถและ พขร."""
    return [
        assignment
        for assignment in app.assignments
        if not assignment.is_closed
        and isinstance(assignment.car, models.Car)
        and isinstance(assignment.driver, models.User)
    ]


def can_change_time(app, user) -> bool:
    """ผู้จัดรถแก้เวลาได้เมื่ออนุมัติครบแล้วและยังมีรถที่ไม่ปิดงาน (รวมงานที่กดเริ่มแล้ว)"""
    return (
        app.status == "active"
        and bool(open_assignments(app))
        and has_role(app.organization, user, "dispatcher")
    )


def can_insert_into(app, user) -> bool:
    """งานนี้เป็นงานหลักของใบแทรกได้: เงื่อนไขเดียวกับแก้เวลา แต่แทรกซ้อนใบแทรกไม่ได้"""
    return not app.is_insert and can_change_time(app, user)


def schedule_conflicts(
    organization, times, assignments, *, exclude_ids=(), is_insert=False
) -> list[ScheduleConflict]:
    """งานที่ชนกับ assignments ในช่วง times เรียงตามวันออกเดินทาง (กติกาเดียวของแก้เวลาและใบแทรก)

    ชนเมื่อใช้รถหรือ พขร. คนเดียวกันและเวลาทับกัน ยกเว้นคู่ที่ฝ่ายหนึ่งเป็นใบแทรกและใช้ทั้งรถและ พขร. ชุดเดียวกัน
    exclude_ids = คำขอที่ไม่นับ (ตัวเอง และงานหลักของใบแทรก) is_insert = ฝ่ายเราเป็นใบแทรก
    """
    conflicts = []
    for mine in assignments:
        found = {}
        for match in ({"car": mine.car}, {"driver": mine.driver}):
            for other in overlapping_reservations(
                organization, times.departure, times.return_, **match
            ).order_by("departure_datetime"):
                if other.id not in exclude_ids:
                    found[other.id] = other
        for other in found.values():
            car = driver = None
            for theirs in other.assignments:
                same_car = _ref_id(theirs.car) == mine.car.id
                same_driver = _ref_id(theirs.driver) == mine.driver.id
                if same_car and same_driver and (is_insert or other.is_insert):
                    continue
                car = mine.car if same_car else car
                driver = mine.driver if same_driver else driver
            if car is not None or driver is not None:
                conflicts.append(ScheduleConflict(other, car, driver))
        conflicts += [
            ScheduleConflict(booking, car=mine.car)
            for booking in diis_bookings_overlapping(
                organization, times.departure, times.return_, car=mine.car
            )
        ]
    return sorted(conflicts, key=lambda conflict: conflict.booking.departure_datetime)


def time_change_conflicts(app, times) -> list[ScheduleConflict]:
    """งานที่จะชนถ้าเปลี่ยนเวลาของคำขอเป็น times (ตรวจทุกคันที่ยังไม่ปิดงาน)"""
    return schedule_conflicts(
        app.organization,
        times,
        open_assignments(app),
        exclude_ids=(app.id,),
        is_insert=app.is_insert,
    )


def _shares_a_day(times, main_times) -> bool:
    main_end = main_times.return_ or main_times.departure
    return (
        times.departure.date() <= main_end.date()
        and times.return_.date() >= main_times.departure.date()
    )


def inserts_of(app):
    """ใบแทรกของงานหลักนี้ เรียงตามเวลาเริ่ม"""
    return models.CarReservation.objects(
        organization=app.organization, insert_parent=app
    ).order_by("departure_datetime")


def inserts_off_day(app, main_times) -> list:
    """ใบแทรกที่ยังไม่ปิดและจะไม่เหลือวันที่ตรงกับงานหลัก เมื่องานหลักใช้เวลา main_times

    เตือนเท่านั้น ไม่บล็อก: ถ้าบล็อก จะเลื่อนทั้งงานหลักและใบแทรกไปวันอื่นไม่ได้เลย
    """
    return [
        insert
        for insert in inserts_of(app).filter(status="active")
        if not _shares_a_day(TripTimes.of(insert), main_times)
    ]


def check_times(app, times):
    """ตรวจเวลาใหม่ของคำขอ: ลำดับเวลา วันของใบแทรก และเวลาชน"""
    if times.return_ is None or times.return_ <= times.departure:
        raise FlowError(INSERT_END_NOT_AFTER_START if app.is_insert else TRIP_END_NOT_AFTER_START)
    parent = app.insert_parent if app.is_insert else None
    if isinstance(parent, models.CarReservation) and parent.status in ("active", "completed"):
        if not _shares_a_day(times, TripTimes.of(parent)):
            raise FlowError(INSERT_NOT_ON_MAIN_JOB_DAY)
    conflicts = time_change_conflicts(app, times)
    if conflicts:
        raise ScheduleConflictError(conflicts)


def _time_values(times):
    return {
        "departure_datetime": times.departure,
        "return_datetime": times.return_,
        "pickup_time": times.pickup_time,
    }


def _time_texts(times):
    return {
        "departure_datetime": times.departure.strftime(TRIP_TIME_FORMAT),
        "return_datetime": times.return_.strftime(TRIP_TIME_FORMAT) if times.return_ else NO_VALUE_TEXT,
        "pickup_time": _text_or_dash(times.pickup_time),
    }


def _stored_times(app):
    """ค่าเวลาตามที่เก็บใน DB ใช้เป็นเงื่อนไขว่ายังไม่มีใครแก้ (ฟิลด์ที่ไม่มีใน DB เทียบด้วย None ได้)"""
    return {
        "departure_datetime": app.departure_datetime,
        "return_datetime": app.return_datetime,
        "pickup_time": app.pickup_time if app.pickup_time else {"$in": ["", None]},
    }


_HAS_OPEN_CAR = {"assignments": {"$elemMatch": {"completed_at": None}}}


def _check_seen(app, seen):
    if seen is not None and seen != TripTimes.of(app).token:
        raise ConcurrentChangeError(TRIP_CHANGED_RELOAD)


def _write_times(app, user, times):
    """เขียนเวลาใหม่แบบ atomic แล้วตรวจชนซ้ำ คืนฟังก์ชันถอยกลับ

    เขียนเฉพาะเมื่อเวลาใน DB ยังเป็นค่าที่ app โหลดมาและงานยังไม่ปิด ผู้จัดรถสองคนเลื่อนงานมาชนกันพร้อมกัน
    ต่างผ่านการตรวจก่อนเขียนได้ จึงต้องตรวจอีกครั้งหลังเขียน
    """
    previous = {
        "departure_datetime": app.departure_datetime,
        "return_datetime": app.return_datetime,
        "pickup_time": app.pickup_time or "",
    }
    log = _new_log(
        "time_changed",
        user,
        changes=diff_fields(_time_texts(TripTimes.of(app)), _time_texts(times), TRIP_TIME_LABELS),
    )
    try:
        _update_if(
            app, {"status": "active", **_stored_times(app), **_HAS_OPEN_CAR}, _time_values(times), log
        )
    except ConcurrentChangeError:
        raise ConcurrentChangeError(TRIP_CHANGED_RELOAD)

    def undo():
        models.CarReservation._get_collection().update_one(
            {"_id": app.id, **_time_values(times)},
            {
                "$set": previous,
                "$pull": {
                    "audit_logs": {
                        "action": "time_changed",
                        "created_date": _as_stored(log.created_date),
                    }
                },
            },
        )
        app.reload()

    try:
        conflicts = time_change_conflicts(app, times)
    except Exception:
        undo()
        raise
    if conflicts:
        undo()
        raise ScheduleConflictError(conflicts)
    return undo


def _as_stored(value):
    """Mongo เก็บเวลาถึงมิลลิวินาที: ตัดเศษให้เท่ากับค่าที่เก็บไว้จริงก่อนใช้เป็นเงื่อนไข"""
    return value.replace(microsecond=value.microsecond // 1000 * 1000)


def change_time(app, user, times, seen=None) -> TripTimes | None:
    """ผู้จัดรถแก้เวลาของงานที่อนุมัติแล้ว คืนเวลาเดิม (None = เวลาไม่เปลี่ยน ไม่มีอะไรถูกบันทึก)

    seen = TripTimes.token ของเวลาที่ผู้ใช้เห็นตอนเปิดฟอร์ม
    """
    if not has_role(app.organization, user, "dispatcher"):
        raise FlowError("ไม่มีสิทธิ์แก้เวลางานนี้")
    if not can_change_time(app, user):
        raise ConcurrentChangeError(TRIP_CHANGED_RELOAD)
    _check_seen(app, seen)
    before = TripTimes.of(app)
    if times == before:
        return None
    check_times(app, times)
    _write_times(app, user, times)
    return before


def submit_insert(
    app, dispatcher, parent, assignment, *, parent_times=None, is_overtime=False, seen=None
) -> TripTimes | None:
    """ผู้จัดรถเพิ่มใบแทรกเข้างานหลัก: active ทันที ใช้รถและ พขร. ของชุด assignment ในงานหลัก

    parent_times = เวลาใหม่ของงานหลัก (ไม่ระบุหรือเท่าเดิม = ไม่แก้) คืนเวลาเดิมของงานหลักถ้าแก้
    Mongo ของระบบไม่มี transaction: เขียนเวลางานหลักก่อน แล้วถอยกลับถ้าบันทึกใบแทรกไม่ได้
    """
    if not can_create_insert(app.organization, dispatcher) or parent.organization != app.organization:
        raise FlowError("ไม่มีสิทธิ์เพิ่มคำขอแทรก")
    if (
        not can_insert_into(parent, dispatcher)
        or assignment is None
        or assignment.assignment_id not in {a.assignment_id for a in open_assignments(parent)}
    ):
        raise ConcurrentChangeError(TRIP_CHANGED_RELOAD)
    _check_seen(parent, seen)

    before = TripTimes.of(parent)
    main_times = parent_times or before
    times = TripTimes.of(app)
    if times.return_ <= times.departure:
        raise FlowError(INSERT_END_NOT_AFTER_START)
    if main_times != before:
        check_times(parent, main_times)
    if main_times.return_ is None or not _shares_a_day(times, main_times):
        raise FlowError(INSERT_NOT_ON_MAIN_JOB_DAY)

    _fill_insert(app, dispatcher, parent, assignment, is_overtime)
    app.validate()

    def conflicts_of_insert():
        return schedule_conflicts(
            app.organization,
            times,
            app.assignments,
            exclude_ids=(app.id, parent.id),
            is_insert=True,
        )

    conflicts = conflicts_of_insert()
    if conflicts:
        raise ScheduleConflictError(conflicts)

    undo_parent = _write_times(parent, dispatcher, main_times) if main_times != before else None
    try:
        app.save()
        conflicts = conflicts_of_insert()
        if conflicts:
            raise ScheduleConflictError(conflicts)
        parent.reload()
        fresh = parent.get_assignment(assignment.assignment_id)
        if parent.status != "active" or fresh is None or fresh.is_closed or TripTimes.of(parent) != main_times:
            raise ConcurrentChangeError(TRIP_CHANGED_RELOAD)
    except Exception:
        if app.id is not None:
            models.CarReservation.objects(id=app.id).delete()
        if undo_parent:
            undo_parent()
        raise
    return before if undo_parent else None


def _fill_insert(app, dispatcher, parent, assignment, is_overtime):
    app.is_insert = True
    app.insert_parent = parent
    app.request_type = INSERT_REQUEST_TYPE
    app.province_scope = INSERT_PROVINCE_SCOPE
    app.assignments = [
        models.car_reservations.CarAssignment(
            car=assignment.car, driver=assignment.driver, is_overtime=bool(is_overtime)
        )
    ]
    app.route_snapshot = list(INSERT_ROUTE)
    app.current_step = len(app.route_snapshot)
    app.status = "active"
    is_acting = is_acting_for_step(app, dispatcher, "dispatcher")
    app.step_approvals = [
        models.car_reservations.StepApproval(
            step_key="dispatcher",
            label=step_label("dispatcher"),
            decision="approved",
            decided_by=dispatcher,
            decided_at=datetime.datetime.now(),
            comment=INSERT_COMMENT,
            is_acting=is_acting,
        )
    ]
    app.audit_logs = [
        _new_log(
            "submitted",
            dispatcher,
            step_key="dispatcher",
            comment=INSERT_COMMENT,
            is_acting=is_acting,
        )
    ]


# จำนวนงานสูงสุดที่ช่องค้นหางานหลักแสดงต่อครั้ง
MAIN_JOB_LIMIT = 30


@dataclasses.dataclass(frozen=True)
class MainJob:
    """งานหลักที่แทรกได้หนึ่งรายการ = รถหนึ่งคันที่ยังไม่ปิดงานของคำขอหนึ่งใบ"""

    reservation: "models.CarReservation"
    assignment: "models.CarAssignment"

    @property
    def key(self) -> str:
        return str(self.assignment.assignment_id)

    @property
    def times(self) -> TripTimes:
        return TripTimes.of(self.reservation)


def find_main_jobs(organization, text="", request_type="", date=None, limit=MAIN_JOB_LIMIT):
    """(งานหลักที่แทรกได้ไม่เกิน limit รายการ เรียงตามวันออกเดินทาง, มีมากกว่านั้นไหม)

    ทุกคำใน text ต้องพบในวัตถุประสงค์ สถานที่ ชื่อผู้ขอ พขร. หรือทะเบียนของรายการนั้น
    date = วันที่งานคาบเกี่ยว
    """
    query = me.Q(organization=organization, status="active", is_insert__ne=True)
    if request_type:
        query &= me.Q(request_type=request_type)
    if date:
        day_start = datetime.datetime.combine(date, datetime.time.min)
        query &= me.Q(
            departure_datetime__lt=day_start + datetime.timedelta(days=1),
            return_datetime__gte=day_start,
        )
    words = []
    for word in text.split():
        people = {user.id for user in _users_named(word)}
        cars = {
            car.id
            for car in models.Car.objects(organization=organization, license_plate__icontains=word).only("id")
        }
        words.append((word.lower(), people, cars))
        query &= (
            me.Q(request_reason__icontains=word)
            | me.Q(location__icontains=word)
            | me.Q(creator__in=list(people))
            | me.Q(assignments__driver__in=list(people))
            | me.Q(assignments__car__in=list(cars))
        )

    jobs = []
    for reservation in models.CarReservation.objects(query).order_by("departure_datetime", "id"):
        for assignment in open_assignments(reservation):
            if not all(_job_has_word(reservation, assignment, *word) for word in words):
                continue
            if len(jobs) == limit:
                return jobs, True
            jobs.append(MainJob(reservation, assignment))
    return jobs, False


def _users_named(word):
    return models.User.objects(
        me.Q(first_name__icontains=word)
        | me.Q(last_name__icontains=word)
        | me.Q(resources__psu__display_name_th__icontains=word)
        | me.Q(resources__psu__display_name__icontains=word)
    ).only("id")


def _job_has_word(reservation, assignment, word, people, cars) -> bool:
    return (
        word in reservation.request_reason.lower()
        or word in reservation.location.lower()
        or _ref_id(reservation.creator) in people
        or assignment.driver.id in people
        or assignment.car.id in cars
    )


def get_main_job(organization, key) -> MainJob | None:
    """งานหลักจาก MainJob.key เฉพาะที่ยังแทรกได้ (ต่างหน่วยงาน ปิดแล้ว หรือ key ผิดรูปแบบคืน None)"""
    if not bson.ObjectId.is_valid(key or ""):
        return None
    reservation = models.CarReservation.objects(
        organization=organization,
        status="active",
        is_insert__ne=True,
        assignments__assignment_id=bson.ObjectId(key),
    ).first()
    if reservation is None:
        return None
    for assignment in open_assignments(reservation):
        if str(assignment.assignment_id) == key:
            return MainJob(reservation, assignment)
    return None


def can_edit(app, user):
    """ผู้ขอแก้ไขคำขอตัวเองได้จนกว่าผู้บังคับบัญชา (ขั้นแรก) จะตัดสิน"""
    return (
        user is not None
        and user == app.creator
        and app.status == "pending"
        and app.current_step == 0
        and not app.step_approvals
    )


def edit(app, user, changes=()):
    """บันทึกการแก้ไขที่ view ตั้งค่าลงคำขอแล้ว: ตรึงเส้นทางใหม่ตามพื้นที่เดินทางและลงประวัติ

    changes = ช่องที่เปลี่ยน (จาก diff_fields) เก็บไว้กับ log ให้เปิดดูเดิม/ใหม่ได้
    """
    if not can_edit(app, user):
        raise FlowError("ไม่มีสิทธิ์แก้ไขคำขอนี้")
    app.route_snapshot = route_for(app.request_type, app.province_scope)
    app.updater = user
    _log(
        app,
        "edited",
        user,
        comment="" if changes else NO_CHANGES_COMMENT,
        changes=changes,
    )
    app.save()


def current_step_key(app):
    if app.status != "pending" or app.current_step >= len(app.route_snapshot):
        return None
    return app.route_snapshot[app.current_step]


def has_division_head(organization, division, excluding=None):
    """ฝ่ายมีหัวหน้า active อย่างน้อยหนึ่งคน (ไม่นับ excluding)"""
    if division is None:
        return False
    return any(
        member.user is not None and member.user != excluding
        for member in models.OrganizationUserRole.objects(
            organization=organization,
            status="active",
            roles="head",
            division=division,
        )
    )


def has_role(organization, user, role):
    """user เป็นสมาชิก active ของ org และถือ role นี้"""
    if user is None:
        return False
    return (
        models.OrganizationUserRole.objects(
            organization=organization, user=user, status="active", roles=role
        ).first()
        is not None
    )


def members_with_role(organization, role):
    """ผู้ใช้ที่เป็นสมาชิก active ของ org และถือ role นี้ (ไม่ซ้ำคน)"""
    users = []
    for member in models.OrganizationUserRole.objects(
        organization=organization, status="active", roles=role
    ):
        if member.user is not None and member.user not in users:
            users.append(member.user)
    return users


@dataclasses.dataclass(frozen=True)
class EligibleApprover:
    user: "models.User"
    is_acting: bool

    @property
    def label(self) -> str:
        name = self.user.get_name()
        return f"{name} (รักษาการ)" if self.is_acting else name


def eligible_approvers(
    organization: "models.Organization",
    step_key: str,
    division: "models.Division | None" = None,
) -> list[EligibleApprover]:
    """ผู้ที่ถือ role ของขั้นนี้ ทั้งตัวจริงและรักษาการ (ไม่ซ้ำคน) ขั้นผู้บังคับบัญชาหาเฉพาะในฝ่าย division"""
    query = {"organization": organization, "status": "active"}
    role = step_key
    if step_key == "supervisor":
        if division is None:
            return []
        role = "head"
        query["division"] = division
    users, acting = {}, {}
    for member in models.OrganizationUserRole.objects(roles=role, **query):
        if member.user is None:
            continue
        users.setdefault(member.user.id, member.user)
        # ถือหลายรายการสมาชิก: นับว่ารักษาการเมื่อทุกรายการเป็นรักษาการ (กฎเดียวกับ is_acting_for_step)
        acting[member.user.id] = acting.get(member.user.id, True) and role in member.acting_roles
    return [EligibleApprover(user, acting[user_id]) for user_id, user in users.items()]


@dataclasses.dataclass(frozen=True)
class HeldRoles:
    """role ที่ user ถือใน org และฝ่ายที่เป็นหัวหน้า โหลดครั้งเดียวแล้วใช้ตรวจได้หลายคำขอ"""

    keys: frozenset = frozenset()
    head_division_ids: frozenset = frozenset()


def held_roles(organization: "models.Organization", user: "models.User | None") -> HeldRoles:
    if user is None:
        return HeldRoles()
    keys, head_division_ids = set(), set()
    for member in (
        models.OrganizationUserRole.objects(organization=organization, user=user, status="active")
        .no_dereference()
        .only("roles", "division")
    ):
        keys.update(member.roles)
        if "head" in member.roles and member.division is not None:
            head_division_ids.add(_ref_id(member.division))
    return HeldRoles(frozenset(keys), frozenset(head_division_ids))


def _holds_step_role(app: "models.CarReservation", step_key: str, held: HeldRoles) -> bool:
    if step_key == "supervisor":
        # หัวหน้าฝ่ายที่ยื่นเองอนุมัติขั้นนี้เองได้ (ชั่วคราว รอยืนยันกับกอง)
        return app.division is not None and _ref_id(app.division) in held.head_division_ids
    return step_key in held.keys


def _may_decide(app: "models.CarReservation", user: "models.User", held: HeldRoles) -> bool:
    """กฎเดียวของ "ใครตัดสินขั้นปัจจุบันได้": ถือ role ของขั้น และเป็นคนที่ขั้นก่อนหน้าเลือก

    ขั้นผู้บังคับบัญชาไม่มีใครเลือกให้: หัวหน้าทุกคนของฝ่ายตัดสินได้
    """
    key = current_step_key(app)
    if key is None or not _holds_step_role(app, key, held):
        return False
    return key == "supervisor" or _ref_id(app.assigned_approvers.get(key)) == user.id


def can_act(app, user):
    if user is None or current_step_key(app) is None:
        return False
    return _may_decide(app, user, held_roles(app.organization, user))


def next_step_key(app: "models.CarReservation") -> str | None:
    """ขั้นที่ผู้อนุมัติขั้นปัจจุบันต้องเลือกคนให้ (ขั้นสุดท้ายของเส้นทางคืน None)"""
    if current_step_key(app) is None or app.current_step + 1 >= len(app.route_snapshot):
        return None
    return app.route_snapshot[app.current_step + 1]


def no_approver_error(step_key):
    return f"ยังไม่มีผู้ดำรงตำแหน่ง{step_label(step_key)} กรุณาติดต่อผู้ดูแลระบบ"


def _choose_approver(app, step_key, chosen) -> EligibleApprover:
    """ตรวจคนที่เลือกให้ขั้น step_key: ไม่ได้เลือกแต่มีคนเดียวก็ใช้คนนั้น"""
    candidates = eligible_approvers(app.organization, step_key, app.division)
    if not candidates:
        raise ApproverError(no_approver_error(step_key))
    if chosen is None:
        if len(candidates) > 1:
            raise ApproverError(f"กรุณาเลือก{step_label(step_key)}")
        return candidates[0]
    for candidate in candidates:
        if candidate.user.id == chosen.id:
            return candidate
    raise ApproverError(f"ผู้ที่เลือกไม่ได้ดำรงตำแหน่ง{step_label(step_key)}")


def current_approver(app: "models.CarReservation") -> "models.User | None":
    """คนที่ถูกเลือกให้ตัดสินขั้นปัจจุบัน"""
    return app.assigned_approvers.get(current_step_key(app) or "")


def approver_choosers(app: "models.CarReservation") -> list:
    """ผู้ที่เลือกหรือเปลี่ยนผู้อนุมัติของขั้นปัจจุบันได้

    คือผู้อนุมัติขั้นก่อนหน้าคนเดียว ถ้าเขาไม่ได้ถือ role นั้นแล้วจึงเป็น admin ของ org
    """
    if current_step_key(app) is None or app.current_step == 0:
        return []
    previous_key = app.route_snapshot[app.current_step - 1]
    chooser = next(
        (a.decided_by for a in reversed(app.step_approvals) if a.step_key == previous_key), None
    )
    if chooser is not None and _holds_step_role(
        app, previous_key, held_roles(app.organization, chooser)
    ):
        return [chooser]
    return members_with_role(app.organization, "admin")


def requests_left_without_approver(
    organization: "models.Organization",
    user: "models.User",
    lost_roles: set[str],
    division: "models.Division | None" = None,
) -> list["models.CarReservation"]:
    """คำขอที่ต้องมีคนเลือกผู้อนุมัติใหม่ เพราะ user เพิ่งหลุดจาก lost_roles (role head = หัวหน้าของฝ่าย division)

    คือคำขอที่รอ user อยู่ และคำขอที่ผู้อนุมัติหลุดไปก่อนแล้วโดย user เป็นคนที่ต้องเลือกใหม่ (หน้าที่ย้ายไป admin)
    """
    stranded = []
    for app in models.CarReservation.objects(
        organization=organization, status="pending", current_step__gt=0
    ):
        key = current_step_key(app)
        if key in (None, "supervisor"):
            continue
        approver = current_approver(app)
        if approver is not None and _may_decide(app, approver, held_roles(organization, approver)):
            continue
        previous_key = app.route_snapshot[app.current_step - 1]
        if previous_key == "supervisor":
            lost_previous = (
                "head" in lost_roles
                and division is not None
                and _ref_id(app.division) == _ref_id(division)
            )
        else:
            lost_previous = previous_key in lost_roles
        was_waiting = key in lost_roles and _ref_id(approver) == user.id
        was_chooser = lost_previous and any(
            a.step_key == previous_key and _ref_id(a.decided_by) == user.id
            for a in app.step_approvals
        )
        if was_waiting or was_chooser:
            stranded.append(app)
    return stranded


def can_change_approver(app: "models.CarReservation", user: "models.User | None") -> bool:
    return user is not None and user in approver_choosers(app)


def _approver_change(step_key, old, chosen: EligibleApprover):
    return models.car_reservations.FieldChange(
        field=APPROVER_CHANGE_FIELD,
        label=step_label(step_key),
        old=old.get_name() if isinstance(old, models.User) else NO_VALUE_TEXT,
        new=chosen.label,
    )


def change_approver(app, user, new_approver):
    """เปลี่ยนคนที่ต้องตัดสินขั้นปัจจุบัน (หรือเลือกให้คำขอที่ยังไม่มีคน) และลงประวัติ

    อัปเดตแบบ atomic (ดู _update_if)
    """
    if not can_change_approver(app, user):
        raise FlowError("ไม่มีสิทธิ์เปลี่ยนผู้อนุมัติของคำขอนี้")
    key = current_step_key(app)
    if new_approver is None:
        raise ApproverError(f"กรุณาเลือก{step_label(key)}")
    chosen = _choose_approver(app, key, new_approver)
    old = current_approver(app)
    if _ref_id(old) == chosen.user.id:
        raise ApproverError("ผู้ที่เลือกเป็นผู้อนุมัติของขั้นนี้อยู่แล้ว")
    log = _new_log(
        "approver_changed", user, step_key=key, changes=[_approver_change(key, old, chosen)]
    )
    field = f"assigned_approvers.{key}"
    _update_if(
        app,
        {
            "status": "pending",
            "current_step": app.current_step,
            field: old.to_dbref() if isinstance(old, models.User) else old,
        },
        {field: chosen.user.to_dbref()},
        log,
    )


def is_acting_for_step(
    app: "models.CarReservation", user: "models.User", step_key: str
) -> bool:
    """user ถือ role ของขั้นนี้ในฐานะรักษาการ (ขั้นผู้บังคับบัญชา = role head ของฝ่ายในคำขอ)"""
    query = {"organization": app.organization, "user": user, "status": "active"}
    role = step_key
    if step_key == "supervisor":
        role = "head"
        query["division"] = app.division
    members = list(models.OrganizationUserRole.objects(roles=role, **query))
    return bool(members) and all(role in member.acting_roles for member in members)


def can_print_paper(
    app: "models.CarReservation", user: "models.User | None", roles: ViewerRoles | None = None
) -> bool:
    """ออกใบขอใช้รถได้เมื่อคำขออนุมัติแล้ว (active) หรือเสร็จสิ้น (completed) และเฉพาะ
    ผู้ขอ, ผู้อนุมัติ/หัวหน้าฝ่าย (รวมผู้จัดรถ) หรือ admin ของ org ส่วนการเงินออกได้เฉพาะใบที่ส่งเบิกแล้ว

    คำขอที่อนุมัติแล้วแต่ผู้ดูยังไม่เห็นผล (can_see_progress) ยังออกไม่ได้ เพราะใบขอบอกว่าอนุมัติแล้ว
    """
    if user is None or app.status not in ("active", "completed"):
        return False
    if app.status == "active" and not can_see_progress(app, user, roles=roles):
        return False
    return (
        _ref_id(app.creator) == user.id
        or is_approver(app.organization, user)
        or has_role(app.organization, user, "admin")
        or (app.reimbursement_sent_at is not None and has_role(app.organization, user, "finance"))
    )


def can_confirm_cancel(app, user):
    return app.status == "cancel_requested" and has_role(
        app.organization, user, "dispatcher"
    )


def is_approver(organization, user):
    """ผู้ใช้อนุมัติได้อย่างน้อยหนึ่งขั้นใน org นี้: ถือ role ผู้อนุมัติ หรือเป็นหัวหน้าฝ่ายที่ active"""
    if user is None:
        return False
    return (
        models.OrganizationUserRole.objects(
            organization=organization,
            user=user,
            status="active",
            roles__in=["head", *models.organizations.RESERVATION_APPROVER_ROLE_KEYS],
        ).first()
        is not None
    )


def is_driver_only(organization, user):
    """พนักงานขับรถล้วน (ถือ role driver แต่ไม่ได้อนุมัติ) ไม่ได้ขอใช้รถ: ใช้หน้างานของตัวเองแทนหน้าคำขอ"""
    return has_role(organization, user, "driver") and not is_approver(
        organization, user
    )


def inbox_for(organization, user):
    """คำขอที่รออนุมัติหรือรอรับทราบการยกเลิก และ user ทำแทนขั้นปัจจุบันได้ เรียงตามวันเดินทาง"""
    ids = _inbox_ids(organization, user)
    if not ids:
        return []
    return list(models.CarReservation.objects(id__in=ids).order_by("departure_datetime"))


def inbox_count(organization, user):
    """จำนวนใน inbox_for โดยไม่โหลดเอกสารเต็ม (sidebar นับทุกหน้า)"""
    return len(_inbox_ids(organization, user))


def _ref_id(value):
    return getattr(value, "id", value)


def _inbox_ids(organization, user):
    """กฎเดียวกับ can_act / can_confirm_cancel แต่โหลด role ของ user ครั้งเดียว แทนการ query ต่อคำขอ"""
    held = held_roles(organization, user)
    if not held.keys:
        return []
    waiting = (
        models.CarReservation.objects(
            organization=organization, status__in=["pending", "cancel_requested"]
        )
        .no_dereference()
        .only("status", "current_step", "route_snapshot", "division", "assigned_approvers")
    )
    return [
        app.id
        for app in waiting
        if (
            "dispatcher" in held.keys
            if app.status == "cancel_requested"
            else _may_decide(app, user, held)
        )
    ]


def assignable_cars(organization):
    return models.vehicles.Car.objects(
        organization=organization, status="active"
    ).order_by("license_plate")


def assignable_drivers(organization):
    members = models.OrganizationUserRole.objects(
        organization=organization, status="active", roles="driver"
    )
    return [member.user for member in members if member.user is not None]


# ผู้ดูสถิติภาระงานพนักงานขับรถ: ผู้จัดรถ ผู้บริหาร และ admin ของ org (admin ของระบบผ่านอยู่แล้ว)
STATS_ROLES = (
    "admin",
    "dispatcher",
    "vehicle_unit_head",
    "strategy_head",
    "physical_director",
)


# ตัวกรองเพิ่มเติมของหน้ารวม: (key, ป้าย) ตัวแรกที่ key ว่าง = ทั้งหมด (ใช้เมื่อค่าที่ส่งมาไม่รู้จัก)
VEHICLE_TYPE_CHOICES = [("", "ทุกประเภทรถ"), *models.vehicles.VEHICLE_TYPES]
# ป้ายสั้นของประเภทใบขอ (ป้ายใน RESERVATION_TYPES เป็นชื่อเอกสารยาว ไม่เหมาะกับตัวเลือกในแถบกรอง)
_JOB_TYPE_LABELS = {
    "domestic": "ในประเทศ",
    "airport": "รับ-ส่งสนามบิน",
    "welfare": "สวัสดิการ",
    "abroad": "ต่างประเทศ",
}
JOB_TYPE_CHOICES = [("", "ทุกประเภทงาน")] + [
    (key, _JOB_TYPE_LABELS.get(key, label)) for key, label in models.car_reservations.RESERVATION_TYPES
]
AVAILABILITY_CHOICES = [("", "ทั้งหมด"), ("free", "ว่างตอนนี้"), ("busy", "ติดงานอยู่ตอนนี้")]


@dataclasses.dataclass
class DriverWorkload:
    """ภาระงานของ พขร. หนึ่งคนช่วง `days` วันล่าสุด (งานที่นับ = เสร็จสิ้นหรือ active)"""

    driver: object
    in_hours_jobs: int = 0
    ot_jobs: int = 0
    hours: float = 0.0
    km: int = 0
    upcoming: int = 0
    upcoming_hours: float = 0.0
    busy: bool = False
    ot_hours: float = 0.0
    off_day_jobs: int = 0
    overnight_jobs: int = 0

    @property
    def trips(self):
        """จำนวนเที่ยวที่ทำแล้ว = งานในเวลา + งาน OT"""
        return self.in_hours_jobs + self.ot_jobs


class DriverJob:
    """งานหนึ่งชุด (assignment) ของ พขร. หนึ่งคนในคำขอหนึ่งใบ

    คำขอที่มีหลายชุดกลายเป็นหลายงาน ตามชุดของแต่ละ พขร. ช่องของชุด (รถ พขร. OT ระยะทาง เวลาเริ่ม/ปิด)
    มาจาก assignment ส่วนช่องอื่น (วันออก-กลับ สถานที่ ผู้ขอ ฯลฯ) อ่านผ่านไปที่คำขอ
    จึงใช้แทนคำขอใน template ที่เคยวนงานของ พขร. ได้
    """

    def __init__(self, reservation, assignment):
        self.reservation = reservation
        self.assignment = assignment

    @property
    def id(self):
        return self.reservation.id

    @property
    def car(self):
        return self.assignment.car

    @property
    def feedback_key(self):
        """(id คำขอ, id รถ): แบบประเมินผูกกับคู่นี้ ไม่ใช่คำขออย่างเดียว"""
        return (self.reservation.id, self.assignment.car.id if self.assignment.car else None)

    @property
    def driver(self):
        return self.assignment.driver

    @property
    def is_overtime(self):
        return self.assignment.is_overtime

    @property
    def distance_km(self):
        return self.assignment.distance_km

    @property
    def started_at(self):
        return self.assignment.started_at

    @property
    def completed_at(self):
        return self.assignment.completed_at

    def __getattr__(self, name):
        # เรียกเฉพาะเมื่อหา attribute ปกติไม่เจอ: อ่านต่อจากคำขอ (กัน recursion ตอนยังไม่มี reservation)
        if name == "reservation" or name.startswith("__"):
            raise AttributeError(name)
        return getattr(self.reservation, name)


def worked_hours(job, reservation=None):
    """ชั่วโมงทำงานของงานที่เกิดแล้ว: เวลาเริ่ม/ปิดงานจริง ถ้าไม่มีใช้เวลาออก/กลับตามใบขอ

    job = DriverJob หรือ assignment (ส่งคำขอที่ assignment นั้นอยู่เป็น reservation)
    """
    reservation = reservation or job
    started = job.started_at or reservation.departure_datetime
    finished = job.completed_at or reservation.return_datetime or started
    return (finished - started).total_seconds() / 3600


def booked_hours(job, reservation=None):
    """ชั่วโมงที่จองไว้ของงานที่ยังไม่เกิด ตามเวลาออก-กลับในใบขอ"""
    reservation = reservation or job
    return (
        reservation.return_datetime - reservation.departure_datetime
    ).total_seconds() / 3600


def _jobs_of(reservations, drivers, car_ids=None):
    """DriverJob ของทุกชุดที่ พขร. อยู่ในรายการ drivers (เรียงตามคำขอที่ส่งมา)

    car_ids (ไม่ระบุ = ไม่กรอง): เก็บเฉพาะชุดที่รถอยู่ใน car_ids เทียบจาก id ของรถที่ถูก dereference พร้อมกัน
    ทั้งรายการชุดของคำขออยู่แล้ว (ไม่ query ต่อชุด) คำขอสองคันที่รถตรงแค่คันเดียวจึงนับเฉพาะชุดนั้น
    """
    ids = {driver.id for driver in drivers}
    return [
        DriverJob(reservation, assignment)
        for reservation in reservations
        for assignment in reservation.assignments
        if assignment.driver is not None
        and assignment.driver.id in ids
        and (car_ids is None or getattr(assignment.car, "id", None) in car_ids)
    ]


def _counted_until(now, until=None):
    """เวลาสิ้นสุดของงานที่นับว่าทำแล้ว: until แต่ไม่เกิน now"""
    return now if until is None else min(until, now)


def driver_jobs(organization, driver, *, now, since, until=None):
    """(งานที่ออกเดินทางแล้วช่วง since..until ใหม่ก่อน, งาน active ที่ยังไม่ออก เรียงตามวันออก)

    until ไม่ระบุ = now และไม่เกิน now เสมอ (งานที่ยังไม่ออกเดินทางไม่นับเป็นงานที่ทำแล้ว)
    ใช้เงื่อนไขเดียวกับ driver_workload ตัวเลขในหน้ารายคนจึงตรงกับตารางรวม
    คำขอที่มีหลายชุดนับเฉพาะชุดของ driver (เป็น DriverJob หนึ่งงานต่อชุด)
    """
    done = models.CarReservation.objects(
        organization=organization,
        assignments__driver=driver,
        status__in=["completed", "active"],
        departure_datetime__gte=since,
        departure_datetime__lte=_counted_until(now, until),
    ).order_by("-departure_datetime")
    upcoming = models.CarReservation.objects(
        organization=organization,
        assignments__driver=driver,
        status="active",
        departure_datetime__gt=now,
    ).order_by("departure_datetime")
    return _jobs_of(done, [driver]), _jobs_of(upcoming, [driver])


def driver_workload(
    organization,
    *,
    now,
    window_start,
    window_end,
    days=30,
    since=None,
    until=None,
    vehicle_type=None,
    request_type=None,
):
    """แถวภาระงานของ พขร. ที่จัดได้ทุกคน เรียงงานล่าสุดน้อยไปมาก แล้วชั่วโมงน้อยไปมาก

    นับงานรายชุด (assignment) ที่ออกเดินทางตั้งแต่ `since` (ไม่ระบุ = ย้อนหลัง `days` วัน) ถึง `until`
    (ไม่ระบุ = `now`; ระบุแล้วก็ไม่เกิน `now` เสมอ เพราะงานที่ยังไม่ออกเดินทางไม่นับเป็นงานที่ทำแล้ว)
    คำขอที่มีสองชุดนับให้ พขร. แต่ละคนแยกกัน ด้วย OT และเวลาของชุดนั้น
    km = ผลรวมระยะทาง (เลข กม. กลับ - ออก) ของงานที่ปิดแล้ว
    upcoming / upcoming_hours = งาน active ที่ยังไม่ออกเดินทาง และชั่วโมงที่จองไว้ตามใบขอ
    (นับจาก `now` เสมอ ไม่ขึ้นกับช่วง since..until)
    vehicle_type / request_type (ไม่ระบุ = ทุกประเภท): นับเฉพาะชุดที่รถเป็นประเภทนั้น / คำขอเป็นประเภทนั้น
    ใช้กับทุกตัวเลขรวมถึง upcoming (ให้ภาพที่กรองแล้วสอดคล้องกัน) แต่ไม่กระทบ busy;
    หารถด้วย query เดียวต่อการเรียก ไม่ query ต่องาน
    ot_hours = ผลรวมชั่วโมงทำงาน (worked_hours) ของงานที่ผู้จัดรถติ๊ก OT เป็นค่าประมาณ:
    OT คือเครื่องหมายที่ผู้จัดรถติ๊กต่อชุด ไม่ได้คำนวณจากเวลานอกเวลาราชการ จึงนับทั้งงานเป็นชั่วโมง OT
    off_day_jobs = งานที่วันออกเดินทางเป็นเสาร์/อาทิตย์
    overnight_jobs = งานที่วันกลับ (เวลาปิดงานจริง ไม่มีใช้เวลากลับตามใบขอ) เป็นวันที่หลังวันออกเดินทาง
    """
    rows = {
        driver.id: DriverWorkload(driver=driver)
        for driver in assignable_drivers(organization)
    }
    drivers = [row.driver for row in rows.values()]
    since = since or now - datetime.timedelta(days=days)
    counted_until = _counted_until(now, until)
    filters = {}
    car_ids = None
    if vehicle_type:
        cars = list(
            models.Car.objects(
                organization=organization, vehicle_type=vehicle_type
            ).only("id")
        )
        car_ids = {car.id for car in cars}
        filters["assignments__car__in"] = cars
    if request_type:
        filters["request_type"] = request_type
    jobs = models.CarReservation.objects(
        organization=organization,
        assignments__driver__in=drivers,
        status__in=["completed", "active"],
        departure_datetime__gte=since,
        departure_datetime__lte=counted_until,
        **filters,
    )
    for job in _jobs_of(jobs, drivers, car_ids):
        row = rows[job.driver.id]
        hours = worked_hours(job)
        if job.is_overtime:
            row.ot_jobs += 1
            row.ot_hours += hours
        else:
            row.in_hours_jobs += 1
        row.hours += hours
        row.km += job.distance_km or 0
        departed = job.departure_datetime.date()
        if not utils.business_days.is_business_day(departed):
            row.off_day_jobs += 1
        returned = job.completed_at or job.return_datetime
        if returned is not None and returned.date() > departed:
            row.overnight_jobs += 1
    ahead = models.CarReservation.objects(
        organization=organization,
        assignments__driver__in=drivers,
        status__in=["pending", "active", "cancel_requested"],
        return_datetime__gt=window_start,
        departure_datetime__lt=window_end,
    )
    for job in _jobs_of(ahead, drivers):
        rows[job.driver.id].busy = True
    for job in _jobs_of(
        models.CarReservation.objects(
            organization=organization,
            assignments__driver__in=drivers,
            status="active",
            departure_datetime__gt=now,
            **filters,
        ),
        drivers,
        car_ids,
    ):
        row = rows[job.driver.id]
        row.upcoming += 1
        row.upcoming_hours += booked_hours(job)
    return sorted(
        rows.values(), key=lambda row: (row.in_hours_jobs + row.ot_jobs, row.hours)
    )


ALREADY_HANDLED = "คำขอนี้เพิ่งถูกดำเนินการโดยผู้อื่น กรุณาเปิดหน้าใหม่แล้วตรวจสอบอีกครั้ง"

# ยืมรถ (DIIS) ใช้รถคันเดียวกัน: คำขอที่ยังไม่จบและมีรถแล้วนับว่าจองรถคันนั้น
DIIS_BOOKED_STATUSES = ["pending on header", "pending on director", "pending on admin", "active"]


def _unchanged_step(app):
    """เงื่อนไขของ _save_if: คำขอยังรอขั้นนี้ และคนที่ถูกเลือกของขั้นนี้ยังเป็นคนเดิม"""
    key = current_step_key(app)
    expected = {"status": "pending", "current_step": app.current_step}
    if key != "supervisor":
        assigned = app.assigned_approvers.get(key)
        # MongoEngine แปลง User ใน MapField ผิดรูปแบบเมื่อใช้เป็นเงื่อนไข ต้องส่งเป็น DBRef ตามที่เก็บจริง
        if isinstance(assigned, models.User):
            assigned = assigned.to_dbref()
        expected[f"assigned_approvers__{key}"] = assigned
    return expected


def _save_if(app, **expected):
    """บันทึกเฉพาะเมื่อ state ใน DB ยังเป็นค่าตอนตรวจสิทธิ์ สองคนกดพร้อมกัน คนที่สองได้ FlowError แทนการเขียนทับ"""
    try:
        app.save(save_condition=expected)
    except me.errors.SaveConditionError:
        raise ConcurrentChangeError(ALREADY_HANDLED)


def _update_if(app, expected, values, log):
    """เหมือน _save_if แต่ $set เฉพาะ values และ $push log เดียว ไม่ save ทั้งเอกสาร

    ประวัติที่คนอื่นเพิ่มหลังจากเราโหลดคำขอ (เช่นผู้จัดรถแก้ OT หรือเปลี่ยนผู้อนุมัติ) จึงไม่ถูกเขียนทับ
    """
    result = models.CarReservation._get_collection().update_one(
        {"_id": app.id, **expected},
        {"$set": values, "$push": {"audit_logs": log.to_mongo()}},
    )
    if not result.matched_count:
        raise ConcurrentChangeError(ALREADY_HANDLED)
    app.reload()


def diis_bookings_overlapping(organization, start, end, car=None):
    """ใบยืมรถ DIIS (ระบบเดิม) ของ org ที่ยังจองรถอยู่และเวลาทับ [start, end) ระบุ car = เฉพาะรถคันนั้น

    QuerySet ที่ทั้ง `_car_booked_by_diis` และหน้าตารางรถใช้ เพื่อให้สิ่งที่เห็นบนจอตรงกับที่ server บล็อก
    """
    match = {}
    if car is not None:
        match["car"] = car
    return models.vehicle_applications.CarApplication.objects(
        organization=organization,
        status__in=DIIS_BOOKED_STATUSES,
        departure_datetime__lt=end,
        return_datetime__gt=start,
        **match,
    )


def _car_booked_by_diis(app, car):
    return diis_bookings_overlapping(
        app.organization, app.departure_datetime, app.return_datetime, car=car
    ).first()


def _car_is_taken(app, car):
    """คำขอที่จองรถคันนี้ทับเวลา (CarReservation) หรือใบยืมรถ DIIS ที่ทับเวลา ไม่มีเป็น None
    """
    return _overlapping_bookings(app, car=car).first() or _car_booked_by_diis(app, car)


def _car_conflict_error(car, taken):
    """taken จาก _car_is_taken: คำขอในระบบนี้ได้ CarConflictError (ลิงก์ได้) ใบยืม DIIS ไม่มีหน้ารายละเอียดในโมดูลนี้ จึงเป็นข้อความธรรมดา"""
    if isinstance(taken, models.CarReservation):
        return CarConflictError(car, taken)
    return FlowError(
        f"รถ {car.license_plate} มีงานช่วงเวลานี้แล้ว (ถูกยืมผ่านระบบยืมรถเดิม)"
    )


# สถานะของคำขอที่ยังจองรถ/พขร. อยู่ (ผ่านขั้นจัดรถแล้วและยังไม่จบ) ใช้ตัดสินว่าเวลาชนกันไหม
OCCUPYING_STATUSES = ["pending", "active", "cancel_requested"]


def overlapping_reservations(
    organization,
    start,
    end,
    *,
    exclude_id=None,
    car=None,
    driver=None,
):
    """คำขอของ org ที่มีชุดรถ/พขร. และเวลา [departure, return) ทับ [start, end) (เฉพาะสถานะใน OCCUPYING_STATUSES)

    car/driver เป็นเงื่อนไขของชุดเดียวกัน (ชุดที่ใช้รถคันนั้นกับ พขร. คนนั้น) ไม่ระบุ = ชุดใดก็ได้
    exclude_id = ข้ามคำขอนี้ (ตัวคำขอที่กำลังจัดรถ)
    คืน QuerySet
    """
    match = {}
    if car is not None:
        match["car"] = car
    if driver is not None:
        match["driver"] = driver
    query = {}
    if exclude_id is not None:
        query["id__ne"] = exclude_id
    return models.CarReservation.objects(
        organization=organization,
        status__in=OCCUPYING_STATUSES,
        departure_datetime__lt=end,
        return_datetime__gt=start,
        assignments__match=match,
        **query,
    )


def _overlapping_bookings(app, car=None, driver=None):
    """คำขออื่นของ org ที่จองรถ/คนขับคนเดียวกันเวลาทับกับ app (ดู overlapping_reservations)"""
    return overlapping_reservations(
        app.organization,
        app.departure_datetime,
        app.return_datetime,
        exclude_id=app.id,
        car=car,
        driver=driver,
    )


def _assignment_inputs(assignments, car, driver, is_overtime):
    """[(รถ, พขร., OT)] จากรายการชุด (dict หรือ object ที่มี car/driver/is_overtime) หรือ car/driver เดี่ยวแบบเดิม"""
    if assignments is None:
        if car is None and driver is None:
            return []
        return [(car, driver, bool(is_overtime))]
    return [
        (
            _field_of(item, "car"),
            _field_of(item, "driver"),
            bool(_field_of(item, "is_overtime", False)),
        )
        for item in assignments
    ]


def _field_of(item, name, default=None):
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _validate_dispatch(app, inputs, reduce_reason):
    """ตรวจชุดรถ+พขร. ที่ผู้จัดรถเลือก (ครบตามจำนวน หรือน้อยกว่าพร้อมเหตุผล ไม่ซ้ำ พร้อมใช้ และไม่ชนเวลา)

    คืนจำนวนรถที่ผู้ขอขอ ยก FlowError/CarConflictError ถ้าไม่ผ่าน
    """
    if not inputs or any(car is None or driver is None for car, driver, _ in inputs):
        raise FlowError(CAR_AND_DRIVER_REQUIRED)
    required = models.car_reservations.required_vehicle_count(app)
    if len(inputs) > required:
        raise FlowError(too_many_vehicles_error(required))
    if len(inputs) < required and not (reduce_reason or "").strip():
        raise FlowError(REDUCE_REASON_REQUIRED)
    cars = [car for car, _, _ in inputs]
    drivers = [driver for _, driver, _ in inputs]
    if len({car.id for car in cars}) < len(cars):
        raise FlowError(DUPLICATE_CAR)
    if len({driver.id for driver in drivers}) < len(drivers):
        raise FlowError(DUPLICATE_DRIVER)
    assignable_car_ids = {car.id for car in assignable_cars(app.organization)}
    assignable_driver_ids = {d.id for d in assignable_drivers(app.organization)}
    if any(car.id not in assignable_car_ids for car in cars) or any(
        driver.id not in assignable_driver_ids for driver in drivers
    ):
        raise FlowError(CAR_OR_DRIVER_NOT_ASSIGNABLE)
    for car in cars:
        taken = _car_is_taken(app, car)
        if taken:
            raise _car_conflict_error(car, taken)
    return required


def approve(
    app,
    user,
    comment="",
    car=None,
    driver=None,
    extra_travelers="",
    is_overtime=False,
    *,
    assignments=None,
    reduce_reason="",
    next_approver=None,
):
    """อนุมัติขั้นปัจจุบัน และส่งต่อให้ `next_approver` (มีผู้มีสิทธิ์คนเดียวไม่ต้องส่งมา)

    ขั้นผู้จัดรถต้องจัดรถให้ครบ: `assignments` = รายการ {car, driver, is_overtime} (หรือ car/driver เดี่ยว
    แบบเดิมเป็นชุดเดียว) ครบตามจำนวนรถที่ผู้ขอขอ หรือน้อยกว่าพร้อม `reduce_reason` (ลด details.vehicle_count
    และลง log vehicle_count_reduced) ถ้ารถคันใดชนเวลาหลัง save ทั้งการจัดรถถูกถอยกลับ
    """
    if not can_act(app, user):
        raise FlowError("ไม่มีสิทธิ์อนุมัติขั้นนี้")

    key = current_step_key(app)
    step = app.current_step
    is_acting = is_acting_for_step(app, user, key)
    next_key = next_step_key(app)
    chosen = _choose_approver(app, next_key, next_approver) if next_key else None
    unchanged = _unchanged_step(app)
    previous = _DispatchState(app)
    audit_comment = comment
    changes = []
    if key == "dispatcher":
        inputs = _assignment_inputs(assignments, car, driver, is_overtime)
        required = _validate_dispatch(app, inputs, reduce_reason)
        slots = max(len(inputs), len(app.assignments))
        before = _assignment_snapshot(app, slots)
        app.assignments = [
            models.car_reservations.CarAssignment(
                car=car_, driver=driver_, is_overtime=is_overtime_
            )
            for car_, driver_, is_overtime_ in inputs
        ]
        if asks_extra_travelers(app):
            app.extra_travelers = extra_travelers
        changes = diff_fields(
            before, _assignment_snapshot(app, slots), _assignment_labels(slots)
        )
        if len(inputs) < required:
            app.details.vehicle_count = len(inputs)
            _log(
                app,
                "vehicle_count_reduced",
                user,
                step_key=key,
                comment=reduce_reason.strip(),
                changes=[
                    models.car_reservations.FieldChange(
                        field="vehicle_count",
                        label=REDUCE_FIELD_LABEL,
                        old=str(required),
                        new=str(len(inputs)),
                    )
                ],
                is_acting=is_acting,
            )
        audit_comment = "จัดรถ " + ", ".join(
            f"{car_.license_plate} พนักงานขับรถ {driver_.get_name()}"
            for car_, driver_, _ in inputs
        )
        if comment:
            audit_comment += f" ({comment})"
    if chosen:
        app.assigned_approvers[next_key] = chosen.user
        # เก็บเป็น changes ไม่ใช่ข้อความ: ผู้ที่ยังไม่เห็นรถถูกตัดข้อความของขั้นผู้จัดรถออก
        changes = [*changes, _approver_change(next_key, None, chosen)]
    app.step_approvals.append(
        models.car_reservations.StepApproval(
            step_key=key,
            label=step_label(key),
            decision="approved",
            decided_by=user,
            decided_at=datetime.datetime.now(),
            comment=comment,
            signature=signature_snapshot(user),
            is_acting=is_acting,
        )
    )
    _log(
        app,
        "approved",
        user,
        step_key=key,
        comment=audit_comment,
        changes=changes,
        is_acting=is_acting,
    )
    app.current_step += 1
    if app.current_step >= len(app.route_snapshot):
        app.status = "active"
    _save_if(app, **unchanged)
    if key == "dispatcher":
        # ผู้จัดรถอีกคนจัดรถคันเดียวกันช่วงเวลาเดียวกันในจังหวะเดียวกัน: ถอยการจัดรถทั้งหมดของเรา ไม่ให้รถถูกจองซ้อน
        for assigned_car in app.cars:
            taken = _car_is_taken(app, assigned_car)
            if taken:
                _undo_dispatch(app, step, previous)
                raise _car_conflict_error(assigned_car, taken)


class _DispatchState:
    """สถานะของคำขอก่อนขั้นอนุมัติหนึ่งขั้น ไว้ถอยกลับถ้ารถชนหลัง save"""

    def __init__(self, app):
        self.assignments = list(app.assignments)
        self.extra_travelers = app.extra_travelers
        self.vehicle_count = getattr(app.details, "vehicle_count", None)
        self.log_count = len(app.audit_logs)
        self.assigned_approvers = app.to_mongo().get("assigned_approvers", {})


def _undo_dispatch(app, step, previous):
    """ถอยทั้งขั้นผู้จัดรถ: ชุดรถ จำนวนรถ ขั้น/สถานะ ผู้อนุมัติขั้นถัดไป รายการอนุมัติ และ log ที่ขั้นนี้เพิ่ม

    ทำใน update เดียวและมีเงื่อนไขว่าคำขอยังอยู่ที่ขั้นถัดไป
    """
    values = {
        "current_step": step,
        "status": "pending",
        "assignments": [a.to_mongo() for a in previous.assignments],
        "extra_travelers": previous.extra_travelers,
        "assigned_approvers": previous.assigned_approvers,
    }
    if previous.vehicle_count is not None:
        values["details.vehicle_count"] = previous.vehicle_count
    models.CarReservation._get_collection().update_one(
        {"_id": app.id, "current_step": step + 1},
        {
            "$set": values,
            "$pop": {"step_approvals": 1},
            # $slice ตัดกลับเหลือจำนวน log ก่อนอนุมัติ (ขั้นนี้อาจเพิ่มสองรายการ)
            "$push": {"audit_logs": {"$each": [], "$slice": previous.log_count}},
        },
    )
    app.reload()


def deny(app, user, comment):
    if not can_act(app, user):
        raise FlowError("ไม่มีสิทธิ์ดำเนินการขั้นนี้")
    if not comment or not comment.strip():
        raise FlowError("ต้องระบุเหตุผลที่ไม่อนุมัติ")

    key = current_step_key(app)
    unchanged = _unchanged_step(app)
    is_acting = is_acting_for_step(app, user, key)
    app.step_approvals.append(
        models.car_reservations.StepApproval(
            step_key=key,
            label=step_label(key),
            decision="denied",
            decided_by=user,
            decided_at=datetime.datetime.now(),
            comment=comment,
            is_acting=is_acting,
        )
    )
    _log(app, "denied", user, step_key=key, comment=comment, is_acting=is_acting)
    app.status = "denied"
    _save_if(app, **unchanged)


def can_cancel(app, user):
    return user == app.creator and app.status in ("pending", "active")


def cancel(app, user, reason=""):
    if not can_cancel(app, user):
        raise FlowError("ไม่มีสิทธิ์ยกเลิกคำขอนี้")
    status = "cancel_requested" if app.assignments else "cancelled"
    _update_if(
        app,
        {"status": app.status, "current_step": app.current_step},
        {"status": status},
        _new_log(status, user, comment=reason),
    )


def confirm_cancel(app, user):
    if not can_confirm_cancel(app, user):
        raise FlowError("ไม่มีสิทธิ์รับทราบการยกเลิก")
    app.status = "cancelled"
    _log(
        app,
        "cancel_confirmed",
        user,
        step_key="dispatcher",
        is_acting=is_acting_for_step(app, user, "dispatcher"),
    )
    _save_if(app, status="cancel_requested")


def _owns(app, assignment):
    """assignment เป็นชุดของคำขอนี้จริง (กันส่งชุดของคำขออื่นเข้ามา)"""
    return (
        assignment is not None
        and app.get_assignment(assignment.assignment_id) is not None
    )


def can_set_overtime(app, user, assignment):
    """ผู้จัดรถแก้สถานะ OT ของชุดนี้ได้หลังจัดรถแล้ว ระหว่างรอผู้อนุมัติขั้นถัดไป เมื่ออนุมัติครบแล้วล็อก (ทุกชุด)"""
    return (
        app.status == "pending"
        and _owns(app, assignment)
        and has_role(app.organization, user, "dispatcher")
    )


def _update_assignment(app, assignment, *, status, guard=None, values=(), log=None):
    """แก้เฉพาะช่องของชุดนี้ในคำขอแบบ atomic (ไม่ save ทั้งเอกสาร) คืน True ถ้าเงื่อนไขผ่านและแก้แล้ว

    ถ้า พขร. สองคนปิดงานของชุดตัวเองพร้อมกัน การ save ทั้งเอกสารจะให้คนหลังเขียนทับชุดของคนแรก
    จึงอัปเดตเฉพาะ element นี้ ($set assignments.$.<ช่อง>) เมื่อ element ที่มี assignment_id นี้ยังเข้าเงื่อนไข guard
    และคำขออยู่ใน status ที่คาดไว้ แล้ว $push log ในคำสั่งเดียวกัน
    ใช้ collection ตรง ๆ เพราะ update() ของ MongoEngine ไม่แปลง FileField ในตำแหน่ง $ (รูปเลขไมล์)
    values = {ชื่อช่อง: ค่า Python} แปลงเป็นค่าของ Mongo ผ่าน field ของ CarAssignment
    """
    fields = models.car_reservations.CarAssignment._fields
    update = {
        "$set": {
            f"assignments.$.{name}": None if value is None else fields[name].to_mongo(value)
            for name, value in dict(values).items()
        }
    }
    if log is not None:
        update["$push"] = {"audit_logs": log.to_mongo()}
    result = models.CarReservation._get_collection().update_one(
        {
            "_id": app.id,
            "status": {"$in": [status] if isinstance(status, str) else list(status)},
            "assignments": {
                "$elemMatch": {"assignment_id": assignment.assignment_id, **(guard or {})}
            },
        },
        update,
    )
    return result.matched_count == 1


def set_overtime(app, user, assignment, is_overtime):
    if not can_set_overtime(app, user, assignment):
        raise FlowError("ไม่มีสิทธิ์แก้สถานะงานนอกเวลา")
    is_overtime = bool(is_overtime)
    note = _assignment_note(app, assignment)
    comment = "ตั้งเป็นงานนอกเวลา (OT)" if is_overtime else "ตั้งเป็นงานในเวลา"
    label = ASSIGNMENT_LABELS["is_overtime"]
    log = _new_log(
        "overtime_changed",
        user,
        step_key="dispatcher",
        comment=f"{comment} ({note})" if note else comment,
        changes=diff_fields(
            {"is_overtime": _yes_no(assignment.is_overtime)},
            {"is_overtime": _yes_no(is_overtime)},
            {"is_overtime": f"{label} ({_plate(assignment)})" if note else label},
        ),
        is_acting=is_acting_for_step(app, user, "dispatcher"),
    )
    if not _update_assignment(
        app,
        assignment,
        status="pending",
        values={"is_overtime": is_overtime},
        log=log,
    ):
        raise ConcurrentChangeError(ALREADY_HANDLED)
    app.reload()


def can_close(app, user, assignment):
    """พขร. ของชุดนี้เท่านั้นที่ปิดงานได้ และต้องเป็นคำขอที่ active และชุดนี้ยังไม่ปิด"""
    return (
        app.status == "active"
        and _owns(app, assignment)
        and not assignment.is_closed
        and assignment.driver is not None
        and assignment.driver == user
        and has_role(app.organization, user, "driver")
    )


def can_view_mileage_photos(app, user, assignment):
    """รูปเลขไมล์ของชุดนี้: ผู้ขอ ผู้จัดรถ/ผู้อนุมัติ และ admin ขององค์กรดูได้ทุกชุด ส่วน พขร. ดูได้เฉพาะชุดของตัวเอง

    พขร. ของอีกคันในคำขอเดียวกันไม่เห็นรูปของชุดนี้ (assignment ต้องเป็นชุดของคำขอนี้จริง)
    """
    if user is None or not _owns(app, assignment):
        return False
    return (
        app.creator == user
        or assignment.driver == user
        or has_role(app.organization, user, "admin")
        or is_approver(app.organization, user)
    )


def can_start(app, user, assignment):
    """พขร. ของชุดนี้กดเริ่มงานได้ (เงื่อนไขเดียวกับการปิดงาน)"""
    return can_close(app, user, assignment)


def start_trip(app, user, assignment):
    """บันทึกเวลาเริ่มงานของชุดนี้ครั้งแรกเท่านั้น: กดซ้ำไม่เปลี่ยนเวลาและไม่ลงประวัติซ้ำ"""
    if not can_start(app, user, assignment):
        raise FlowError("ไม่มีสิทธิ์เริ่มงานนี้")
    if assignment.started_at is not None:
        return
    note = _assignment_note(app, assignment)
    if _update_assignment(
        app,
        assignment,
        status="active",
        guard={"started_at": None, "completed_at": None},
        values={"started_at": datetime.datetime.now()},
        log=_new_log("started", user, comment=note),
    ):
        app.reload()
        return
    # ไม่ผ่านเงื่อนไข: กดซ้ำจากอีกแท็บ (เริ่มไปแล้ว ไม่ต้องทำอะไร) หรือคำขอ/ชุดเปลี่ยนสถานะไปแล้ว
    app.reload()
    fresh = app.get_assignment(assignment.assignment_id)
    if fresh is not None and fresh.started_at is not None:
        return
    raise ConcurrentChangeError(ALREADY_HANDLED)


def close_trip(
    app,
    user,
    assignment,
    mileage_out,
    mileage_in,
    expense_case,
    fuel_liters=None,
    cost_baht=None,
    client_ip=None,
    photo_in=None,
):
    """ปิดงานของชุดนี้: บันทึกรายงานท้ายใบ (กม. ออก/กลับ น้ำมัน กรณีค่าใช้จ่าย เป็นเงิน) และอัปเดตเลขไมล์รถ

    ปิดงานได้ไม่ต้องเรียงตามวันเดินทาง (คนขับอีกคนลืมปิดก็ไม่ติด) เลขไมล์รถจึงเก็บค่าสูงสุดที่เคยกรอก
    งานเก่าที่มาปิดทีหลังด้วยเลขที่ต่ำกว่าจะไม่ทำให้เลขไมล์รถถอยหลัง

    เขียนเฉพาะชุดนี้แบบ atomic (ปิดซ้ำชุดเดิมได้ ConcurrentChangeError ชุดอื่นของคำขอไม่ถูกแตะ)
    เมื่อทุกชุดปิดครบจึงเปลี่ยนคำขอเป็น completed ครั้งเดียว คืน True ถ้าการเรียกนี้เป็นตัวที่ปิดคำขอ
    หลังเรียก app ถูก reload แล้ว: ถ้าจะอ่านชุดนี้ต่อให้เรียก app.get_assignment(assignment_id) ใหม่
    """
    if not can_close(app, user, assignment):
        raise FlowError("ไม่มีสิทธิ์ปิดงานนี้")
    if mileage_in < mileage_out:
        raise MileageError(MILEAGE_IN_BELOW_OUT)

    car = assignment.car
    report = models.car_reservations.CarAssignment(
        last_mileage_before=mileage_out,
        last_mileage=mileage_in,
        fuel_liters=fuel_liters,
        expense_case=expense_case,
        cost_baht=cost_baht,
    )
    completed_at = datetime.datetime.now()
    networks = app.organization.car_reservation_campus_networks
    closed_off_campus = (
        not utils.campus_network.ip_in_networks(client_ip, networks)
        if networks
        else None
    )
    labels = _trip_report_labels(app, assignment)
    log = _new_log(
        "completed",
        user,
        comment=_assignment_note(app, assignment),
        changes=diff_fields(
            _trip_report_snapshot(assignment), _trip_report_snapshot(report), labels
        ),
    )
    # ถ่ายเฉพาะเลขไมล์ขากลับ (mileage_photo_out เก็บไว้ให้งานเก่าที่เคยถ่ายสองรูป)
    photo = assignment.mileage_photo_in
    photo.replace(
        photo_in, filename=photo_in.filename, content_type=photo_in.content_type
    )
    closed = False
    try:
        closed = _update_assignment(
            app,
            assignment,
            status="active",
            guard={"completed_at": None},
            values={
                "last_mileage_before": mileage_out,
                "last_mileage": mileage_in,
                "fuel_liters": fuel_liters,
                "expense_case": expense_case,
                "cost_baht": cost_baht,
                "completed_at": completed_at,
                "mileage_photo_in": photo,
                "mileage_photos_at": completed_at,
                "closed_ip": client_ip,
                "closed_off_campus": closed_off_campus,
            },
            log=log,
        )
    finally:
        if not closed:
            photo.delete()  # ไม่ได้ปิด (ปิดซ้ำ/สถานะเปลี่ยน) ไม่ทิ้งรูปค้างใน GridFS
    if not closed:
        raise ConcurrentChangeError(ALREADY_HANDLED)
    if car is not None:
        car.update(max__last_mileage=mileage_in)
        car.reload("last_mileage")
    app.reload()
    return complete_if_all_closed(app)


def complete_if_all_closed(app):
    """พลิกคำขอ active ที่ทุกชุดปิดแล้วเป็น completed คืน True เฉพาะการเรียกที่พลิกได้จริง

    ชุดสุดท้ายที่ปิดเป็นคนพลิก: เงื่อนไข status=active ทำให้สองคนปิดพร้อมกันพลิกได้ครั้งเดียว
    ปิดชุดกับพลิกสถานะเป็นสองคำสั่ง ถ้าโปรเซสล้มคั่นกลาง คำขอจะค้างเป็น active ทั้งที่ทุกชุดปิดแล้ว
    (ไม่มี พขร. คนไหนปิดซ้ำได้) ฟังก์ชันนี้จึงเรียกซ้ำได้อย่างปลอดภัยเพื่อซ่อม: หน้ารายละเอียดและหน้างานของ พขร.
    เรียกทุกครั้งที่เปิด ผู้เรียกที่ได้ True เป็นผู้ส่งอีเมล "completed" ที่ตกหล่น
    """
    if app.status != "active" or not app.all_closed:
        return False
    flipped = models.CarReservation.objects(id=app.id, status="active").update_one(
        set__status="completed"
    )
    app.reload()
    return flipped == 1


def _is_admin(organization, user):
    return "admin" in user.roles or has_role(organization, user, "admin")


def can_confirm_close(app, user, assignment, now=None):
    """ผู้ขอยืนยันเวลาปิดงานของชุดนี้ได้ครั้งเดียว ภายใน 3 วันหลังที่ พขร. ของชุดนั้นปิดงาน

    ผู้ขอคือผู้สร้างคำขอ แต่ถ้าผู้สร้างเป็นผู้จัดรถ (คำขอเร่งด่วน/คำขอแทรก) ไม่มีผู้ขอตัวจริงในระบบ
    จึงให้เฉพาะ admin (ของระบบหรือของ org) ตอบแทน
    """
    if (
        user is None
        or app.status not in ("active", "completed")
        or not _owns(app, assignment)
        or assignment.close_confirmation_status(now) != "pending"
    ):
        return False
    if has_role(app.organization, app.creator, "dispatcher"):
        return _is_admin(app.organization, user)
    return user == app.creator


def confirm_close(
    app, user, assignment, correct, reported_end=None, note="", now=None
):
    """ผู้ขอตอบว่าเวลาเริ่ม/ปิดงานที่ พขร. ของชุดนี้บันทึกถูกต้อง หรือไม่ถูกต้อง (ต้องแจ้งเวลาสิ้นสุดจริง)"""
    if not can_confirm_close(app, user, assignment, now):
        raise FlowError("ไม่มีสิทธิ์ยืนยันเวลาปิดงานนี้")
    if not correct and reported_end is None:
        raise FlowError(CLOSE_REPORTED_END_REQUIRED)
    values = {"close_confirmed_by": user, "close_confirmed_at": now or datetime.datetime.now()}
    note_of_car = _assignment_note(app, assignment)
    if correct:
        values["close_confirmation"] = "confirmed"
        log = _new_log("close_confirmed", user, comment=note_of_car)
    else:
        note = (note or "").strip()
        values.update(
            close_confirmation="disputed",
            close_reported_end=reported_end,
            close_dispute_note=note,
        )
        comment = f"เวลาสิ้นสุดจริง {reported_end.strftime('%d/%m/%Y %H:%M')} น."
        if note:
            comment = f"{comment} ({note})"
        if note_of_car:
            comment = f"{note_of_car}: {comment}"
        log = _new_log("close_disputed", user, comment=comment)
    # ตอบได้ครั้งเดียว: ผู้ขอสองแท็บกดพร้อมกัน คนที่สองไม่ผ่านเงื่อนไข close_confirmation ว่าง
    if not _update_assignment(
        app,
        assignment,
        status=["active", "completed"],
        guard={"completed_at": {"$ne": None}, "close_confirmation": None},
        values=values,
        log=log,
    ):
        raise ConcurrentChangeError(ALREADY_HANDLED)
    app.reload()
