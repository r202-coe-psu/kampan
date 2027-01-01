import datetime
import decimal

import mongoengine as me

FINANCE_DOCUMENT_TYPES = [
    ("travel", "ใบเบิกค่าใช้จ่ายในการเดินทาง"),
    ("receipt", "ใบสำคัญรับเงิน"),
]


def money():
    return me.DecimalField(min_value=0, precision=2, rounding=decimal.ROUND_HALF_EVEN)


class ClaimItem(me.EmbeddedDocument):
    """ค่าใช้จ่ายหนึ่งรายการ เช่น ค่าอาหารเย็น 450 บาท x 1 วัน"""

    name = me.StringField(required=True, max_length=128)
    rate = money()
    days = money()


class OtherExpenses(me.EmbeddedDocument):
    """ค่าใช้จ่ายอื่นๆ ภายใต้หัวข้อเดียว จำนวนรายการสูงสุดกำหนดที่ฟอร์ม"""

    heading = me.StringField(required=True, max_length=128)
    items = me.EmbeddedDocumentListField(ClaimItem)


class CarReservationFinanceDocument(me.Document):
    """ใบเบิกของ พขร. หนึ่งใบต่อคำขอ: ตัวเลขที่การเงินกรอกครั้งเดียวแล้วออกได้ทุกเอกสารใน FINANCE_DOCUMENT_TYPES

    เก็บไว้ให้เปิดแก้และดาวน์โหลดซ้ำได้ (ไฟล์สร้างใหม่จากค่าเหล่านี้ทุกครั้ง ไม่ได้เก็บไฟล์)
    ใบที่บันทึกก่อนรวมเป็นใบเดียวย้ายด้วย scripts/migrate_car_finance_claims.py
    """

    meta = {
        "collection": "car_reservation_finance_documents",
        "indexes": [
            {"fields": ["reservation"], "unique": True},
            ("organization", "-updated_date"),
        ],
    }

    organization = me.ReferenceField("Organization", dbref=True, required=True)
    reservation = me.ReferenceField("CarReservation", dbref=True, required=True)

    memo_number = me.StringField(default="", max_length=64)
    memo_date = me.DateField()
    allowance_type = me.StringField(default="", max_length=32)
    allowance_days = money()
    allowance_amount = money()
    lodging_type = me.StringField(default="", max_length=32)
    lodging_days = money()
    lodging_amount = money()
    vehicle_cost = money()
    other_expenses = me.EmbeddedDocumentField(OtherExpenses)  # ไม่มี = None
    evidence_count = me.IntField(min_value=0)

    created_by = me.ReferenceField("User", dbref=True)
    updated_by = me.ReferenceField("User", dbref=True)
    created_date = me.DateTimeField(required=True, default=datetime.datetime.now)
    updated_date = me.DateTimeField(required=True, default=datetime.datetime.now)
