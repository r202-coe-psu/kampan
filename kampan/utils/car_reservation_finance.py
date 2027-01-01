"""เอกสารเบิกค่าใช้จ่ายของพนักงานขับรถ (ระบบจองรถ): จำนวนเงินตัวอักษรไทย ข้อมูลที่บันทึก และ PDF

แบบฟอร์มเปล่าวาดโดย car_reservation_finance_forms แล้ว render พิมพ์ข้อมูลลงบนเส้นประ/ช่องตารางในหน้าเดียวกัน
"""

import dataclasses
import datetime
import io
import re
from decimal import ROUND_HALF_EVEN, Decimal

from reportlab.pdfbase import pdfmetrics
from reportlab.pdfgen import canvas

from kampan import models
from kampan.utils import template_filters
from kampan.utils.car_reservation_finance_forms import (
    BOX_OFFICE_X,
    BOX_SELF_X,
    FONT_NAME,
    LINE_STEP,
    PAGE_HEIGHT,
    PAGE_WIDTH,
    PAGES,
    draw_page,
    register_fonts,
)
from kampan.utils.car_reservation_paper_layouts import CHAR_EM
from kampan.utils.thai_pdf import draw_text

DIGITS = ["ศูนย์", "หนึ่ง", "สอง", "สาม", "สี่", "ห้า", "หก", "เจ็ด", "แปด", "เก้า"]
PLACES = ["", "สิบ", "ร้อย", "พัน", "หมื่น", "แสน"]
MILLION = 1_000_000


def _words_below_million(number):
    words = []
    digits = str(number)
    for index, char in enumerate(digits):
        digit = int(char)
        place = len(digits) - index - 1
        if digit == 0:
            continue
        if place == 1 and digit == 1:
            words.append("สิบ")
        elif place == 1 and digit == 2:
            words.append("ยี่สิบ")
        elif place == 0 and digit == 1 and len(digits) > 1:
            words.append("เอ็ด")
        else:
            words.append(DIGITS[digit] + PLACES[place])
    return "".join(words)


def _integer_words(number):
    if number == 0:
        return DIGITS[0]
    groups = []
    while number > 0:
        groups.append(number % MILLION)
        number //= MILLION
    words = ""
    for index, group in enumerate(reversed(groups)):
        if group:
            words += _words_below_million(group)
        if index < len(groups) - 1:
            words += "ล้าน"
    return words


def thai_baht_text(amount):
    """จำนวนเงินเป็นตัวอักษรไทย เช่น 21.50 -> ยี่สิบเอ็ดบาทห้าสิบสตางค์ (ไม่มีสตางค์ลงท้าย บาทถ้วน)"""
    amount = cents(amount)
    baht = int(amount)
    satang = int((amount - baht) * 100)
    text = _integer_words(baht) + "บาท"
    if satang == 0:
        return text + "ถ้วน"
    return text + _words_below_million(satang) + "สตางค์"


# ---------------------------------------------------------------------------
# ข้อมูลและกติกาของเอกสาร
# ---------------------------------------------------------------------------

# ผู้ออกเอกสารเบิก: การเงินและ admin ของ org (admin ของระบบผ่านอยู่แล้ว)
FINANCE_ROLES = ("admin", "finance")

# ทุกประเภทใบขอออกเอกสารชุดเดียวกัน และพิมพ์ยอดเดียวกันจากใบเบิกใบเดียว
DOCUMENT_LABELS = dict(models.car_reservation_finance.FINANCE_DOCUMENT_TYPES)
# เคยแยกเบี้ยเลี้ยงเป็นอีกใบ: ลิงก์และประวัติการออกเอกสารเดิมยังอ้างถึง
RETIRED_DOCUMENTS = {"allowance": "ใบเบิกค่าเบี้ยเลี้ยงเดินทาง"}

THAI_MONTHS = [
    "มกราคม",
    "กุมภาพันธ์",
    "มีนาคม",
    "เมษายน",
    "พฤษภาคม",
    "มิถุนายน",
    "กรกฎาคม",
    "สิงหาคม",
    "กันยายน",
    "ตุลาคม",
    "พฤศจิกายน",
    "ธันวาคม",
]


def can_issue(organization, user):
    """user ออกเอกสารเบิกได้ใน org นี้: admin ระบบ หรือถือ role ใน FINANCE_ROLES ที่ active"""
    if user is None:
        return False
    if "admin" in user.roles:
        return True
    return (
        models.OrganizationUserRole.objects(
            organization=organization,
            user=user,
            status="active",
            roles__in=FINANCE_ROLES,
        ).first()
        is not None
    )


def is_open(reservation):
    """เอกสารการเงินของใบขอนี้เปิดได้แล้ว: เสร็จสิ้นและผู้จัดรถส่งเบิกแล้ว (รอเบิกหรือเบิกแล้ว)"""
    return reservation.status == "completed" and reservation.reimbursement_sent_at is not None


def documents_for_reservation(reservation):
    """เอกสารที่ออกได้ของใบขอนี้: เฉพาะที่ส่งเบิกแล้ว (is_open) คืน [(key, ชื่อเอกสาร)]"""
    if not is_open(reservation):
        return []
    return list(DOCUMENT_LABELS.items())


# ช่องของฟอร์มที่บันทึกลง CarReservationFinanceDocument (ชื่อเดียวกันทั้งสองฝั่ง)
SAVED_FIELDS = (
    "memo_number",
    "memo_date",
    "allowance_type",
    "allowance_days",
    "allowance_amount",
    "lodging_type",
    "lodging_days",
    "lodging_amount",
    "vehicle_cost",
    "evidence_count",
)


def saved_claim(reservation):
    """ใบเบิกที่บันทึกไว้ของคำขอ ไม่เคยบันทึกคืน None"""
    return models.CarReservationFinanceDocument.objects(
        organization=reservation.organization, reservation=reservation
    ).first()


def ids_with_saved_document(organization, reservations):
    """id ของคำขอใน reservations ที่บันทึกใบเบิกไว้แล้ว (query เดียวสำหรับหน้ารายการ)"""
    records = (
        models.CarReservationFinanceDocument.objects(
            organization=organization, reservation__in=list(reservations)
        )
        .only("reservation")
        .no_dereference()
    )
    return {record.reservation.id for record in records}


def version_of(record):
    """รุ่นของใบเบิกที่หน้าเบิกแสดงอยู่ ส่งกลับมาตอนบันทึกหรือกดเบิกแล้ว ("" = ยังไม่มีใบเบิก)"""
    return record.updated_date.isoformat() if record else ""


def stored_now():
    """เวลาปัจจุบันตามความละเอียดที่ MongoDB เก็บ (มิลลิวินาที) เทียบกับค่าที่อ่านกลับมาได้ตรง"""
    now = datetime.datetime.now()
    return now.replace(microsecond=now.microsecond // 1000 * 1000)


def save_document(reservation, form, user, record):
    """เขียนฟอร์มลงใบเบิก record ที่อ่านมา (None = สร้างใหม่)

    มีคนอื่นเขียนหลังจากที่อ่าน record: ไม่เขียนทับ แต่ raise SaveConditionError หรือ NotUniqueError
    """
    now = stored_now()
    if record is not None:
        unchanged = {"updated_date": record.updated_date}
        return _fill(record, form, user, now).save(save_condition=unchanged)
    record = models.CarReservationFinanceDocument(
        organization=reservation.organization,
        reservation=reservation,
        created_by=user,
        created_date=now,
    )
    return _fill(record, form, user, now).save()


def has_same_values(record, form):
    """ฟอร์มมีค่าตรงกับใบเบิกที่บันทึกไว้แล้ว (เช่น กดบันทึกซ้ำสองครั้ง)"""
    if record is None:
        return False
    posted = _fill(models.CarReservationFinanceDocument(), form, None, record.updated_date)
    return history_snapshot(posted) == history_snapshot(record)


def _fill(record, form, user, now):
    for name in SAVED_FIELDS:
        value = form[name].data
        setattr(record, name, "" if value is None and name in ("memo_number", "allowance_type", "lodging_type") else value)
    finance_models = models.car_reservation_finance
    record.other_expenses = (
        finance_models.OtherExpenses(
            heading=form.other_heading.data,
            items=[
                finance_models.ClaimItem(name=item["name"], rate=item["rate"], days=item["days"])
                for item in form.other_items.data
            ],
        )
        if form.has_other.data
        else None
    )
    record.updated_by = user
    record.updated_date = now
    return record


DEFAULT_LODGING_TYPE = "ค่าที่พัก"

HISTORY_LABELS = {
    "memo_number": "ตามบันทึก ที่",
    "memo_date": "ลงวันที่",
    "allowance_type": "ประเภทค่าเบี้ยเลี้ยง",
    "allowance_days": "ค่าเบี้ยเลี้ยง จำนวน (วัน)",
    "allowance_amount": "ค่าเบี้ยเลี้ยง รวม (บาท)",
    "lodging_type": "ประเภทค่าเช่าที่พัก",
    "lodging_days": "ค่าเช่าที่พัก จำนวน (วัน)",
    "lodging_amount": "ค่าเช่าที่พัก รวม (บาท)",
    "vehicle_cost": "ค่าพาหนะ (บาท)",
    "other_heading": "หัวข้อค่าใช้จ่ายอื่นๆ",
    "other_items": "รายการค่าใช้จ่ายอื่นๆ",
    "evidence_count": "จำนวนเอกสารหลักฐาน (ฉบับ)",
    "total": "ยอดรวม (บาท)",
}


def history_snapshot(record):
    """ค่าของใบเบิกเป็นข้อความตาม HISTORY_LABELS ไว้เทียบก่อนและหลังบันทึก (None = ยังไม่มีใบเบิก ทุกช่องเป็น "-")"""
    if record is None:
        return dict.fromkeys(HISTORY_LABELS, "-")
    data = FinanceData.from_record(record)
    texts = {
        "memo_number": data.memo_number,
        "memo_date": data.memo_date.strftime("%d/%m/%Y") if data.memo_date else "",
        "allowance_type": data.allowance_type,
        "allowance_days": _count(data.allowance_days),
        "allowance_amount": money(data.allowance_amount) if data.allowance_amount else "",
        "lodging_type": data.lodging_type,
        "lodging_days": _count(data.lodging_days),
        "lodging_amount": money(data.lodging_amount) if data.lodging_amount else "",
        "vehicle_cost": money(data.vehicle_cost) if data.vehicle_cost else "",
        "other_heading": data.other_heading,
        "other_items": ", ".join(
            f"{name} ({money(rate)} บาท x {_count(days) or 0} วัน)" for name, rate, days in data.other_items
        ),
        "evidence_count": str(data.evidence_count or ""),
        "total": money(data.total),
    }
    return {name: text or "-" for name, text in texts.items()}


def thai_date(date):
    """20 พฤศจิกายน 2569"""
    return f"{date.day} {THAI_MONTHS[date.month - 1]} {date.year + 543}"


def thai_time(moment):
    return f"{moment.hour:02d}.{moment.minute:02d}"


def _decimal(value):
    return Decimal(value) if value is not None else Decimal(0)


CENT = Decimal("0.01")


def cents(value):
    """ปัดเงินเป็นสตางค์แบบ half-even เหมือน DecimalField ทั้งแอป ตัวเลข ตัวอักษร และช่องสตางค์ใช้ค่าเดียวกันนี้"""
    return _decimal(value).quantize(CENT, rounding=ROUND_HALF_EVEN)


@dataclasses.dataclass
class FinanceData:
    """ตัวเลขที่การเงินกรอก (ช่องว่าง = 0)"""

    memo_number: str = ""
    memo_date: datetime.date = None
    allowance_type: str = ""
    allowance_days: Decimal = Decimal(0)
    allowance_amount: Decimal = Decimal(0)
    lodging_type: str = ""
    lodging_days: Decimal = Decimal(0)
    lodging_amount: Decimal = Decimal(0)
    vehicle_cost: Decimal = Decimal(0)
    other_heading: str = ""
    other_items: tuple = ()  # (ชื่อรายการ, อัตราต่อวัน, จำนวนวัน)
    evidence_count: int = 0

    @classmethod
    def from_record(cls, record):
        """จากค่าที่บันทึกไว้ (CarReservationFinanceDocument) ไม่ใช่จากฟอร์ม: ดาวน์โหลดซ้ำจึงได้ยอดเดิมเสมอ"""
        other = record.other_expenses
        return cls(
            memo_number=record.memo_number or "",
            memo_date=record.memo_date,
            allowance_type=record.allowance_type or "",
            allowance_days=_decimal(record.allowance_days),
            allowance_amount=cents(record.allowance_amount),
            lodging_type=record.lodging_type or "",
            lodging_days=_decimal(record.lodging_days),
            lodging_amount=cents(record.lodging_amount),
            vehicle_cost=cents(record.vehicle_cost),
            other_heading=other.heading if other else "",
            other_items=tuple(
                (item.name, cents(item.rate), _decimal(item.days)) for item in (other.items if other else ())
            ),
            evidence_count=record.evidence_count or 0,
        )

    @property
    def other_amounts(self):
        """จำนวนเงินของแต่ละรายการ ปัดเป็นสตางค์แล้ว ผลรวมจึงเท่ายอดรวมที่พิมพ์"""
        return tuple(cents(rate * days) for _, rate, days in self.other_items)

    @property
    def other_total(self):
        return sum(self.other_amounts, Decimal(0))

    @property
    def total(self):
        return (
            self.allowance_amount
            + self.lodging_amount
            + self.vehicle_cost
            + self.other_total
        )

    @property
    def printed_lodging_type(self):
        """ช่องประเภทที่พักในใบเบิก: ไม่กรอก (หรือไม่มียอด) พิมพ์คำเดิมของแบบฟอร์ม"""
        return (self.lodging_amount and self.lodging_type) or DEFAULT_LODGING_TYPE

    @property
    def receipt_items(self):
        """(รายการ, จำนวนเงิน) ที่พิมพ์ในใบสำคัญรับเงิน: ครบทุกยอดที่เบิก ผลรวมจึงเท่า total เสมอ"""

        def with_days(label, days):
            return f"{label} ({_count(days)} วัน)" if days else label

        items = (
            (with_days(f"ค่าเบี้ยเลี้ยงเดินทาง {self.allowance_type}".strip(), self.allowance_days), self.allowance_amount),
            (with_days(f"ค่าเช่าที่พัก {self.lodging_type}".strip(), self.lodging_days), self.lodging_amount),
            ("ค่าพาหนะ", self.vehicle_cost),
            *(
                (f"{name} ({money(rate)} บาท x {_count(days)} วัน)", amount)
                for (name, rate, days), amount in zip(self.other_items, self.other_amounts)
            ),
        )
        return tuple((label, amount) for label, amount in items if amount)

    @property
    def receipt_lines(self):
        """บรรทัดในตารางของใบสำคัญรับเงิน: receipt_items ที่มีหัวข้อค่าใช้จ่ายอื่นๆ (ไม่มียอด = None) คั่นก่อนรายการของมัน

        ทุกรายการชื่อเดียวกับหัวข้ออยู่แล้วไม่ต้องพิมพ์หัวข้อซ้ำ
        """
        count = sum(1 for amount in self.other_amounts if amount)
        if not count or all(name == self.other_heading for name, _, _ in self.other_items):
            return self.receipt_items
        before, others = self.receipt_items[:-count], self.receipt_items[-count:]
        return (*before, (self.other_heading, None), *((f"- {label}", amount) for label, amount in others))


def payee_assignment(reservation):
    """ชุด (รถ + พขร.) ที่ใบเบิกใช้อ้างอิง: ชุดแรกเสมอ

    ใบเบิกยังเป็นใบเดียวต่อคำขอ ชื่อผู้เบิกและเวลาทริปจึงใช้ พขร. ของชุดแรกไปก่อน
    การออกใบเบิกแยกตาม พขร. หลายคนอยู่ใน issue #80 (นอกขอบเขต #73)
    """
    return reservation.first_assignment


def payee_name(reservation):
    assignment = payee_assignment(reservation)
    return assignment.driver.get_name() if assignment and assignment.driver else ""


def trip_period(reservation):
    """(ออก, กลับ) ของทริป: เวลาเริ่ม-ปิดงานจริงของชุดแรก ถ้าไม่มีใช้เวลาออก-กลับตามใบขอ"""
    assignment = payee_assignment(reservation)
    started = assignment.started_at if assignment else None
    completed = assignment.completed_at if assignment else None
    start = started or reservation.departure_datetime
    end = completed or reservation.return_datetime or start
    return start, end


def has_actual_times(reservation):
    """trip_period เป็นเวลาที่ พขร. บันทึกจริงทั้งสองค่า ไม่ใช่เวลาตามใบขอ"""
    assignment = payee_assignment(reservation)
    return bool(assignment and assignment.started_at and assignment.completed_at)


def trip_duration(reservation):
    """(วัน, ชั่วโมง) ของทริป นับจาก trip_period"""
    start, end = trip_period(reservation)
    seconds = max(int((end - start).total_seconds()), 0)
    return seconds // 86400, seconds % 86400 // 3600


# ---------------------------------------------------------------------------
# พิมพ์ข้อมูลลงแบบฟอร์ม
#
# พิกัดเป็น pt: x จากซ้าย, y จากบนของเส้นประ/เส้นกรอบของบรรทัดใน car_reservation_finance_forms
# ---------------------------------------------------------------------------

FONT_SIZE = 16
MIN_FONT_SIZE = 11  # ช่องที่ฟอร์มจำกัดความยาวไว้ไม่เล็กกว่านี้
SMALLEST_FONT_SIZE = 8  # ข้อความจากใบขอ (ชื่อ ผู้ร่วมเดินทาง) ที่ไม่ได้จำกัดตามช่อง
BASELINE_RAISE = 4.5  # ตัวอักษรอยู่เหนือเส้นประเท่านี้

# ช่วงแนวนอน (x0, x1) ของช่องที่ซ้ำกันทั้งสองฟอร์ม
MEMO_NUMBER = (203, 380)
MEMO_DATE = (432, 551)
NAME = (160, 289)
WITH_CELL = (345, 551)
WITH_NEXT = (71, 551)
PURPOSE_FIRST = (190, 551)
PURPOSE_NEXT = (76, 551)
DATE_CELL = (471, 553)
TIME_CELL = (97, 138)
TRIP_DAYS = (281, 324)
TRIP_HOURS = (353, 402)
ALLOWANCE_TYPE = (167, 310)
LODGING_TYPE = (170.35, 310)
DAYS_CELL = (351, 387)
AMOUNT_CELL = (444, 521)
WORDS_CELL = (176, 378)
EVIDENCE_CELL = (111, 175)
SIGNER_CELL = (279, 434)
BOX_HALF = 6
BOX_RISE = 12.8

# y (จากบน) ของแต่ละบรรทัดหน้า 1
PAGE1_ROWS = {
    "memo": 252.1,
    "name": 273.9,
    "with": 295.7,
    "purpose": 339.3,
    "depart_date": 404.7,
    "depart_time": 426.5,
    "return_date": 426.5,
    "return_time": 448.3,
    "duration": 448.3,
    "subject": 476.1,
    "allowance": 497.4,
    "lodging": 519.2,
    "vehicle": 541.0,
    "other": 562.8,
    "total": 584.6,
    "evidence": 633.7,
    "signer": 707.3,
}

# หน้า 2 (ส่วนรับเงิน): y ของบรรทัด
PAGE2_ROWS = {"received": 342.9, "words": 364.7, "payee": 426.3}
PAGE2_RECEIVED_CELL = (437, 516)
PAGE2_WORDS_CELL = (74, 360)
PAGE2_PAYEE_CELL = (121, 267)

OTHER_HEADING = (142, 414)  # หน้า 1 ช่อง "ค่าใช้จ่ายอื่น"

# หน้า 3: ใบสำคัญรับเงิน
RECEIPT_NAME = (177, 334)
RECEIPT_NAME_LINE = 139.0  # บรรทัดจุดไข่ปลาที่เป็นตัวอักษร: ยกตัวหนังสือให้อยู่เหนือจุดเล็กน้อย
RECEIPT_ITEM = (95, 417)
# ตัวอักษรที่เหลือให้ชื่อรายการ เมื่อต่อท้ายด้วยอัตราและจำนวนวันที่ยาวที่สุดที่คาดไว้
RECEIPT_NAME_MAX = int((322 - 4) / (CHAR_EM * MIN_FONT_SIZE)) - len("- (99,999.99 บาท x 99.5 วัน)")
RECEIPT_FIRST_ROW = 285.0
RECEIPT_AMOUNT_RIGHT = 490
RECEIPT_SATANG_CENTER = 507.5
RECEIPT_TOTAL_LINE = 546.0
RECEIPT_WORDS = (149, 432)
RECEIPT_WORDS_LINE = 613.0


def printable(value):
    """ข้อความบรรทัดเดียวที่พิมพ์ลงเอกสารได้: อักขระควบคุม (เช่นที่ติดมาจากการวางข้อความ) เป็นช่องว่าง"""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff\ufffe\uffff]+", " ", str(value))


def fit(text, width):
    """(ข้อความ, ขนาดตัวอักษร) ที่พอดีความกว้าง ย่อจนเล็กสุดแล้วยังไม่พอ ตัดท้ายด้วย ..."""

    def too_wide(candidate):
        return pdfmetrics.stringWidth(candidate, FONT_NAME, size) > width

    size = FONT_SIZE
    while size > SMALLEST_FONT_SIZE and too_wide(text):
        size -= 0.5
    if too_wide(text):
        while text and too_wide(text + "..."):
            text = text[:-1]
        text = text.rstrip() + "..."
    return text, size


def traveler_lines(reservation, widths):
    """ผู้ร่วมเดินทางในช่อง "พร้อมด้วย" และเส้นประบรรทัดถัดไป ย่อตัวอักษรเท่าที่จำเป็นให้พอดีสองบรรทัด"""
    text = printable(reservation.extra_travelers or "").strip()
    size = FONT_SIZE
    while size > SMALLEST_FONT_SIZE and len(_wrap(text, widths, size)) > len(widths):
        size -= 0.5
    lines = _wrap(text, widths, size)
    last = len(widths) - 1
    return lines[:last] + ([" ".join(lines[last:])] if lines[last:] else [])


def max_chars(cell):
    """จำนวนอักขระมากสุดที่ put พิมพ์ลงช่อง cell ได้โดยไม่ล้นช่องที่ MIN_FONT_SIZE"""
    x0, x1 = cell
    # หัก 4pt เท่ากับที่ put เว้นขอบซ้าย-ขวาข้างละ 2pt (ใบขอใช้รถพิมพ์เต็มความกว้างช่อง จึงไม่หัก)
    return int((x1 - x0 - 4) / (CHAR_EM * MIN_FONT_SIZE))


def put(pdf, text, cell, line, align="center"):
    """พิมพ์ text ลงช่อง cell=(x0, x1) บนเส้น y=line (จากบน) ย่อขนาดตัวอักษรถ้าไม่พอดี"""
    text = printable(text)
    if not text:
        return
    x0, x1 = cell
    text, size = fit(text, x1 - x0 - 4)
    x = {"left": x0 + 2, "right": x1 - 2, "center": (x0 + x1) / 2}[align]
    draw_text(pdf, x, PAGE_HEIGHT - line + BASELINE_RAISE, text, FONT_NAME, size, align)


def check(pdf, center_x, row_line):
    """ติ๊กถูกในช่องสี่เหลี่ยมของบรรทัดที่เส้นประอยู่ y=row_line (กลางช่องอยู่เหนือเส้นประ BOX_RISE)"""
    center_y = PAGE_HEIGHT - row_line + BOX_RISE
    pdf.setLineWidth(1.4)
    pdf.line(
        center_x - BOX_HALF * 0.7,
        center_y,
        center_x - BOX_HALF * 0.2,
        center_y - BOX_HALF * 0.6,
    )
    pdf.line(
        center_x - BOX_HALF * 0.2,
        center_y - BOX_HALF * 0.6,
        center_x + BOX_HALF * 0.8,
        center_y + BOX_HALF * 0.8,
    )


def _wrap(text, widths, size=FONT_SIZE):
    """ตัดข้อความเป็นหลายบรรทัดตามความกว้างของแต่ละบรรทัด (ภาษาไทยไม่มีช่องว่างจึงตัดตามตัวอักษร)"""
    combining = set("ะัาิีึืุูเแโใไ็่้๊๋์ํ")  # ห้ามขึ้นบรรทัดใหม่ด้วยอักขระกลุ่มนี้ที่ต้องติดตัวก่อนหน้า
    lines, current = [], ""
    for char in text:
        candidate = current + char
        limit = widths[min(len(lines), len(widths) - 1)]
        too_wide = pdfmetrics.stringWidth(candidate, FONT_NAME, size) > limit
        if too_wide and current and char not in combining:
            space = current.rfind(" ")
            if space > len(current) // 2:  # ตัดที่ช่องว่างถ้าไม่ทำให้บรรทัดสั้นเกินไป
                lines.append(current[:space].strip())
                current = current[space + 1 :] + char
            else:
                lines.append(current.strip())
                current = char
        else:
            current = candidate
    if current.strip():
        lines.append(current.strip())
    return lines


def money(value):
    return template_filters.format_amount(value)


def _count(value):
    return f"{value.normalize():f}" if value else ""


def _reservation_page1(pdf, reservation, data):
    rows = PAGE1_ROWS
    put(pdf, data.memo_number, MEMO_NUMBER, rows["memo"], "left")
    if data.memo_date:
        put(pdf, thai_date(data.memo_date), MEMO_DATE, rows["memo"])
    put(pdf, payee_name(reservation), NAME, rows["name"])
    with_cells = (WITH_CELL, WITH_NEXT)
    travelers = traveler_lines(reservation, [x1 - x0 - 4 for x0, x1 in with_cells])
    for index, (cell, text) in enumerate(zip(with_cells, travelers)):
        put(pdf, text, cell, rows["with"] + LINE_STEP * index, "left")

    purpose = printable(f"{reservation.request_reason} ณ {reservation.location}").strip()
    first_width = PURPOSE_FIRST[1] - PURPOSE_FIRST[0] - 4
    next_width = PURPOSE_NEXT[1] - PURPOSE_NEXT[0] - 4
    lines = _wrap(purpose, [first_width, next_width])[:3]
    for index, text in enumerate(lines):
        cell = PURPOSE_FIRST if index == 0 else PURPOSE_NEXT
        put(pdf, text, cell, rows["purpose"] + LINE_STEP * index, "left")

    departure, arrival = trip_period(reservation)
    check(pdf, BOX_OFFICE_X, rows["depart_date"])  # เดินทางจาก: สำนักงาน
    check(pdf, BOX_OFFICE_X, rows["return_date"])  # กลับถึง: สำนักงาน
    put(pdf, thai_date(departure), DATE_CELL, rows["depart_date"])
    put(pdf, thai_time(departure), TIME_CELL, rows["depart_time"])
    put(pdf, thai_date(arrival), DATE_CELL, rows["return_date"])
    put(pdf, thai_time(arrival), TIME_CELL, rows["return_time"])
    days, hours = trip_duration(reservation)
    put(pdf, days, TRIP_DAYS, rows["duration"])
    put(pdf, hours, TRIP_HOURS, rows["duration"])
    check(pdf, BOX_SELF_X, rows["subject"])  # เบิกสำหรับ: ข้าพเจ้า

    if data.allowance_amount:
        put(pdf, data.allowance_type, ALLOWANCE_TYPE, rows["allowance"])
        put(pdf, _count(data.allowance_days), DAYS_CELL, rows["allowance"])
        put(pdf, money(data.allowance_amount), AMOUNT_CELL, rows["allowance"], "right")
    put(pdf, data.printed_lodging_type, LODGING_TYPE, rows["lodging"], "left")
    if data.lodging_amount:
        put(pdf, _count(data.lodging_days), DAYS_CELL, rows["lodging"])
        put(pdf, money(data.lodging_amount), AMOUNT_CELL, rows["lodging"], "right")
    if data.vehicle_cost:
        put(pdf, money(data.vehicle_cost), AMOUNT_CELL, rows["vehicle"], "right")
    if data.other_total:
        put(pdf, data.other_heading, OTHER_HEADING, rows["other"], "left")
        put(pdf, money(data.other_total), AMOUNT_CELL, rows["other"], "right")
    put(pdf, thai_baht_text(data.total), WORDS_CELL, rows["total"])
    put(pdf, money(data.total), AMOUNT_CELL, rows["total"], "right")
    if data.evidence_count:
        put(pdf, data.evidence_count, EVIDENCE_CELL, rows["evidence"])
    put(pdf, payee_name(reservation), SIGNER_CELL, rows["signer"])


def _reservation_page2(pdf, reservation, data):
    rows = PAGE2_ROWS
    put(pdf, money(data.total), PAGE2_RECEIVED_CELL, rows["received"], "right")
    put(pdf, f"({thai_baht_text(data.total)})", PAGE2_WORDS_CELL, rows["words"])
    put(pdf, payee_name(reservation), PAGE2_PAYEE_CELL, rows["payee"])


def _receipt_page(pdf, reservation, data):
    put(pdf, payee_name(reservation), RECEIPT_NAME, RECEIPT_NAME_LINE)
    for index, (description, amount) in enumerate(data.receipt_lines):
        line = RECEIPT_FIRST_ROW + LINE_STEP * index
        put(pdf, description, RECEIPT_ITEM, line, "left")
        if amount is not None:
            _amount_with_satang(pdf, amount, line)
    _amount_with_satang(pdf, data.total, RECEIPT_TOTAL_LINE)
    put(pdf, f"{thai_baht_text(data.total)}", RECEIPT_WORDS, RECEIPT_WORDS_LINE)


def _amount_with_satang(pdf, amount, line):
    """ช่องจำนวนเงินของใบสำคัญรับเงิน: บาทชิดขวา และช่องสตางค์ (ไม่มีสตางค์ใส่ -)"""
    amount = cents(amount)
    baht = int(amount)
    satang = int((amount - baht) * 100)
    y = PAGE_HEIGHT - line + BASELINE_RAISE
    pdf.setFont(FONT_NAME, FONT_SIZE)
    pdf.drawRightString(RECEIPT_AMOUNT_RIGHT, y, f"{baht:,}")
    pdf.drawCentredString(RECEIPT_SATANG_CENTER, y, f"{satang:02d}" if satang else "-")


FILL_PAGES = {"page1": _reservation_page1, "page2": _reservation_page2, "receipt": _receipt_page}


def render(doc, reservation, data):
    """PDF (bytes) ของเอกสาร doc (key ของ DOCUMENT_LABELS) ของใบขอที่เสร็จสิ้นแล้ว"""
    register_fonts()
    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=(PAGE_WIDTH, PAGE_HEIGHT))
    for page in PAGES[doc]:
        draw_page(pdf, page)
        FILL_PAGES[page](pdf, reservation, data)
        pdf.showPage()
    pdf.save()
    return buffer.getvalue()
