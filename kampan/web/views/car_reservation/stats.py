"""สถิติของระบบจองรถ: แดชบอร์ดพนักงานขับรถ (ตารางรวมและรายคน) สำหรับผู้จัดรถและผู้บริหาร"""

import calendar
import dataclasses
import datetime
import statistics

from flask import Blueprint, abort, g, render_template, request
from flask_login import current_user

from kampan import models, utils
from kampan.web import acl, forms

module = Blueprint("stats", __name__, url_prefix="/stats")

flow = utils.car_reservation_flow

# ช่วงวันที่ยาวสุดที่เลือกได้ (นับวันแรกและวันสุดท้ายรวมกัน) เกินนี้ใช้เดือนนี้แทน
MAX_RANGE_DAYS = 366


# ชุดข้อมูล (series) ของกราฟส่วนต่างจากค่าเฉลี่ยทีม แสดงพร้อมกันทั้งสี่ชุด: (key, ป้าย, หน่วย, ทศนิยม)
METRICS = [
    ("hours", "ชั่วโมงขับ", "ชม.", 1),
    ("ot_hours", "ชั่วโมง OT", "ชม.", 1),
    ("km", "ระยะทาง", "กม.", 0),
    ("trips", "จำนวนเที่ยว", "เที่ยว", 0),
]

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

# ดัชนีความสมดุล: (คะแนนขั้นต่ำ, ป้าย, สี badge ของ DaisyUI) เรียงจากดีไปแย่
BALANCE_BANDS = [
    (80, "สมดุลดี", "badge-success"),
    (60, "เริ่มเหลื่อม", "badge-warning"),
    (0, "เหลื่อมมาก", "badge-error"),
]


@dataclasses.dataclass
class SeriesPoint:
    """จุดของหนึ่งชุดข้อมูลของ พขร. หนึ่งคนในกราฟ: percent = ส่วนต่างจากค่าเฉลี่ยทีม (%, จำนวนเต็ม)
    width = ความยาวแท่ง 0-100 ของครึ่งราง (สเกลเดียวกันทั้งกราฟ)"""

    value: float
    percent: int
    width: float


@dataclasses.dataclass
class DriverBar:
    """แถวของกราฟ: series = {key ของ METRICS: SeriesPoint} ครบทั้งสี่ชุด; recommended = แถวที่แนะนำจ่ายงานคนถัดไป"""

    row: object
    series: dict
    recommended: bool = False

    @property
    def percent_sum(self):
        """ผลรวม percent ทั้งสี่ชุด ใช้จัดเรียง (เทียบผลรวมแทนค่าเฉลี่ย เพราะจำนวนชุดเท่ากันทุกแถว ไม่เกิดเศษทศนิยม)"""
        return sum(point.percent for point in self.series.values())


@dataclasses.dataclass
class Fairness:
    """ตัวเลขเทียบความเป็นธรรมของงานระหว่าง พขร. คำนวณจาก พขร. ทุกคนของ org"""

    averages: dict
    tops: dict
    bottoms: dict
    hours_gap: float
    bars: list
    team: list
    balance: int
    balance_label: str
    balance_badge: str


@dataclasses.dataclass
class Lowest:
    """พขร. ที่ค่าต่ำสุด; others = จำนวนคนอื่นที่ค่าเท่ากัน (เช่น หลายคนยังไม่มีงาน OT เลย)"""

    row: object
    others: int


def _top(rows, key):
    """แถวที่ค่า key สูงสุด (เท่ากันได้คนแรก) ทุกคนเป็น 0 = None (ไม่มีผู้ชนะ)"""
    best = max(rows, key=lambda row: getattr(row, key), default=None)
    return best if best is not None and getattr(best, key) > 0 else None


def _bottom(rows, key):
    """Lowest ของค่า key ต่ำสุด (เท่ากันได้คนแรก) ค่าเท่ากันทุกคน/มีไม่ถึงสองคน = None (ไม่มีคนน้อยสุดที่แตกต่าง)"""
    values = [getattr(row, key) for row in rows]
    if len(values) < 2 or min(values) == max(values):
        return None
    lowest = min(values)
    tied = [row for row in rows if getattr(row, key) == lowest]
    return Lowest(row=tied[0], others=len(tied) - 1)


def _percent(value, average):
    """ส่วนต่างจากค่าเฉลี่ย (%) ปัดเป็นจำนวนเต็ม; 0 เมื่อค่าเฉลี่ยเป็น 0"""
    return round(100 * (value - average) / average) if average else 0


def fairness(rows):
    """เทียบภาระงานของ พขร. กับค่าเฉลี่ยทีมทั้งสี่ตัวชี้วัดของ METRICS (ไม่แตะ DB รับ DriverWorkload ของทุกคน)

    - averages: ค่าเฉลี่ยทีมของทุกตัวชี้วัด
    - tops: พขร. ที่ขับมากสุด (hours) / OT มากสุด (ot_hours) / ระยะทางสูงสุด (km) ไม่มีผู้ชนะเป็น None
    - bottoms: ด้านตรงข้ามของ tops (Lowest: คนแรกที่ค่าต่ำสุด + จำนวนคนที่เท่ากัน) ทุกคนเท่ากันเป็น None
    - hours_gap: ชั่วโมงขับของคนมากสุด - คนน้อยสุด
    - bars: แถวละ พขร. หนึ่งคน แต่ละแถวมี series ครบทั้งสี่ชุด (value, percent, width)
      percent เทียบค่าเฉลี่ยทีม (0 เมื่อค่าเฉลี่ยเป็น 0); width สเกลเดียวทั้งกราฟด้วย |percent| สูงสุดของ
      ทุกคนทุกชุด จึงไม่เปลี่ยนเมื่อเปิด/ปิดชุดในหน้าเว็บ
    - ลำดับแถวและคำแนะนำ (กฎเดียวกับ JS ใน drivers.html ต้องแก้คู่กัน):
      S = ผลรวม percent ของชุดที่เปิดอยู่ (ตอนนี้ทั้งสี่ชุด; เทียบผลรวมได้เท่ากับเทียบค่าเฉลี่ย)
      เรียง S มากไปน้อย ค่าเท่ากันคงลำดับเดิมของ rows;
      recommended = แถวแรก (ตามลำดับเดิมของ rows) ที่ S ต่ำสุด เฉพาะเมื่อ S ไม่เท่ากันทุกแถว
    - team: [{"id", "percents": {key: percent}}] ของ พขร. ทุกคนตามลำดับเดิม ให้ JS คำนวณลำดับ/คำแนะนำใหม่
      จากทั้งทีมเสมอ แม้หน้าถูกกรองให้เห็นแถวเดียว
    - balance: 100 * (1 - stdev / mean) ของชั่วโมงขับ (stdev ประชากร) ไม่ต่ำกว่า 0;
      100 เมื่อค่าเฉลี่ยเป็น 0 หรือมี พขร. คนเดียว
    """
    keys = [key for key, *_ in METRICS]
    averages = {
        key: sum(getattr(row, key) for row in rows) / len(rows) if rows else 0.0
        for key in keys
    }
    percents = [
        {key: _percent(getattr(row, key), averages[key]) for key in keys} for row in rows
    ]
    widest = max((abs(p) for per_row in percents for p in per_row.values()), default=0)
    bars = [
        DriverBar(
            row=row,
            series={
                key: SeriesPoint(
                    value=getattr(row, key),
                    percent=per_row[key],
                    width=100 * abs(per_row[key]) / widest if widest else 0,
                )
                for key in keys
            },
        )
        for row, per_row in zip(rows, percents)
    ]
    sums = [bar.percent_sum for bar in bars]
    if sums and min(sums) < max(sums):
        next(bar for bar in bars if bar.percent_sum == min(sums)).recommended = True
    bars.sort(key=lambda bar: -bar.percent_sum)  # sort เสถียร: ค่าเท่ากันคงลำดับเดิม
    values = [row.hours for row in rows]
    average = averages["hours"]
    if average and len(values) > 1:
        balance = max(0, round(100 * (1 - statistics.pstdev(values) / average)))
    else:
        balance = 100
    label, badge = next((label, badge) for floor, label, badge in BALANCE_BANDS if balance >= floor)
    return Fairness(
        averages=averages,
        tops={
            "hours": _top(rows, "hours"),
            "ot_hours": _top(rows, "ot_hours"),
            "km": _top(rows, "km"),
        },
        bottoms={
            "hours": _bottom(rows, "hours"),
            "ot_hours": _bottom(rows, "ot_hours"),
            "km": _bottom(rows, "km"),
        },
        hours_gap=(max(row.hours for row in rows) - min(row.hours for row in rows)) if rows else 0.0,
        bars=bars,
        team=[
            {"id": str(row.driver.id), "percents": per_row}
            for row, per_row in zip(rows, percents)
        ],
        balance=balance,
        balance_label=label,
        balance_badge=badge,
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
    # ตัวกรอง พขร. และสถานะตอนนี้เป็นตัวกรองการแสดงผล: ตัวเลขทีม/เปอร์เซ็นต์/คำแนะนำยังคำนวณจาก rows ทั้งหมด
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
    # ตัวเลขเทียบทีมใช้ พขร. ทุกคน แม้กรองดูคนเดียว ค่าเฉลี่ย/สเกล/คำแนะนำจึงยังเป็นของทีม
    comparison = fairness(rows)
    comparison.bars = [
        bar for bar in comparison.bars if bar.row.driver.id in shown_ids
    ]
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
        rows=shown,
        metrics=METRICS,
        fairness=comparison,
    )
