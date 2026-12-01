"""สถิติของระบบจองรถ: แดชบอร์ดพนักงานขับรถ (ตารางรวมและรายคน) สำหรับผู้จัดรถและผู้บริหาร"""

import calendar
import dataclasses
import datetime

from flask import Blueprint, abort, g, render_template, request
from flask_login import current_user

from kampan import models, utils
from kampan.web import acl, forms

module = Blueprint("stats", __name__, url_prefix="/stats")

flow = utils.car_reservation_flow

# ช่วงวันที่ยาวสุดที่เลือกได้ (นับวันแรกและวันสุดท้ายรวมกัน) เกินนี้ใช้เดือนนี้แทน
MAX_RANGE_DAYS = 366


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
class MatrixRow:
    """แถวของ Unified Matrix: rank = ลำดับ (1 = คิวงานน้อยสุด) ในทีมทั้งหมด ไม่ใช่ในแถวที่แสดง

    workload = ชั่วโมงที่ทำแล้ว + ชั่วโมงที่จองไว้ล่วงหน้า; done_pct / booked_pct = ความยาวสองช่วงของแท่ง
    เป็น % ของราง (คนที่ workload สูงสุดเต็มราง); vs_average = above / below / equal เทียบ workload เฉลี่ยทีม
    """

    row: object
    rank: int
    workload: float
    done_pct: float
    booked_pct: float
    vs_average: str
    recommended: bool = False


@dataclasses.dataclass
class Matrix:
    """ตัวเลขรวมของทีมสำหรับการ์ดสรุปและตาราง: คำนวณจาก พขร. ทุกคนที่นับได้ (หลังกรองประเภทรถ/ประเภทงาน)"""

    rows: list
    trips: int
    hours: float
    km: int
    ot_hours: float
    booked_hours: float
    avg_done_hours: float
    drivers_with_upcoming: int
    average_workload: float
    marker_pct: float
    recommended: object = None


def _level(value):
    """ปัดเศษทศนิยมที่เกิดจากการบวก float ก่อนเทียบ/เรียง ให้ค่าที่ควรเท่ากันถือว่าเท่ากัน"""
    return round(value, 6)


def workload_matrix(rows):
    """สรุปภาระงานของทีมจาก DriverWorkload ทุกคน (ไม่แตะ DB)

    - workload = hours + upcoming_hours; เรียงน้อยไปมาก ค่าเท่ากันคงลำดับเดิมของ rows (sort เสถียร)
    - rank = ลำดับ 1..n ตามการเรียงนี้
    - recommended = rank 1 เฉพาะเมื่อ workload ไม่เท่ากันทุกคน (ไม่งั้นไม่แนะนำใคร)
    - แท่ง: สเกลด้วย workload สูงสุด (= 100% ของราง) ทุกคนเป็น 0 -> ทุกแท่งยาว 0
    - marker_pct = workload เฉลี่ยทีม / สูงสุด * 100 (0..100); vs_average เทียบกับค่าเฉลี่ยเดียวกันนี้
    - ตัวเลขรวมทั้งทีม: trips, hours (ทำแล้ว), km, ot_hours, booked_hours (ชั่วโมงจองล่วงหน้า),
      avg_done_hours (ชั่วโมงทำแล้วเฉลี่ยต่อคน), drivers_with_upcoming (จำนวน พขร. ที่มีงานจองล่วงหน้า)
    """
    count = len(rows)
    workloads = [row.hours + row.upcoming_hours for row in rows]
    average = sum(workloads) / count if count else 0.0
    widest = max(workloads, default=0.0)
    order = sorted(range(count), key=lambda index: _level(workloads[index]))
    has_gap = bool(workloads) and _level(min(workloads)) < _level(widest)

    def percent(value):
        return min(100.0, 100 * value / widest) if widest > 0 else 0.0

    def versus(value):
        if _level(value) > _level(average):
            return "above"
        return "below" if _level(value) < _level(average) else "equal"

    matrix_rows = [
        MatrixRow(
            row=rows[index],
            rank=rank,
            workload=workloads[index],
            done_pct=percent(rows[index].hours),
            booked_pct=percent(rows[index].upcoming_hours),
            vs_average=versus(workloads[index]),
            recommended=has_gap and rank == 1,
        )
        for rank, index in enumerate(order, start=1)
    ]
    return Matrix(
        rows=matrix_rows,
        trips=sum(row.trips for row in rows),
        hours=sum(row.hours for row in rows),
        km=sum(row.km for row in rows),
        ot_hours=sum(row.ot_hours for row in rows),
        booked_hours=sum(row.upcoming_hours for row in rows),
        avg_done_hours=sum(row.hours for row in rows) / count if count else 0.0,
        drivers_with_upcoming=sum(1 for row in rows if row.upcoming > 0),
        average_workload=average,
        marker_pct=percent(average),
        recommended=matrix_rows[0] if has_gap else None,
    )


def chosen_option(value, choices):
    """ค่าที่ส่งมาทาง query ถ้าอยู่ใน choices (ไม่นับตัวเลือก "ทั้งหมด" ที่ key ว่าง) ไม่ใช่ = "" (ทั้งหมด)"""
    return value if value and value in {key for key, _ in choices if key} else ""


def availability_filter(rows, availability):
    """กรองเพื่อแสดงผลเท่านั้น: free = ไม่ติดงาน, busy = ติดงานอยู่ตอนนี้ (DriverWorkload.busy); "" = ทั้งหมด"""
    if availability == "free":
        return [row for row in rows if not row.busy]
    if availability == "busy":
        return [row for row in rows if row.busy]
    return list(rows)


def month_range(today, offset=0):
    """(วันที่ 1, วันสุดท้าย) ของเดือนที่ห่างจากเดือนของ `today` ไป `offset` เดือน (0 = เดือนนี้, -1 = เดือนที่แล้ว)"""
    year, month = divmod(today.year * 12 + today.month - 1 + offset, 12)
    month += 1
    return (
        datetime.date(year, month, 1),
        datetime.date(year, month, calendar.monthrange(year, month)[1]),
    )


def _as_date(value):
    """date จาก date หรือข้อความ YYYY-MM-DD; ไม่ถูกต้อง/ว่าง = None"""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.datetime.strptime((value or "").strip(), "%Y-%m-%d").date()
    except (AttributeError, ValueError):
        return None


def chosen_range(today, start=None, end=None):
    """(วันแรก, วันสุดท้าย) ของช่วงที่เลือก; ขาด/ไม่ถูกต้อง/สิ้นสุดก่อนเริ่ม/ยาวเกิน MAX_RANGE_DAYS วัน = เดือนนี้

    start / end เป็น date หรือข้อความ YYYY-MM-DD (จาก query) ไม่เรียก date.today() เอง
    """
    first, last = _as_date(start), _as_date(end)
    if first is None or last is None or last < first or (last - first).days + 1 > MAX_RANGE_DAYS:
        return month_range(today)
    return first, last


def range_bounds(start, end):
    """(datetime ต้นวันแรก 00:00:00, datetime ท้ายวันสุดท้าย 23:59:59.999999) สำหรับ driver_workload / driver_jobs"""
    return (
        datetime.datetime.combine(start, datetime.time.min),
        datetime.datetime.combine(end, datetime.time.max),
    )


@dataclasses.dataclass
class MonthStep:
    """ปุ่มก้าวไปเดือนอื่น: ทั้งเดือน start..end (ไม่มีสถานะ active เพราะเป็นปุ่มนำทาง)"""

    label: str
    start: datetime.date
    end: datetime.date


def month_steps(start):
    """ปุ่ม "เดือนที่แล้ว" / "เดือนหน้า" เทียบกับเดือนของวันเริ่มของช่วงที่เลือก (start จาก chosen_range)

    ช่วงที่ไม่ใช่ทั้งเดือนก็ก้าวจากเดือนของ start; ไม่ขึ้นกับวันนี้ จึงกดย้อน/เดินหน้าได้ต่อเนื่อง
    """
    return [
        MonthStep(label, first, last)
        for label, offset in (("เดือนที่แล้ว", -1), ("เดือนหน้า", 1))
        for first, last in [month_range(start, offset)]
    ]


def _now():
    return datetime.datetime.now()


def range_context(today, args):
    """ค่าที่ทั้งสองหน้าใช้ร่วมกัน: ช่วงที่เลือกจาก query, ขอบเวลา, และปุ่มก้าวเดือน"""
    start, end = chosen_range(today, args.get("start_date"), args.get("end_date"))
    since, until = range_bounds(start, end)
    return {
        "start": start,
        "end": end,
        "since": since,
        "until": until,
        "steps": month_steps(start),
    }


def feedback_by_job(organization, jobs):
    """{(id คำขอ, id รถ): {"count", "average", "template_ids"}} และคะแนนเฉลี่ยรวม จากแบบประเมินของงานเหล่านี้

    แบบประเมินผูกกับคู่ (คำขอ, รถ) คำขอที่จัดรถหลายคันจึงมีผลแยกต่อชุด และงานของ พขร. แต่ละคน
    (job.feedback_key) ได้เฉพาะผลของรถคันของตัวเอง
    average = ค่าเฉลี่ยคำตอบแบบคะแนน (1-5) ทุกข้อ งานที่ไม่มีคำตอบแบบคะแนนได้ None
    """
    per_job = {}
    all_scores = []
    wanted = {job.feedback_key for job in jobs}
    responses = models.CarFeedbackResponse.objects(
        organization=organization, car_reservation__in=[job.id for job in jobs]
    ).only("car_reservation", "car", "feedback_template", "answers").no_dereference()
    for response in responses:
        key = (response.car_reservation.id, getattr(response.car, "id", response.car))
        if key not in wanted:
            continue
        entry = per_job.setdefault(key, {"count": 0, "scores": [], "template_ids": []})
        entry["count"] += 1
        template_id = response.feedback_template.id
        if template_id not in entry["template_ids"]:
            entry["template_ids"].append(template_id)
        scores = [a.answer_score for a in response.answers if a.answer_score is not None]
        entry["scores"] += scores
        all_scores += scores
    for entry in per_job.values():
        scores = entry.pop("scores")
        entry["average"] = sum(scores) / len(scores) if scores else None
    overall = sum(all_scores) / len(all_scores) if all_scores else None
    return per_job, overall


@module.route("/drivers/<driver_id>")
@acl.organization_roles_required(*flow.STATS_ROLES)
def driver(driver_id):
    driver = next(
        (d for d in flow.assignable_drivers(g.organization) if str(d.id) == driver_id),
        None,
    )
    if driver is None:
        abort(404)
    now = _now()
    selected = range_context(now.date(), request.args)
    row = next(
        r
        for r in flow.driver_workload(
            g.organization,
            now=now,
            window_start=now,
            window_end=now,
            since=selected["since"],
            until=selected["until"],
        )
        if r.driver.id == driver.id
    )
    done, upcoming = flow.driver_jobs(
        g.organization, driver, now=now, since=selected["since"], until=selected["until"]
    )
    form = forms.car_reservation.DriverStatsFilterForm()
    form.organization_id.data = str(g.organization.id)
    form.start_date.data = selected["start"]
    form.end_date.data = selected["end"]
    feedback, average_score = feedback_by_job(g.organization, done)
    return render_template(
        "/car_reservation/stats/driver.html",
        organization=g.organization,
        driver=driver,
        form=form,
        start=selected["start"],
        end=selected["end"],
        steps=selected["steps"],
        row=row,
        done=done,
        upcoming=upcoming,
        feedback=feedback,
        average_score=average_score,
        feedback_count=sum(entry["count"] for entry in feedback.values()),
        # หน้าผลแบบประเมินเปิดได้เฉพาะ admin ขององค์กร
        can_open_feedback=current_user.has_organization_roles("admin", organization=g.organization),
        worked_hours=flow.worked_hours,
        booked_hours=flow.booked_hours,
    )


@module.route("/drivers")
@acl.organization_roles_required(*flow.STATS_ROLES)
def drivers():
    form = forms.car_reservation.DriverStatsFilterForm(formdata=request.args)
    now = _now()
    selected = range_context(now.date(), request.args)
    vehicle_type = chosen_option(request.args.get("vehicle_type"), VEHICLE_TYPE_CHOICES)
    request_type = chosen_option(request.args.get("request_type"), JOB_TYPE_CHOICES)
    availability = chosen_option(request.args.get("availability"), AVAILABILITY_CHOICES)
    rows = flow.driver_workload(
        g.organization,
        now=now,
        window_start=now,
        window_end=now,
        since=selected["since"],
        until=selected["until"],
        vehicle_type=vehicle_type or None,
        request_type=request_type or None,
    )
    driver_id = form.driver.data or ""
    # ตัวกรอง พขร. และสถานะตอนนี้เป็นตัวกรองการแสดงผล: การ์ดสรุป/ลำดับ/คำแนะนำยังคำนวณจาก rows ทั้งหมดของทีม
    shown = [
        row
        for row in availability_filter(rows, availability)
        if not driver_id or str(row.driver.id) == driver_id
    ]
    shown_ids = {row.driver.id for row in shown}
    form.driver.choices = [("", "พนักงานขับรถทุกคน")] + [
        (str(row.driver.id), row.driver.get_name()) for row in rows
    ]
    form.organization_id.data = str(g.organization.id)
    form.start_date.data = selected["start"]
    form.end_date.data = selected["end"]
    for field, choices, value in (
        (form.vehicle_type, VEHICLE_TYPE_CHOICES, vehicle_type),
        (form.request_type, JOB_TYPE_CHOICES, request_type),
        (form.availability, AVAILABILITY_CHOICES, availability),
    ):
        field.choices = choices
        field.data = value
    matrix = workload_matrix(rows)
    shown_rows = [item for item in matrix.rows if item.row.driver.id in shown_ids]
    return render_template(
        "/car_reservation/stats/drivers.html",
        organization=g.organization,
        start=selected["start"],
        end=selected["end"],
        steps=selected["steps"],
        driver_id=driver_id,
        vehicle_type=vehicle_type,
        request_type=request_type,
        availability=availability,
        form=form,
        matrix=matrix,
        shown_rows=shown_rows,
        # ปุ่ม "จ่ายงาน" ไปหน้ารายการรออนุมัติ: เฉพาะผู้จัดรถ เพราะขั้นเลือกคนขับเป็นของ dispatcher เท่านั้น
        can_dispatch=flow.has_role(g.organization, current_user, "dispatcher"),
    )
