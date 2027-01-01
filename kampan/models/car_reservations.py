import datetime
import decimal

import bson
import mongoengine as me

RESERVATION_TYPES = [
    ("domestic", "ใบขอใช้รถยนต์ไปปฏิบัติงานภายในประเทศ"),
    ("airport", "ใบขอใช้รถ รับ-ส่ง สนามบินหาดใหญ่"),
    ("welfare", "ใบขอใช้รถประเภทสวัสดิการบุคลากร"),
    ("abroad", "ขอใช้รถยนต์พร้อมพนักงานขับรถไปปฏิบัติงานต่างประเทศ"),
]

PROVINCE_SCOPES = [
    ("in_province", "ภายในจังหวัด"),
    ("out_of_province", "ต่างจังหวัด"),
]

# พื้นที่ของใบแทรกแบบเก่า (is_insert)
INSERT_SCOPES = [
    ("in_campus", "ในมหาวิทยาลัย"),
    ("in_province", "ในจังหวัด"),
]

RESERVATION_STATUS = [
    ("pending", "รออนุมัติ"),
    ("active", "อนุมัติแล้ว"),
    ("completed", "เสร็จสิ้น"),
    ("denied", "ไม่อนุมัติ"),
    ("cancel_requested", "ขอยกเลิก"),
    ("cancelled", "ยกเลิก"),
]

# ลำดับที่แสดงในตัวกรองและคำอธิบายสีของตารางรถ: ตามวงจรของงาน แล้วตามด้วยสถานะที่ซ่อนไว้โดยปริยาย
RESERVATION_STATUS_DISPLAY = [
    ("active", "อนุมัติแล้ว"),
    ("pending", "รออนุมัติ"),
    ("cancel_requested", "ขอยกเลิก"),
    ("completed", "เสร็จสิ้น"),
    ("denied", "ไม่อนุมัติ"),
    ("cancelled", "ยกเลิก"),
]

# ประเภทรถที่ผู้ขอเลือกได้ในใบขอ (ตามแบบฟอร์มจริง)
VEHICLE_KINDS = ["บัส", "ตู้", "เก๋ง", "มินิบัส"]

# หน่วยงานใน สนอ. เลือกรับผิดชอบค่าใช้จ่าย (ตารางท้ายใบ ใช้เฉพาะหน่วยงานในสำนักงานอธิการบดี)
COST_FUEL = "ค่าน้ำมันเชื้อเพลิง"
COST_ALLOWANCE = "เบี้ยเลี้ยง"
COST_DRIVER_LODGING = "ค่าที่พักของพนักงานขับรถ"
COST_NONE = "ไม่รับผิดชอบ"
DOMESTIC_COST_RESPONSIBILITIES = [
    COST_FUEL,
    COST_ALLOWANCE,
    COST_DRIVER_LODGING,
    COST_NONE,
]

AIRPORT_TRANSFERS = [("pickup", "รับ"), ("dropoff", "ส่ง")]
AIRPORT_COST_RESPONSIBILITIES = [COST_FUEL, COST_ALLOWANCE, COST_NONE]
AIRPORT_MAX_PASSENGERS = 5

WELFARE_EMPLOYEE_TYPES = ["พนักงานมหาวิทยาลัย", "ลูกจ้างประจำ", "พนักงานเงินรายได้"]
WELFARE_VEHICLE_KINDS = ["บัส", "ตู้"]
WELFARE_EVENT_TYPES = ["อุปสมบท", "มงคลสมรส", "ฌาปนกิจศพ"]

# กรณีค่าใช้จ่ายของทริปที่ พขร. เลือกตอนปิดงาน
EXPENSE_CASES = [
    ("requester_unit_pays", "หน่วยงานผู้ขอใช้รถรับผิดชอบค่าใช้จ่าย"),
    ("fleet_card", "เติมฟลีตการ์ดน้ำมัน"),
]

# ผู้ขอยืนยันเวลาปิดงานของ พขร. ("auto_confirmed" ไม่เก็บลงฐานข้อมูล คำนวณจากเวลา)
CLOSE_CONFIRMATIONS = [
    ("confirmed", "ถูกต้อง"),
    ("disputed", "ไม่ถูกต้อง"),
]
CLOSE_CONFIRMATION_DAYS = 3

STEP_DECISIONS = [("approved", "อนุมัติ"), ("denied", "ไม่อนุมัติ")]

AUDIT_ACTIONS = [
    ("submitted", "ยื่นคำขอ"),
    ("edited", "แก้ไขคำขอ"),
    ("approved", "อนุมัติ"),
    ("denied", "ไม่อนุมัติ"),
    ("approver_changed", "เปลี่ยนผู้อนุมัติ"),
    ("cancel_requested", "ขอยกเลิก"),
    ("cancel_confirmed", "รับทราบการยกเลิก"),
    ("cancelled", "ยกเลิก"),
    ("started", "เริ่มงาน"),
    ("completed", "ปิดงาน"),
    ("overtime_changed", "เปลี่ยนสถานะงานนอกเวลา"),
    ("time_changed", "แก้เวลางาน"),
    ("inserted", "แทรกงาน"),
    ("vehicle_count_reduced", "ลดจำนวนรถ"),
    ("close_confirmed", "ผู้ขอยืนยันเวลาปิดงาน"),
    ("close_disputed", "ผู้ขอแจ้งเวลาปิดงานไม่ถูกต้อง"),
    ("document_issued", "ออกเอกสาร"),
    ("reimbursement_sent", "ส่งเบิก"),
    ("reimbursement_cancelled", "ยกเลิกการส่งเบิก"),
    ("reimbursement_saved", "บันทึกใบเบิก"),
    ("reimbursement_completed", "เบิกแล้ว"),
    ("reimbursement_reopened", "แก้กลับเป็นรอเบิก"),
]


ACTING_PREFIX = "รักษาการแทน"


def acting_position(label: str, is_acting: bool) -> str:
    """ชื่อตำแหน่งที่แสดง: นำหน้าด้วย "รักษาการแทน" เมื่อตัดสินในฐานะรักษาการ"""
    return f"{ACTING_PREFIX}{label}" if is_acting and label else label


class StepApproval(me.EmbeddedDocument):
    step_key = me.StringField(required=True)
    label = me.StringField()
    decision = me.StringField(choices=STEP_DECISIONS)
    decided_by = me.ReferenceField("User", dbref=True)
    decided_at = me.DateTimeField()
    comment = me.StringField(default="")
    # ลายเซ็น (PNG) ณ ตอนอนุมัติ: เอกสารที่พิมพ์ซ้ำภายหลังใช้ลายเซ็นนี้ ไม่ใช่ลายเซ็นที่ผู้ใช้เปลี่ยนทีหลัง
    signature = me.BinaryField()
    # ตัดสินในฐานะรักษาการ ณ ตอนนั้น (สถานะรักษาการของสมาชิกเปลี่ยนได้ภายหลัง)
    is_acting = me.BooleanField(default=False)


class FieldChange(me.EmbeddedDocument):
    """ข้อมูลหนึ่งช่องที่ถูกแก้ใน log หนึ่งรายการ (เดิม/ใหม่เก็บเป็นข้อความที่แสดงผล)"""

    field = me.StringField(required=True)
    label = me.StringField(default="")
    old = me.StringField(default="")
    new = me.StringField(default="")


class ReservationAuditLog(me.EmbeddedDocument):
    """ประวัติของคำขอ: ใคร ทำอะไร ขั้นไหน เมื่อไร และข้อมูลที่แก้ (ถ้ามี)"""

    action = me.StringField(choices=AUDIT_ACTIONS, required=True)
    actor = me.ReferenceField("User", dbref=True)
    created_date = me.DateTimeField(required=True, default=datetime.datetime.now)
    step_key = me.StringField(default="")
    step_label = me.StringField(default="")
    is_acting = me.BooleanField(default=False)
    comment = me.StringField(default="")
    changes = me.ListField(me.EmbeddedDocumentField(FieldChange))

    def get_action_display(self):
        return dict(AUDIT_ACTIONS).get(self.action, self.action)

    def get_step_display(self) -> str:
        return acting_position(self.step_label, self.is_acting)


class DomesticDetails(me.EmbeddedDocument):
    """ฟิลด์เฉพาะของใบขอใช้รถยนต์ไปปฏิบัติงานภายในประเทศ (`domestic`)

    เรื่อง (subject) เก็บที่ `CarReservation.request_reason` และสถานที่ปฏิบัติงานเก็บที่
    `CarReservation.location` ซึ่งเป็นฟิลด์ร่วมของคำขอ
    """

    vehicle_kind = me.StringField(choices=VEHICLE_KINDS, required=True)
    vehicle_count = me.IntField(min_value=1, required=True)
    district = me.StringField(required=True, max_length=256)  # อำเภอ
    province = me.StringField(required=True, max_length=256)  # จังหวัด
    # ผู้ขอเป็นหน่วยงานใน สนอ. หรือไม่ เก็บ cost_responsibilities เฉพาะเมื่อเป็น True
    in_office_of_president = me.BooleanField(default=False)
    cost_responsibilities = me.ListField(
        me.StringField(choices=DOMESTIC_COST_RESPONSIBILITIES)
    )


class AirportPassenger(me.EmbeddedDocument):
    name = me.StringField(required=True, max_length=256)
    phone = me.StringField(required=True, max_length=32)


class AirportDetails(me.EmbeddedDocument):
    """ฟิลด์เฉพาะของใบขอใช้รถ รับ-ส่ง สนามบินหาดใหญ่ (`airport`)

    สถานที่ (`CarReservation.location`) คือสนามบินหาดใหญ่ และ `CarReservation.passenger_number`
    นับจาก `passengers`
    """

    transfer = me.StringField(choices=AIRPORT_TRANSFERS, required=True)
    flight_number = me.StringField(required=True, max_length=32)
    flight_date = me.DateField(required=True)
    arrival_time = me.StringField(default="")  # เวลาเครื่องบินถึง "HH:MM"
    departure_time = me.StringField(default="")  # เวลาเครื่องบินออก "HH:MM"
    passengers = me.ListField(
        me.EmbeddedDocumentField(AirportPassenger), max_length=AIRPORT_MAX_PASSENGERS
    )
    requester_position = me.StringField(required=True, max_length=256)
    in_office_of_president = me.BooleanField(default=False)
    cost_responsibilities = me.ListField(
        me.StringField(choices=AIRPORT_COST_RESPONSIBILITIES)
    )

    def get_transfer_display(self):
        return dict(AIRPORT_TRANSFERS).get(self.transfer, self.transfer)


class WelfareDetails(me.EmbeddedDocument):
    """ฟิลด์เฉพาะของใบขอใช้รถประเภทสวัสดิการบุคลากร (`welfare`)

    `CarReservation.requester_unit` คือสังกัด (`affiliation`) และ `CarReservation.location`
    ประกอบจากที่อยู่บ้านเจ้าภาพ แบบฟอร์มจริงไม่มีช่องจำนวนผู้โดยสารและจำนวนคัน
    """

    employee_type = me.StringField(choices=WELFARE_EMPLOYEE_TYPES, required=True)
    affiliation = me.StringField(required=True, max_length=256)  # สังกัด
    vehicle_kind = me.StringField(choices=WELFARE_VEHICLE_KINDS, required=True)
    event_type = me.StringField(choices=WELFARE_EVENT_TYPES)
    host_name = me.StringField(required=True, max_length=256)  # งานของ (เจ้าภาพ)
    house = me.StringField(required=True, max_length=256)  # สถานที่ไปบ้าน
    subdistrict = me.StringField(required=True, max_length=256)  # ตำบล
    district = me.StringField(required=True, max_length=256)  # อำเภอ
    province = me.StringField(required=True, max_length=256)  # จังหวัด


class AbroadDetails(me.EmbeddedDocument):
    """ฟิลด์เฉพาะของบันทึกข้อความขอใช้รถยนต์ไปปฏิบัติงานต่างประเทศ (`abroad`)

    เรื่อง (subject) เก็บที่ `CarReservation.request_reason`, สถานที่ (`CarReservation.location`)
    ประกอบจากเมือง/ประเทศ และเอกสารโครงการแนบที่ `CarReservation.project_file`
    """

    section = me.StringField(required=True, max_length=256)  # ส่วนงาน
    document_number = me.StringField(required=True, max_length=256)  # ที่ (เลขหนังสือ)
    vehicle_kind = me.StringField(choices=VEHICLE_KINDS, required=True)
    vehicle_count = me.IntField(min_value=1, required=True)
    city_state = me.StringField(required=True, max_length=256)  # เมือง/รัฐ
    country = me.StringField(required=True, max_length=256)  # ประเทศ
    coordinator_name = me.StringField(required=True, max_length=256)
    coordinator_phone = me.StringField(required=True, max_length=32)
    requester_position = me.StringField(required=True, max_length=256)


class CarAssignment(me.EmbeddedDocument):
    """รถหนึ่งคันกับ พขร. หนึ่งคนของคำขอ พร้อมรายงานปิดงานและการยืนยันเวลาปิดงานของชุดนั้น

    คำขอหนึ่งใบมีได้หลายชุด (ตามจำนวนรถที่ขอ) แต่ละ พขร. ปิดงานของชุดตัวเอง
    """

    assignment_id = me.ObjectIdField(required=True, default=bson.ObjectId)  # ใช้ใน URL
    car = me.ReferenceField("Car", dbref=True)
    driver = me.ReferenceField("User", dbref=True)
    is_overtime = me.BooleanField(default=False)  # งานนอกเวลา (OT) ผู้จัดรถเป็นผู้ติ๊ก

    last_mileage = me.IntField(min_value=0)
    last_mileage_before = me.IntField(min_value=0)

    # รายงานท้ายใบที่ พขร. กรอกตอนปิดงาน (last_mileage_before = เลข กม. ออก, last_mileage = เลข กม. กลับ)
    fuel_liters = me.DecimalField(min_value=0, precision=2)
    expense_case = me.StringField(choices=EXPENSE_CASES)
    cost_baht = me.DecimalField(
        min_value=0, max_value=1e12, precision=2, rounding=decimal.ROUND_HALF_EVEN
    )
    started_at = me.DateTimeField()
    completed_at = me.DateTimeField()
    # IP ที่ พขร. ปิดงาน และผลเทียบกับช่วง IP ของมหาวิทยาลัย (None = ไม่ได้ตั้งช่วงไว้ ไม่มีผลตรวจ)
    closed_ip = me.StringField()
    # รูปเลขไมล์ก่อนออก/หลังกลับ ถ่ายด้วยกล้องในหน้าปิดงาน และเวลาที่เซิร์ฟเวอร์รับรูป
    mileage_photo_out = me.FileField(collection_name="car_reservation_mileage_photo_out")
    mileage_photo_in = me.FileField(collection_name="car_reservation_mileage_photo_in")
    mileage_photos_at = me.DateTimeField()
    closed_off_campus = me.BooleanField(default=None)

    # ผู้ขอยืนยันเวลาเริ่ม/ปิดงานที่ พขร. บันทึก (ตอบได้ครั้งเดียว ภายใน 3 วันหลังปิดงาน)
    close_confirmation = me.StringField(choices=CLOSE_CONFIRMATIONS)
    close_confirmed_by = me.ReferenceField("User", dbref=True)
    close_confirmed_at = me.DateTimeField()
    close_reported_end = me.DateTimeField()  # เวลาสิ้นสุดจริงที่ผู้ขอแจ้งตอนตอบ "ไม่ถูกต้อง"
    close_dispute_note = me.StringField(default="", max_length=516)

    @property
    def is_closed(self):
        return self.completed_at is not None

    def close_confirmation_status(self, now=None):
        """สถานะการยืนยันเวลาปิดงาน: None (ยังไม่ปิดงาน), pending, confirmed, disputed, auto_confirmed

        ไม่มีใครตอบภายใน 3 วันหลัง completed_at ถือว่า auto_confirmed (ไม่มี scheduler จึงคำนวณตอนอ่าน)
        """
        if self.completed_at is None:
            return None
        if self.close_confirmation:
            return self.close_confirmation
        now = now or datetime.datetime.now()
        if now - self.completed_at > datetime.timedelta(days=CLOSE_CONFIRMATION_DAYS):
            return "auto_confirmed"
        return "pending"

    @property
    def distance_km(self):
        """ระยะทางรวมของทริป (เลข กม. กลับ - เลข กม. ออก) ยังไม่ปิดงานคือ None"""
        if self.last_mileage is None or self.last_mileage_before is None:
            return None
        return self.last_mileage - self.last_mileage_before


class InsertedJob(me.EmbeddedDocument):
    """งานแทรก: ที่ที่ พขร. ต้องแวะเพิ่มระหว่างงานหลัก ใช้เวลา รถ และการปิดงานของงานหลัก"""

    insert_id = me.ObjectIdField(required=True, default=bson.ObjectId)
    assignment_id = me.ObjectIdField(required=True)  # CarAssignment ที่รับงานนี้
    location = me.StringField(required=True, max_length=516)
    reason = me.StringField(required=True, max_length=516)
    created_by = me.ReferenceField("User", dbref=True)
    created_date = me.DateTimeField(required=True, default=datetime.datetime.now)

    @property
    def summary(self):
        return f"{self.location} (เหตุผล: {self.reason})"


class CarReservation(me.Document):
    meta = {
        "collection": "car_reservations",
        # ทุก query กรอง org + status แล้วตามด้วยช่วงเวลา รถ คนขับ หรือผู้ขอ
        "indexes": [
            ("organization", "status", "departure_datetime"),
            ("organization", "assignments.car", "status", "departure_datetime"),
            ("organization", "assignments.driver", "status", "departure_datetime"),
            ("organization", "creator", "-created_date"),
            # คำขอรอเบิกและ badge: reimbursed_at มาก่อน จึงไม่ต้องอ่านใบที่เบิกแล้วซึ่งสะสมขึ้นเรื่อย ๆ
            ("organization", "reimbursed_at", "-reimbursement_sent_at", "-id"),
        ],
    }

    organization = me.ReferenceField("Organization", dbref=True, required=True)
    division = me.ReferenceField("Division", dbref=True)

    creator = me.ReferenceField("User", dbref=True)
    requester_signature = me.BinaryField()  # ลายเซ็นผู้ขอ ณ ตอนยื่น (เหตุผลเดียวกับ StepApproval.signature)
    updater = me.ReferenceField("User", dbref=True)
    created_date = me.DateTimeField(required=True, default=datetime.datetime.now)
    updated_date = me.DateTimeField(
        required=True, default=datetime.datetime.now, auto_now=True
    )

    requester_unit = me.StringField(default="", max_length=256)  # คณะ/หน่วยงานของผู้ขอ
    phone = me.StringField(default="", max_length=32)
    # ผู้ติดต่อรับแจ้งสถานะ: อีเมลนี้ได้รับทุกอีเมลที่ส่งถึงผู้ขอด้วย
    contact_name = me.StringField(default="", max_length=256)
    contact_email = me.StringField(default="", max_length=256)
    location = me.StringField(default="", max_length=516, required=True)
    request_reason = me.StringField(default="", max_length=516, required=True)
    departure_datetime = me.DateTimeField(required=True, default=datetime.datetime.now)
    return_datetime = me.DateTimeField(default=datetime.datetime.now)
    passenger_number = me.IntField(min_value=0, required=True, default=0)
    pickup_place = me.StringField(default="", max_length=516)  # สถานที่ให้รถไปจอดรับ
    pickup_time = me.StringField(default="")  # เวลารับ รูปแบบ "HH:MM"

    request_type = me.StringField(choices=RESERVATION_TYPES, required=True)
    province_scope = me.StringField(choices=PROVINCE_SCOPES)

    # ฟิลด์เฉพาะประเภทใบขอ: embedded document หนึ่งชนิดต่อ request_type
    details = me.GenericEmbeddedDocumentField(
        choices=[DomesticDetails, AirportDetails, WelfareDetails, AbroadDetails]
    )
    # เอกสารโครงการที่แนบกับใบขอไปต่างประเทศ (ประเภทอื่นไม่มี)
    project_file = me.FileField(collection_name="car_reservation_project_files")

    is_urgent = me.BooleanField(default=False)  # ยื่นล่วงหน้าน้อยกว่าที่กำหนดและผู้ขอยืนยันแล้ว

    # งานแทรกของใบนี้ ผู้จัดรถเพิ่มหลังอนุมัติแล้ว (เขียนด้วย $push ใน flow.insert_job)
    inserted_jobs = me.ListField(me.EmbeddedDocumentField(InsertedJob))

    # ใบแทรกแบบเก่าที่เป็นคำขอแยก: ไม่สร้างใหม่แล้ว แต่ใบเดิมยังเปิดดูและปิดงานได้
    is_insert = me.BooleanField(default=False)
    insert_scope = me.StringField(choices=INSERT_SCOPES)

    status = me.StringField(default="pending", choices=RESERVATION_STATUS)
    route_snapshot = me.ListField(me.StringField())  # เส้นทางอนุมัติที่ตรึงไว้ตอนยื่น
    current_step = me.IntField(default=0)
    step_approvals = me.ListField(me.EmbeddedDocumentField(StepApproval))
    # step_key -> ผู้อนุมัติที่ขั้นก่อนหน้าเลือก: เฉพาะคนนี้เห็นใบในกล่องรออนุมัติและตัดสินได้
    assigned_approvers = me.MapField(me.ReferenceField("User", dbref=True))
    audit_logs = me.ListField(me.EmbeddedDocumentField(ReservationAuditLog))

    # ผู้จัดรถขออนุมัติให้ผู้ร่วมเดินทางไปปฏิบัติงานต่างจังหวัด (เฉพาะ domestic ต่างจังหวัด และ abroad)
    extra_travelers = me.StringField(default="", max_length=516)

    # รถ+พขร. ที่ผู้จัดรถจัดให้ (หนึ่งชุดต่อรถหนึ่งคัน) ว่างจนกว่าจะถึงขั้นผู้จัดรถ
    assignments = me.ListField(me.EmbeddedDocumentField(CarAssignment))

    # ส่งเบิก: ผู้จัดรถส่งใบที่เสร็จสิ้นให้การเงิน (ว่าง = ยังไม่ส่ง รวมใบเก่าที่ไม่มีฟิลด์นี้)
    reimbursement_sent_at = me.DateTimeField()
    reimbursement_sent_by = me.ReferenceField("User", dbref=True)
    reimbursed_at = me.DateTimeField()  # การเงินกดเบิกแล้ว (แก้กลับได้)
    reimbursed_by = me.ReferenceField("User", dbref=True)

    def get_assignment(self, assignment_id):
        """ชุดที่ assignment_id ตรงกัน (รับ str หรือ ObjectId) ไม่มีหรือ id ผิดรูปแบบคืน None"""
        try:
            assignment_id = bson.ObjectId(str(assignment_id))
        except (bson.errors.InvalidId, TypeError):
            return None
        for assignment in self.assignments:
            if assignment.assignment_id == assignment_id:
                return assignment
        return None

    def inserted_jobs_of(self, assignment):
        """งานแทรกของรถคันนี้ ตามลำดับที่เพิ่ม"""
        return [job for job in self.inserted_jobs if job.assignment_id == assignment.assignment_id]

    @property
    def first_assignment(self):
        return self.assignments[0] if self.assignments else None

    @property
    def cars(self):
        return [a.car for a in self.assignments if a.car is not None]

    @property
    def drivers(self):
        return [a.driver for a in self.assignments if a.driver is not None]

    @property
    def has_overtime(self):
        return any(a.is_overtime for a in self.assignments)

    @property
    def all_closed(self):
        """ทุกชุดปิดงานแล้ว (คำขอที่ยังไม่มีชุดไม่นับ)"""
        return bool(self.assignments) and all(a.is_closed for a in self.assignments)


def required_vehicle_count(reservation):
    """จำนวนรถที่ผู้จัดรถต้องจัด: ตามช่องจำนวนรถของใบขอ (ในประเทศ ต่างประเทศ) ประเภทอื่นและคำขอแทรกคันเดียว"""
    return getattr(reservation.details, "vehicle_count", None) or 1
