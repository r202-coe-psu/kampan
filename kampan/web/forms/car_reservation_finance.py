from decimal import Decimal

from wtforms import fields, validators, widgets

from kampan.utils import car_reservation_finance as finance
from kampan.web.forms.thai_messages import ThaiFlaskForm, ThaiForm

# จำนวนรายการค่าใช้จ่ายอื่นๆ สูงสุด: มากกว่านี้ต้องดูว่าตารางในใบสำคัญรับเงินยังพอไหม
MAX_OTHER_ITEMS = 6
# เพดานของแต่ละช่อง: กันเลขที่พิมพ์เกินและเลขที่ใหญ่จนคำนวณหรือเก็บไม่ได้
MAX_MONEY = Decimal("9999999.99")
MAX_DAYS = 366
MAX_EVIDENCE = 9999
TOO_LONG = "ยาวเกินช่องในเอกสาร (ไม่เกิน %(max)d ตัวอักษร)"


def _strip(value):
    return value.strip() if value else value


class DaysField(fields.DecimalField):
    """จำนวนวัน: แสดง 2 หรือ 0.5 ไม่ใช่ 2.00 หรือ 0.50"""

    def _value(self):
        if self.raw_data or self.data is None:
            return super()._value()
        return f"{self.data.normalize():f}"


class VersionField(fields.HiddenField):
    """รุ่นของใบเบิกตอนเปิดหน้า กันเขียนทับการบันทึกของคนอื่น (ไม่ส่งมา = "" ไม่ใช่รุ่นล่าสุด)"""

    def process_formdata(self, valuelist):
        self.data = valuelist[0] if valuelist else ""


def more_than_zero(maximum):
    return validators.NumberRange(
        min=Decimal("0.01"), max=maximum, message=f"ต้องมากกว่า 0 และไม่เกิน {maximum:,}"
    )


class OtherItemForm(ThaiForm):
    """ค่าใช้จ่ายอื่นๆ หนึ่งรายการ"""

    name = fields.StringField(
        "รายการ",
        filters=[_strip],
        render_kw={"placeholder": "เช่น ค่าอาหารกลางวัน"},
        validators=[
            validators.DataRequired(),
            validators.Length(max=finance.RECEIPT_NAME_MAX, message=TOO_LONG),
        ],
    )
    rate = fields.DecimalField(
        "อัตรา (บาท/วัน)",
        places=2,
        validators=[validators.InputRequired(), more_than_zero(MAX_MONEY)],
        widget=widgets.NumberInput(step="0.01", min="0.01"),
    )
    days = DaysField(
        "จำนวน (วัน)",
        validators=[validators.InputRequired(), more_than_zero(MAX_DAYS)],
        widget=widgets.NumberInput(step="0.5", min="0.5"),
    )


def days_field(label):
    return DaysField(
        label,
        validators=[validators.Optional(), validators.NumberRange(min=0, max=MAX_DAYS)],
        widget=widgets.NumberInput(step="0.5", min=0),
    )


def money_field(label):
    return fields.DecimalField(
        label,
        places=2,
        validators=[validators.Optional(), validators.NumberRange(min=0, max=MAX_MONEY)],
        widget=widgets.NumberInput(step="0.01", min=0),
    )


class FinanceForm(ThaiFlaskForm):
    """การเงินกรอกตัวเลขของใบเบิกค่าใช้จ่ายของ พขร. (ช่องที่ไม่กรอกถือเป็น 0)"""

    version = VersionField()
    memo_number = fields.StringField(
        "ตามบันทึก ที่",
        render_kw={"placeholder": "เช่น มอ 123/2569"},
        validators=[
            validators.Optional(),
            validators.Length(
                max=finance.max_chars(finance.MEMO_NUMBER),
                message="ยาวเกินช่องในแบบฟอร์มใบเบิก (ไม่เกิน %(max)d ตัวอักษร)",
            ),
        ],
    )
    memo_date = fields.DateField("ลงวันที่", validators=[validators.Optional()])
    allowance_type = fields.StringField(
        "ประเภทค่าเบี้ยเลี้ยง",
        render_kw={"placeholder": "เช่น ประเภท ก"},
        validators=[validators.Optional(), validators.Length(max=32)],
    )
    allowance_days = days_field("ค่าเบี้ยเลี้ยง จำนวน (วัน)")
    allowance_amount = money_field("ค่าเบี้ยเลี้ยง รวม (บาท)")
    lodging_type = fields.StringField(
        "ประเภทค่าเช่าที่พัก",
        render_kw={"placeholder": "เช่น โรงแรม"},
        validators=[validators.Optional(), validators.Length(max=32)],
    )
    lodging_days = days_field("ค่าเช่าที่พัก จำนวน (วัน)")
    lodging_amount = money_field("ค่าเช่าที่พัก รวม (บาท)")
    vehicle_cost = money_field("ค่าพาหนะ (บาท)")
    has_other = fields.BooleanField("มีค่าใช้จ่ายอื่นๆ")
    other_heading = fields.StringField(
        "หัวข้อค่าใช้จ่ายอื่นๆ",
        filters=[_strip],
        render_kw={"placeholder": "เช่น เงินช่วยเหลือค่าอาหาร พขร."},
        validators=[
            validators.DataRequired(),
            validators.Length(max=finance.max_chars(finance.OTHER_HEADING), message=TOO_LONG),
        ],
    )
    other_items = fields.FieldList(
        fields.FormField(OtherItemForm), min_entries=1, max_entries=MAX_OTHER_ITEMS
    )
    evidence_count = fields.IntegerField(
        "จำนวนเอกสารหลักฐาน (ฉบับ)",
        validators=[validators.Optional(), validators.NumberRange(min=0, max=MAX_EVIDENCE)],
        widget=widgets.NumberInput(min=0),
    )

    @classmethod
    def for_claim(cls, claim):
        """ฟอร์มที่เติมค่าจากใบเบิกที่บันทึกไว้ (None = ฟอร์มเปล่า)"""
        other = claim.other_expenses if claim else None
        return cls(
            obj=claim,
            version=finance.version_of(claim),
            has_other=other is not None,
            other_heading=other.heading if other else None,
            other_items=other.items if other else (),
        )

    def validate(self, extra_validators=None):
        if self.has_other.data:
            return super().validate(extra_validators)
        # ไม่ได้ติ๊ก: ไม่สนใจค่าในส่วนนั้นแม้ถูกส่งมา
        other = {name: self._fields.pop(name) for name in ("other_heading", "other_items")}
        try:
            return super().validate(extra_validators)
        finally:
            self._fields.update(other)

    @property
    def blank_item(self):
        """รายการเปล่าให้หน้าเว็บทำซ้ำตอนกดเพิ่ม (สคริปต์แทน __index__ ด้วยเลขลำดับ)"""
        return OtherItemForm(prefix="other_items-__index__-")
