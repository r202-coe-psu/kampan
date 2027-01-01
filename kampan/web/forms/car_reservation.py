import datetime
import io
import re

from PIL import Image, UnidentifiedImageError
from flask_wtf.file import FileAllowed, FileField, FileRequired
from wtforms import fields, validators, widgets
from wtforms import SelectField, SelectMultipleField

from kampan import models, utils
from kampan.utils import car_reservation_paper_layouts as paper_layouts
from kampan.web.forms import accounts
from kampan.web.forms.thai_messages import ThaiFlaskForm, ThaiForm


PICKUP_TIME_FORMAT = "%H:%M"

# เพดานของช่องตัวเลข: กันค่าที่ล้น int64 ของ Mongo (500) และเลขไมล์ผิดที่จะล็อกอยู่ใน Car.last_mileage ถาวร
MAX_PASSENGERS = 999
MAX_VEHICLES = 99
MAX_SEATS = 100
MAX_MILEAGE = 9_999_999
MAX_FUEL_LITERS = 99_999
MAX_TRIP_COST = 9_999_999

PAPER_LENGTH_MESSAGE = "ยาวเกินช่องในแบบฟอร์มใบขอใช้รถ (ไม่เกิน %(max)d ตัวอักษร)"
# ฟิลด์ฟอร์มที่พิมพ์ลงช่องของแบบฟอร์มชื่อต่างจากชื่อฟิลด์
PAPER_VARS = {"requester_unit": "unit", "affiliation": "unit"}
# เลือกจากรายการอ้างอิงเท่านั้น และชื่อยาวสุดในรายการพิมพ์ได้ครบอยู่แล้ว (ตำบลยาวสุด 23 ตัวเกินเพดานที่ประมาณไว้)
LOCATION_FIELDS = ("province", "district", "subdistrict")


def cap_length_to_paper(field, var, request_types):
    """ลดเพดาน Length ของ field ให้ข้อความพิมพ์ลงช่อง var ของแบบฟอร์มได้ครบไม่ถูกตัด"""
    limit = paper_layouts.max_chars(var, request_types)
    lengths = [check for check in field.validators if isinstance(check, validators.Length)]
    if limit is None or not lengths or lengths[0].max <= limit:
        return
    # สร้าง list ใหม่: list เดิมแชร์กับฟอร์มอื่นของ class เดียวกัน
    field.validators = [
        *(check for check in field.validators if check not in lengths),
        validators.Length(max=limit, message=PAPER_LENGTH_MESSAGE),
    ]
    field.flags.maxlength = limit


PHONE_FORMAT_MESSAGE = "กรอกเบอร์ภายใน 4 หลัก เบอร์บ้าน 9 หลัก หรือมือถือ 10 หลัก"
PHONE_PATTERN = re.compile(r"[0-9]{4}|[0-9]{9}|[0-9]{10}")
# data-phone-message: ให้สคริปต์ของหน้าฟอร์ม (_field_checks.html) ตรวจด้วยกฎเดียวกันก่อนส่ง
PHONE_RENDER_KW = {
    "placeholder": "เช่น 0812345678",
    "inputmode": "tel",
    "data-phone-message": PHONE_FORMAT_MESSAGE,
}


def strip_phone(value):
    """ตัดขีด (รวมขีดยาวที่ติดมาจาก Word/PDF) และช่องว่างออกจากเบอร์ (รันก่อนตรวจรูปแบบ)"""
    return re.sub(r"[-\u2010-\u2015\u2212\s]", "", value) if value else value


def validate_phone(form, field):
    # ช่องเบอร์ไม่ใช้ Length: maxlength ของเบราว์เซอร์จะตัดเบอร์ที่วางมาพร้อมช่องว่างจนเหลือไม่ครบหลัก
    if not PHONE_PATTERN.fullmatch(field.data or ""):
        raise validators.ValidationError(PHONE_FORMAT_MESSAGE)


class TripTimesMixin:
    """ตรวจว่าวันเวลากลับไม่ก่อนวันเวลาออก โดยขึ้น error ใต้ช่องที่ผิด (วันกลับ หรือ เวลากลับ)"""

    RETURN_DATE_MESSAGE = "วันกลับต้องไม่ก่อนวันออกเดินทาง"
    RETURN_TIME_MESSAGE = "เวลากลับต้องไม่ก่อนเวลาออกเดินทาง"
    RETURN_MAY_EQUAL_DEPARTURE = True

    def validate_return_date(self, field):
        departure = self.departure_date.data
        if departure and field.data and field.data < departure:
            raise validators.ValidationError(self.RETURN_DATE_MESSAGE)

    def validate_return_time(self, field):
        departure = self.departure_time.data
        if (
            not self.departure_date.data
            or self.departure_date.data != self.return_date.data
            or departure is None
            or field.data is None
        ):
            return
        if field.data < departure or (
            field.data == departure and not self.RETURN_MAY_EQUAL_DEPARTURE
        ):
            raise validators.ValidationError(self.RETURN_TIME_MESSAGE)


class CommonReservationForm(TripTimesMixin, ThaiFlaskForm):
    """ฟิลด์ที่ใช้ร่วมกันทุกประเภทใบขอ: ผู้ขอ วันเวลาไป-กลับ และที่ให้รถไปจอดรับ

    ฟิลด์ข้อความที่พิมพ์ลงแบบฟอร์มของ request_type ถูกจำกัดความยาวให้พอดีช่องในแบบฟอร์ม
    """

    request_type = None

    requester_unit = fields.StringField(
        "คณะ/หน่วยงาน",
        render_kw={"placeholder": "เช่น คณะวิศวกรรมศาสตร์"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    phone = fields.StringField(
        "เบอร์โทรศัพท์ผู้ขอใช้รถ",
        filters=[strip_phone],
        render_kw=PHONE_RENDER_KW,
        validators=[validators.DataRequired(), validate_phone],
    )
    contact_name = fields.StringField(
        "ชื่อผู้ติดต่อรับแจ้งสถานะ",
        render_kw={"placeholder": "ชื่อ-นามสกุลผู้ใช้รถจริง"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    contact_email = fields.EmailField(
        "อีเมลผู้ติดต่อรับแจ้งสถานะ",
        render_kw={"placeholder": "เช่น name@psu.ac.th"},
        validators=[
            validators.DataRequired(),
            validators.Length(max=256),
            validators.Regexp(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", message="รูปแบบอีเมลไม่ถูกต้อง"),
        ],
    )
    departure_date = fields.DateField(
        "วันออกเดินทาง", validators=[validators.InputRequired()]
    )
    departure_time = fields.TimeField(
        "เวลาออกเดินทาง", validators=[validators.InputRequired()]
    )
    return_date = fields.DateField(
        "วันกลับถึงมหาวิทยาลัย", validators=[validators.InputRequired()]
    )
    return_time = fields.TimeField(
        "เวลากลับถึงมหาวิทยาลัย", validators=[validators.InputRequired()]
    )
    pickup_place = fields.StringField(
        "ให้รถไปจอดรับที่",
        render_kw={"placeholder": "เช่น หน้าอาคารสำนักงานอธิการบดี"},
        validators=[validators.DataRequired(), validators.Length(max=516)],
    )
    pickup_time = fields.TimeField(
        "เวลารับ", validators=[validators.InputRequired()]
    )
    confirm_urgent = fields.BooleanField("ยืนยันยื่นคำขอแบบเร่งด่วน")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.request_type is None:
            return
        for name, field in self._fields.items():
            if name not in LOCATION_FIELDS:
                cap_length_to_paper(field, PAPER_VARS.get(name, name), (self.request_type,))

    def reservation_fields(self):
        """ฟิลด์ร่วมของ CarReservation ที่ได้จากฟอร์ม (ประเภทย่อยเติมของตัวเองต่อ)"""
        return {
            # ฟอร์มที่ตัด requester_unit ออก (เช่น สวัสดิการใช้สังกัด) ตั้งค่านี้เองต่อจากนี้
            "requester_unit": self.requester_unit.data if self.requester_unit else "",
            "phone": self.phone.data,
            "contact_name": self.contact_name.data.strip(),
            "contact_email": self.contact_email.data.strip(),
            "pickup_place": self.pickup_place.data,
            "pickup_time": self.pickup_time.data.strftime(PICKUP_TIME_FORMAT),
        }

    def build_details(self):
        """embedded document ของฟิลด์เฉพาะประเภท (None ถ้าประเภทนั้นไม่มี)"""
        return None

    def attach_files(self, reservation):
        """เก็บไฟล์แนบของฟอร์ม (ถ้ามี) ลงคำขอก่อนบันทึก"""

    # ฟิลด์ที่ตอนแก้ไขไม่ต้องกรอกใหม่ถ้าไม่ต้องการเปลี่ยน (เช่น ไฟล์แนบเดิม)
    def allow_existing_attachments(self):
        pass

    def _tracked_fields(self):
        return [
            (name, field)
            for name, field in self._fields.items()
            if name not in UNTRACKED_FIELDS
        ]

    def change_labels(self):
        """{ชื่อฟิลด์: ป้ายภาษาไทย} ของข้อมูลคำขอที่ลงประวัติเมื่อแก้ไข เรียงตามฟอร์ม"""
        return {name: field.label.text for name, field in self._tracked_fields()}

    def describe(self, reservation):
        """{ชื่อฟิลด์: ข้อความแสดงผลของค่าที่เก็บในคำขอ} ไว้เทียบก่อน-หลังแก้ไข"""
        return {
            name: self._display(field, self._stored_value(reservation, name))
            for name, field in self._tracked_fields()
        }

    @staticmethod
    def _stored_value(reservation, name):
        if name in TRIP_MOMENT_FIELDS:
            moment = getattr(reservation, TRIP_MOMENT_FIELDS[name])
            return moment.date() if name.endswith("date") else moment.time()
        if name == "project_file":
            return reservation.project_file.filename if reservation.project_file else None
        name = DETAIL_ATTRIBUTES.get(name, name)
        for source in (reservation, reservation.details):
            if source is not None and hasattr(source, name):
                return getattr(source, name)
        return None

    @staticmethod
    def _display(field, value):
        choices = {
            (choice[0] if isinstance(choice, tuple) else choice): (
                choice[1] if isinstance(choice, tuple) else choice
            )
            for choice in (getattr(field, "choices", None) or [])
        }
        if isinstance(value, list):
            if choices:
                value = [key for key in choices if key in value]
            parts = [
                f"{item.name} ({item.phone})" if hasattr(item, "phone") else choices.get(item, item)
                for item in value
            ]
            return ", ".join(parts) or NO_VALUE_TEXT
        if isinstance(value, bool):
            return "ใช่" if value else "ไม่ใช่"
        if isinstance(value, datetime.date):
            return value.strftime(DISPLAY_DATE_FORMAT)
        if isinstance(value, datetime.time):
            return value.strftime(PICKUP_TIME_FORMAT)
        if value in (None, ""):
            return NO_VALUE_TEXT
        return str(choices.get(value, value))

    def prefill(self, reservation):
        """ตั้งค่าเริ่มต้นของฟอร์มจากคำขอเดิม (หน้าแก้ไข) โดยดึงจากฟิลด์ร่วมก่อน แล้วจาก details"""
        details = reservation.details
        for name, field in self._fields.items():
            if name in ("csrf_token", "confirm_urgent", "project_file", "passengers"):
                continue
            for source in (reservation, details):
                if source is not None and hasattr(source, name):
                    field.data = getattr(source, name)
                    break
        self.departure_date.data = reservation.departure_datetime.date()
        self.departure_time.data = reservation.departure_datetime.time()
        self.return_date.data = reservation.return_datetime.date()
        self.return_time.data = reservation.return_datetime.time()
        self.pickup_time.data = _parse_hhmm(reservation.pickup_time)


# ตรวจ จังหวัด / อำเภอ / ตำบล กับข้อมูลอ้างอิง (dropdown ต่อกัน) ชั้นล่างตรวจเฉพาะเมื่อชั้นบนถูกแล้ว
# จะได้ไม่ขึ้น error ซ้ำทุกชั้นเมื่อชั้นบนผิด
def validate_thai_province(form, field):
    if not utils.thailand_location.is_valid(field.data):
        raise validators.ValidationError("กรุณาเลือกจังหวัดจากรายการ")


def validate_thai_district(form, field):
    province = form.province.data
    if utils.thailand_location.is_valid(province) and not utils.thailand_location.is_valid(
        province, field.data
    ):
        raise validators.ValidationError("กรุณาเลือกอำเภอจากรายการ")


def validate_thai_subdistrict(form, field):
    province, district = form.province.data, form.district.data
    if utils.thailand_location.is_valid(
        province, district
    ) and not utils.thailand_location.is_valid(province, district, field.data):
        raise validators.ValidationError("กรุณาเลือกตำบลจากรายการ")


def _parse_hhmm(value):
    if not value:
        return None
    return datetime.datetime.strptime(value, PICKUP_TIME_FORMAT).time()


NO_VALUE_TEXT = "-"
DISPLAY_DATE_FORMAT = "%d/%m/%Y"
# ฟิลด์ฟอร์มที่ไม่ใช่ข้อมูลของคำขอ (ไม่ลงประวัติการแก้ไข)
UNTRACKED_FIELDS = (
    "csrf_token",
    "confirm_urgent",
    "eligibility_confirmed",
    "direct_relative_confirmed",
)
# ฟิลด์ฟอร์มที่ชื่อต่างจากฟิลด์ใน details
DETAIL_ATTRIBUTES = {
    "flight_arrival_time": "arrival_time",
    "flight_departure_time": "departure_time",
}
TRIP_MOMENT_FIELDS = {
    "departure_date": "departure_datetime",
    "departure_time": "departure_datetime",
    "return_date": "return_datetime",
    "return_time": "return_datetime",
}


class DomesticReservationForm(CommonReservationForm):
    """ใบขอใช้รถยนต์ไปปฏิบัติงานภายในประเทศ"""

    request_type = "domestic"

    location = fields.StringField(
        "สถานที่ปฏิบัติงาน",
        render_kw={"placeholder": "เช่น มหาวิทยาลัยเชียงใหม่"},
        validators=[validators.DataRequired(), validators.Length(max=516)],
    )
    request_reason = fields.StringField(
        "วัตถุประสงค์การเดินทาง",
        render_kw={"placeholder": "เช่น ประชุมวิชาการ, ศึกษาดูงาน, รับ-ส่งวิทยากร"},
        validators=[validators.DataRequired(), validators.Length(max=516)],
    )
    passenger_number = fields.IntegerField(
        "จำนวนผู้โดยสาร",
        render_kw={"placeholder": "เช่น 5"},
        validators=[validators.InputRequired(), validators.NumberRange(min=0, max=MAX_PASSENGERS)],
        widget=widgets.NumberInput(),
    )

    vehicle_kind = fields.SelectField(
        "ประเภทรถ",
        choices=models.car_reservations.VEHICLE_KINDS,
        validators=[validators.DataRequired()],
    )
    vehicle_count = fields.IntegerField(
        "จำนวนรถ (คัน)",
        render_kw={"placeholder": "เช่น 1"},
        validators=[validators.InputRequired(), validators.NumberRange(min=1, max=MAX_VEHICLES)],
        widget=widgets.NumberInput(),
    )
    province = fields.StringField(
        "จังหวัด",
        validators=[validators.DataRequired("กรุณาเลือกจังหวัด"), validators.Length(max=256)],
    )
    district = fields.StringField(
        "อำเภอ",
        validators=[validators.DataRequired("กรุณาเลือกอำเภอ"), validators.Length(max=256)],
    )
    in_office_of_president = fields.BooleanField("หน่วยงานในสำนักงานอธิการบดี")
    cost_responsibilities = fields.SelectMultipleField(
        "ยินดีรับผิดชอบ",
        choices=models.car_reservations.DOMESTIC_COST_RESPONSIBILITIES,
        option_widget=widgets.CheckboxInput(),
        widget=widgets.ListWidget(prefix_label=False),
    )
    province_scope = fields.SelectField(
        "พื้นที่เดินทาง",
        choices=models.car_reservations.PROVINCE_SCOPES,
        validators=[validators.DataRequired()],
    )

    validate_province = validate_thai_province
    validate_district = validate_thai_district

    def reservation_fields(self):
        return {
            **super().reservation_fields(),
            "location": self.location.data,
            "request_reason": self.request_reason.data,
            "passenger_number": self.passenger_number.data,
            "province_scope": self.province_scope.data,
        }

    def build_details(self):
        return models.car_reservations.DomesticDetails(
            vehicle_kind=self.vehicle_kind.data,
            vehicle_count=self.vehicle_count.data,
            district=self.district.data,
            province=self.province.data,
            in_office_of_president=self.in_office_of_president.data,
            cost_responsibilities=(
                self.cost_responsibilities.data
                if self.in_office_of_president.data
                else []
            ),
        )


class AssignmentForm(ThaiForm):
    """หนึ่งชุด (รถ + พนักงานขับรถ + OT) ในฟอร์มจัดรถ: ซ้อนใน FieldList จึงไม่มี CSRF ของตัวเอง

    ชุดที่ว่างทั้งรถและ พขร. คือ "ไม่จัดรถคันนี้" ส่วนชุดที่กรอกครึ่งเดียวถือเป็นความผิดพลาด
    (ตรวจที่ view) choices ตั้งจาก org ตอนสร้างหน้า ส่วนสิทธิ์และเวลาชนกันตรวจที่ engine
    """

    car = fields.SelectField("รถ", choices=[], validate_choice=False)
    driver = fields.SelectField("พนักงานขับรถ", choices=[], validate_choice=False)
    is_overtime = fields.BooleanField("งานนอกเวลา (OT)")

    @property
    def is_blank(self):
        return not self.car.data and not self.driver.data

    @property
    def is_half_filled(self):
        return bool(self.car.data) != bool(self.driver.data)


def set_assignment_slots(form, count, car_choices, driver_choices):
    """ให้ form.assignments มีช่องครบ count ช่อง (เติมช่องว่างท้ายรายการ) และตั้ง choices ทุกช่อง

    ตัวเลือกแรกเป็น "ไม่เลือก" (ค่าว่าง) ช่องที่เกินจำนวนที่ส่งมาก็ยังเรนเดอร์ได้ตอนเปิดหน้า
    """
    while len(form.assignments) < count:
        form.assignments.append_entry()
    for entry in form.assignments:
        entry.form.car.choices = [("", "เลือกรถ"), *car_choices]
        entry.form.driver.choices = [("", "เลือกพนักงานขับรถ"), *driver_choices]


def chosen_assignments(form):
    """(ชุดที่กรอกครบ, มีชุดกรอกครึ่งเดียวหรือไม่) จาก form.assignments โดยข้ามชุดที่ว่างทั้งชุด

    ชุดคือ dict {car_id, driver_id, is_overtime} (ค่า id เป็นสตริงจากฟอร์ม view แปลงเป็น document เอง)
    """
    chosen = []
    half_filled = False
    for entry in form.assignments:
        slot = entry.form
        if slot.is_blank:
            continue
        if slot.is_half_filled:
            half_filled = True
            continue
        chosen.append(
            {
                "car_id": slot.car.data,
                "driver_id": slot.driver.data,
                "is_overtime": slot.is_overtime.data,
            }
        )
    return chosen, half_filled


class TripTimeForm(TripTimesMixin, ThaiForm):
    """เวลาใหม่ของงานที่อนุมัติแล้ว ซ้อนในฟอร์มอื่นจึงไม่มี CSRF ของตัวเอง

    เวลากลับเท่ากับเวลาออกผ่านที่นี่ได้ เพราะใบขอเก่ามีแบบนั้นและผู้จัดรถอาจไม่ได้แก้เวลา (engine ตรวจเมื่อแก้จริง)
    """

    departure_date = fields.DateField("วันออกเดินทาง", validators=[validators.DataRequired()])
    departure_time = fields.TimeField("เวลาออกเดินทาง", validators=[validators.DataRequired()])
    return_date = fields.DateField("วันกลับ", validators=[validators.DataRequired()])
    return_time = fields.TimeField("เวลากลับ", validators=[validators.DataRequired()])
    pickup_time = fields.TimeField("เวลารับ", validators=[validators.Optional()])
    # เวลาที่ผู้ใช้เห็นตอนเปิดฟอร์ม (flow.TripTimes.token) ไว้จับว่ามีคนแก้ไปก่อน
    seen = fields.HiddenField()

    def prefill(self, times):
        """ใส่เวลาปัจจุบันของงาน ทับค่าที่ส่งมากับฟอร์มด้วย (ช่องที่ยังมี raw_data จะแสดงค่าที่ส่งมาแทน data)"""
        for field in self:
            field.raw_data = None
        self.departure_date.data = times.departure.date()
        self.departure_time.data = times.departure.time()
        end = times.return_ or times.departure
        self.return_date.data = end.date()
        self.return_time.data = end.time()
        self.pickup_time.data = _parse_hhmm(times.pickup_time)
        self.seen.data = times.token


class TimeChangeForm(ThaiFlaskForm):
    """ผู้จัดรถแก้เวลางานจากหน้ารายละเอียด"""

    new = fields.FormField(TripTimeForm, "เวลาใหม่")


class MainJobFilterForm(ThaiForm):
    """ค้นหางานหลักในหน้าเพิ่มคำขอแทรก"""

    q = fields.StringField(
        "ค้นหา",
        render_kw={"placeholder": "วัตถุประสงค์ / สถานที่ / ผู้ขอ / พขร. / ทะเบียน", "maxlength": 128},
    )
    request_type = fields.SelectField("ประเภท", choices=[], validate_choice=False)
    date = fields.DateField("วันที่")


class InsertJobForm(TripTimesMixin, ThaiFlaskForm):
    """ผู้จัดรถเพิ่มคำขอแทรกเข้างานหลัก (ใช้รถและ พขร. ของงานหลัก) และแก้เวลางานหลักได้พร้อมกัน

    สิทธิ์ งานหลักที่เลือกได้ และเวลาชนกันตรวจที่ engine
    """

    RETURN_DATE_MESSAGE = "วันสิ้นสุดงานต้องไม่ก่อนวันเริ่มงาน"
    RETURN_MAY_EQUAL_DEPARTURE = False

    @property
    def RETURN_TIME_MESSAGE(self):
        # อ่านตอนใช้งาน: utils กับ forms import วนกัน ตอนสร้าง class นี้ flow อาจยังโหลดไม่เสร็จ
        return utils.car_reservation_flow.INSERT_END_NOT_AFTER_START

    main_job = fields.HiddenField("งานหลัก")  # flow.MainJob.key
    new = fields.FormField(TripTimeForm, "เวลาใหม่ของงานหลัก")
    departure_date = fields.DateField(
        "วันเริ่มงาน", validators=[validators.InputRequired()]
    )
    departure_time = fields.TimeField(
        "เวลาเริ่มงาน", validators=[validators.InputRequired()]
    )
    return_date = fields.DateField(
        "วันสิ้นสุดงาน", validators=[validators.InputRequired()]
    )
    return_time = fields.TimeField(
        "เวลาสิ้นสุดงาน", validators=[validators.InputRequired()]
    )
    location = fields.StringField(
        "สถานที่",
        render_kw={"placeholder": "เช่น สนามบินหาดใหญ่"},
        validators=[validators.DataRequired(), validators.Length(max=516)],
    )
    request_reason = fields.StringField(
        "เหตุผล",
        render_kw={"placeholder": "เช่น รับเอกสารด่วน"},
        validators=[validators.DataRequired(), validators.Length(max=516)],
    )
    insert_scope = fields.SelectField(
        "พื้นที่",
        choices=models.car_reservations.INSERT_SCOPES,
        validators=[validators.DataRequired()],
    )
    contact_name = fields.StringField(
        "ชื่อผู้ติดต่อรับแจ้งสถานะ",
        render_kw={"placeholder": "ชื่อ-นามสกุลผู้ใช้รถจริง"},
        validators=[validators.Optional(), validators.Length(max=256)],
    )
    contact_email = fields.EmailField(
        "อีเมลผู้ติดต่อรับแจ้งสถานะ",
        render_kw={"placeholder": "เช่น name@psu.ac.th"},
        validators=[
            validators.Optional(),
            validators.Length(max=256),
            validators.Regexp(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", message="รูปแบบอีเมลไม่ถูกต้อง"),
        ],
    )
    is_overtime = fields.BooleanField("งานนอกเวลา (OT)")


class PassengerRowForm(ThaiForm):
    """หนึ่งแถวของรายชื่อผู้โดยสารสนามบิน (แถวว่างทั้งแถวคือไม่ใช้)"""

    name = fields.StringField(
        "ชื่อผู้โดยสาร",
        render_kw={"placeholder": "ชื่อ-นามสกุล"},
        validators=[validators.Length(max=256)],
    )
    phone = fields.StringField(
        "เบอร์โทร",
        filters=[strip_phone],
        render_kw=PHONE_RENDER_KW,
        validators=[validators.Optional(), validate_phone],
    )


class AirportReservationForm(CommonReservationForm):
    """ใบขอใช้รถ รับ-ส่ง สนามบินหาดใหญ่"""

    request_type = "airport"
    AIRPORT = "สนามบินหาดใหญ่"

    transfer = fields.RadioField(
        "ต้องการให้รถไป",
        choices=models.car_reservations.AIRPORT_TRANSFERS,
        validators=[validators.DataRequired()],
    )
    flight_number = fields.StringField(
        "เที่ยวบินที่",
        render_kw={"placeholder": "เช่น TG2259"},
        validators=[validators.DataRequired(), validators.Length(max=32)],
    )
    flight_date = fields.DateField("วันที่", validators=[validators.InputRequired()])
    # ชื่อฟอร์มต่างจากโมเดลเพื่อไม่ชนกับ departure_time (เวลาออกเดินทางของรถ) ในฟิลด์ร่วม
    flight_arrival_time = fields.TimeField(
        "เครื่องบินถึงสนามบิน เวลา", validators=[validators.Optional()]
    )
    flight_departure_time = fields.TimeField(
        "เครื่องบินออกจากสนามบิน เวลา", validators=[validators.Optional()]
    )
    passengers = fields.FieldList(
        fields.FormField(PassengerRowForm),
        "รายชื่อผู้โดยสาร",
        min_entries=models.car_reservations.AIRPORT_MAX_PASSENGERS,
        max_entries=models.car_reservations.AIRPORT_MAX_PASSENGERS,
    )
    requester_position = fields.StringField(
        "ตำแหน่งผู้ขอใช้รถ",
        render_kw={"placeholder": "เช่น ผู้อำนวยการกองกายภาพ"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    in_office_of_president = fields.BooleanField("หน่วยงานในสำนักงานอธิการบดี")
    cost_responsibilities = fields.SelectMultipleField(
        "ยินดีรับผิดชอบ",
        choices=models.car_reservations.AIRPORT_COST_RESPONSIBILITIES,
        option_widget=widgets.CheckboxInput(),
        widget=widgets.ListWidget(prefix_label=False),
    )
    eligibility_confirmed = fields.BooleanField(
        "ข้าพเจ้าเป็นผู้บริหารหรือบุคลากรในสำนักงานอธิการบดี",
        validators=[validators.DataRequired("กรุณายืนยันสิทธิ์การขอใช้รถ")],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._cap_passenger_rows()

    def _cap_passenger_rows(self):
        for row in self.passengers:  # ทุกแถวมีช่องกว้างเท่าแถวที่ 1
            cap_length_to_paper(row.form.name, "p1_name", (self.request_type,))

    def prefill(self, reservation):
        super().prefill(reservation)
        details = reservation.details
        self.flight_arrival_time.data = _parse_hhmm(details.arrival_time)
        self.flight_departure_time.data = _parse_hhmm(details.departure_time)
        self.passengers.process(
            None,
            [{"name": row.name, "phone": row.phone} for row in details.passengers],
        )
        self._cap_passenger_rows()  # process() สร้างแถวใหม่ เพดานจาก __init__ จึงหายไป
        self.eligibility_confirmed.data = True

    def validate_passengers(self, field):
        if not self.filled_passengers():
            raise validators.ValidationError("ต้องระบุผู้โดยสารอย่างน้อย 1 คน")
        for row in self.filled_passengers():
            if not (row.name.data or "").strip() or not (row.phone.data or "").strip():
                raise validators.ValidationError(
                    "ผู้โดยสารแต่ละคนต้องระบุทั้งชื่อและเบอร์โทร"
                )

    def filled_passengers(self):
        return [
            row.form
            for row in self.passengers
            if (row.form.name.data or "").strip() or (row.form.phone.data or "").strip()
        ]

    def reservation_fields(self):
        transfer_label = dict(models.car_reservations.AIRPORT_TRANSFERS)[
            self.transfer.data
        ]
        return {
            **super().reservation_fields(),
            "location": self.AIRPORT,
            "request_reason": f"{transfer_label}ที่{self.AIRPORT}",
            "passenger_number": len(self.filled_passengers()),
        }

    def build_details(self):
        def hhmm(field):
            return field.data.strftime(PICKUP_TIME_FORMAT) if field.data else ""

        return models.car_reservations.AirportDetails(
            transfer=self.transfer.data,
            flight_number=self.flight_number.data,
            flight_date=self.flight_date.data,
            arrival_time=hhmm(self.flight_arrival_time),
            departure_time=hhmm(self.flight_departure_time),
            passengers=[
                models.car_reservations.AirportPassenger(
                    name=(row.name.data or "").strip(), phone=(row.phone.data or "").strip()
                )
                for row in self.filled_passengers()
            ],
            requester_position=self.requester_position.data,
            in_office_of_president=self.in_office_of_president.data,
            cost_responsibilities=(
                self.cost_responsibilities.data
                if self.in_office_of_president.data
                else []
            ),
        )


class WelfareReservationForm(CommonReservationForm):
    """ใบขอใช้รถประเภทสวัสดิการบุคลากร"""

    request_type = "welfare"
    requester_unit = None  # ใช้สังกัด (affiliation) แทน

    employee_type = fields.RadioField(
        "ข้าพเจ้าเป็น",
        choices=models.car_reservations.WELFARE_EMPLOYEE_TYPES,
        validators=[validators.DataRequired()],
    )
    affiliation = fields.StringField(
        "สังกัด",
        render_kw={"placeholder": "เช่น คณะวิทยาศาสตร์"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    vehicle_kind = fields.RadioField(
        "ขอใช้รถ",
        choices=models.car_reservations.WELFARE_VEHICLE_KINDS,
        validators=[validators.DataRequired()],
    )
    event_type = fields.RadioField(
        "เนื่องในงาน",
        choices=models.car_reservations.WELFARE_EVENT_TYPES,
        validators=[validators.Optional()],
    )
    host_name = fields.StringField(
        "ของ",
        render_kw={"placeholder": "ชื่อเจ้าภาพ เช่น นายสมชาย ใจดี"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    house = fields.StringField(
        "สถานที่ไปบ้าน",
        render_kw={"placeholder": "เช่น 12/3 หมู่ 4"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    province = fields.StringField(
        "จังหวัด",
        validators=[validators.DataRequired("กรุณาเลือกจังหวัด"), validators.Length(max=256)],
    )
    district = fields.StringField(
        "อำเภอ",
        validators=[validators.DataRequired("กรุณาเลือกอำเภอ"), validators.Length(max=256)],
    )
    subdistrict = fields.StringField(
        "ตำบล",
        validators=[validators.DataRequired("กรุณาเลือกตำบล"), validators.Length(max=256)],
    )
    direct_relative_confirmed = fields.BooleanField(
        "ขอใช้สำหรับตนเองหรือญาติสายตรงเท่านั้น",
        validators=[
            validators.DataRequired(
                "กรุณายืนยันว่าขอใช้สำหรับตนเองหรือญาติสายตรงเท่านั้น"
            )
        ],
    )

    validate_province = validate_thai_province
    validate_district = validate_thai_district
    validate_subdistrict = validate_thai_subdistrict

    def prefill(self, reservation):
        super().prefill(reservation)
        self.direct_relative_confirmed.data = True

    def reservation_fields(self):
        return {
            **super().reservation_fields(),
            "requester_unit": self.affiliation.data,
            "location": (
                f"บ้านเลขที่ {self.house.data} ต.{self.subdistrict.data} "
                f"อ.{self.district.data} จ.{self.province.data}"
            ),
            "request_reason": (
                f"{self.event_type.data} ของ {self.host_name.data}"
                if self.event_type.data
                else f"งานของ {self.host_name.data}"
            ),
        }

    def build_details(self):
        return models.car_reservations.WelfareDetails(
            employee_type=self.employee_type.data,
            affiliation=self.affiliation.data,
            vehicle_kind=self.vehicle_kind.data,
            event_type=self.event_type.data or None,
            host_name=self.host_name.data,
            house=self.house.data,
            subdistrict=self.subdistrict.data,
            district=self.district.data,
            province=self.province.data,
        )


MAX_PROJECT_FILE_BYTES = 10 * 1024 * 1024
PROJECT_FILE_EXTENSIONS = ["pdf", "doc", "docx", "jpg", "jpeg", "png"]


def validate_project_file_size(form, field):
    upload = field.data
    if not upload:
        return
    upload.stream.seek(0, 2)
    size = upload.stream.tell()
    upload.stream.seek(0)
    if size > MAX_PROJECT_FILE_BYTES:
        raise validators.ValidationError("ไฟล์เอกสารโครงการต้องมีขนาดไม่เกิน 10 MB")


class AbroadReservationForm(CommonReservationForm):
    """บันทึกข้อความขอใช้รถยนต์พร้อมพนักงานขับรถไปปฏิบัติงานต่างประเทศ"""

    request_type = "abroad"
    section = fields.StringField(
        "ส่วนงาน",
        render_kw={"placeholder": "เช่น คณะวิศวกรรมศาสตร์"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    document_number = fields.StringField(
        "ที่",
        render_kw={"placeholder": "เช่น มอ 123/2569"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    vehicle_kind = fields.SelectField(
        "ประเภทรถ",
        choices=models.car_reservations.VEHICLE_KINDS,
        validators=[validators.DataRequired()],
    )
    vehicle_count = fields.IntegerField(
        "จำนวนรถ (คัน)",
        render_kw={"placeholder": "เช่น 1"},
        validators=[validators.InputRequired(), validators.NumberRange(min=1, max=MAX_VEHICLES)],
        widget=widgets.NumberInput(),
    )
    passenger_number = fields.IntegerField(
        "จำนวนผู้โดยสาร",
        render_kw={"placeholder": "เช่น 5"},
        validators=[validators.InputRequired(), validators.NumberRange(min=0, max=MAX_PASSENGERS)],
        widget=widgets.NumberInput(),
    )
    city_state = fields.StringField(
        "เมือง/รัฐ",
        render_kw={"placeholder": "เช่น ปีนัง"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    country = fields.StringField(
        "ประเทศ",
        render_kw={"placeholder": "เช่น มาเลเซีย"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    request_reason = fields.StringField(
        "วัตถุประสงค์การเดินทาง",
        render_kw={"placeholder": "เช่น ประชุมวิชาการ, ศึกษาดูงาน, รับ-ส่งวิทยากร"},
        validators=[validators.DataRequired(), validators.Length(max=516)],
    )
    coordinator_name = fields.StringField(
        "ผู้ประสานงาน",
        render_kw={"placeholder": "ชื่อ-นามสกุลผู้ประสานงาน"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    coordinator_phone = fields.StringField(
        "เบอร์โทรผู้ประสานงาน",
        filters=[strip_phone],
        render_kw=PHONE_RENDER_KW,
        validators=[validators.DataRequired(), validate_phone],
    )
    requester_position = fields.StringField(
        "ตำแหน่งผู้ขอใช้รถ",
        render_kw={"placeholder": "เช่น ผู้อำนวยการกองกายภาพ"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    project_file = FileField(
        "เอกสารโครงการ",
        validators=[
            FileRequired("กรุณาแนบเอกสารโครงการ"),
            FileAllowed(
                PROJECT_FILE_EXTENSIONS,
                "อนุญาตเฉพาะไฟล์ PDF, DOC, DOCX, JPG หรือ PNG",
            ),
            validate_project_file_size,
        ],
    )

    def reservation_fields(self):
        return {
            **super().reservation_fields(),
            "location": f"{self.city_state.data} {self.country.data}",
            "request_reason": self.request_reason.data,
            "passenger_number": self.passenger_number.data,
        }

    def build_details(self):
        return models.car_reservations.AbroadDetails(
            section=self.section.data,
            document_number=self.document_number.data,
            vehicle_kind=self.vehicle_kind.data,
            vehicle_count=self.vehicle_count.data,
            city_state=self.city_state.data,
            country=self.country.data,
            coordinator_name=self.coordinator_name.data,
            coordinator_phone=self.coordinator_phone.data,
            requester_position=self.requester_position.data,
        )

    def allow_existing_attachments(self):
        self.project_file.validators = [
            check
            for check in self.project_file.validators
            if not isinstance(check, FileRequired)
        ]
        # flag ตั้งไว้ตอนสร้าง field ถ้าไม่ล้าง เบราว์เซอร์ยังบังคับให้เลือกไฟล์
        self.project_file.flags.required = False

    def attach_files(self, reservation):
        upload = self.project_file.data
        if not upload:
            return
        if reservation.project_file:
            reservation.project_file.replace(
                upload, filename=upload.filename, content_type=upload.content_type
            )
        else:
            reservation.project_file.put(
                upload, filename=upload.filename, content_type=upload.content_type
            )


FORM_BY_REQUEST_TYPE = {
    "abroad": AbroadReservationForm,
    "welfare": WelfareReservationForm,
    "domestic": DomesticReservationForm,
    "airport": AirportReservationForm,
}


def reservation_form_for(request_type):
    return FORM_BY_REQUEST_TYPE[request_type]()


def set_approver_choices(field, step_label, candidates, selected=None):
    """ตัวเลือกผู้อนุมัติของขั้นหนึ่ง: มีคนเดียวเลือกไว้ให้ หลายคนเริ่มที่ค่าว่างให้เลือกเอง"""
    field.label.text = f"ส่งต่อให้{step_label}"
    field.choices = [(str(candidate.user.id), candidate.label) for candidate in candidates]
    if len(candidates) != 1:
        # hidden: เป็นข้อความในช่องตอนยังไม่เลือก แต่ไม่อยู่ในรายการให้กด
        field.choices.insert(0, ("", f"เลือก{step_label}", {"hidden": True}))
    if not field.data:
        field.data = selected or field.choices[0][0]


class ApproverChangeForm(ThaiFlaskForm):
    """คนที่เลือกไว้ (ขั้นก่อนหน้า) เปลี่ยนผู้อนุมัติของขั้นที่รออยู่"""

    approver = fields.SelectField("ผู้อนุมัติ", choices=[], validate_choice=False)
    # current_step ตอนเปิดหน้า: คำขอที่เดินไปขั้นอื่นแล้วต้องไม่ถูกเปลี่ยนคนผิดขั้น
    step = fields.HiddenField()


class ApprovalDecisionForm(ThaiFlaskForm):
    comment = fields.StringField(
        "ความเห็น",
        render_kw={"placeholder": "ความเห็นเพิ่มเติม (ถ้ามี)"},
        validators=[validators.Optional(), validators.Length(max=516)],
    )
    # ผู้อนุมัติขั้นถัดไป (ขั้นสุดท้ายไม่มี) choices ตั้งตอนสร้างหน้า สิทธิ์ของคนที่เลือกตรวจที่ engine
    next_approver = fields.SelectField("ส่งต่อให้", choices=[], validate_choice=False)
    # ปุ่มลัดในกล่องรออนุมัติส่งมา: view ยอมรับเฉพาะ URL กล่องรออนุมัติของ org เป๊ะ ๆ
    next = fields.HiddenField()
    # current_step ตอนเปิดหน้า: กดซ้ำหรือถือหลาย role จะไม่อนุมัติขั้นถัดไปที่ยังไม่เคยเห็น
    step = fields.HiddenField()


class QuickApprovalForm(ApprovalDecisionForm):
    """อนุมัติจากกล่องรออนุมัติ (modal): ความเห็นเป็น textarea ชื่อ field เดียวกับ ApprovalDecisionForm"""

    comment = fields.TextAreaField(
        "ความเห็น (ไม่บังคับ)",
        render_kw={"placeholder": "ความเห็นเพิ่มเติม (ถ้ามี)"},
        validators=[validators.Optional(), validators.Length(max=516)],
    )


def with_id_suffix(form, suffix):
    """ให้ id ของทุก field ไม่ซ้ำเมื่อวางหลายฟอร์มชนิดเดียวกันในหน้าเดียว (name คงเดิม จึงโพสต์เหมือนเดิม)"""
    for field in form:
        field.id = f"{field.id}-{suffix}"
        field.label.field_id = field.id
    return form


class DispatchDecisionForm(ApprovalDecisionForm):
    """ขั้นผู้จัดรถ: อนุมัติพร้อมระบุรถและพนักงานขับรถ (หนึ่งชุดต่อรถหนึ่งคัน)

    จำนวนชุดที่แสดงเท่ากับจำนวนรถที่ผู้ขอขอ (view เติมช่องให้) จัดน้อยกว่านั้นต้องใส่ reduce_reason
    choices ตั้งจากรถ/พนักงานขับรถของ org ตอนสร้างหน้า ส่วนการตรวจสิทธิ์และเวลาชนกัน
    อยู่ที่ engine จึงปิดการตรวจ choice ของ wtforms
    """

    assignments = fields.FieldList(
        fields.FormField(AssignmentForm), min_entries=0, max_entries=MAX_VEHICLES
    )
    reduce_reason = fields.TextAreaField(
        "เหตุผลที่จัดรถน้อยกว่าที่ขอ",
        validators=[validators.Optional(), validators.Length(max=516)],
    )
    extra_travelers = fields.StringField(
        "ขออนุมัติให้ผู้ร่วมเดินทางไปปฏิบัติงานต่างจังหวัด",
        render_kw={"placeholder": "เช่น นายสมชาย ใจดี, นายสมศักดิ์ รักงาน"},
        description="ตามช่อง (3) ของใบขอใช้รถ เช่น ชื่อพนักงานขับรถ หรือผู้ช่วย คั่นด้วยจุลภาค",
        validators=[
            validators.Optional(),
            validators.Length(
                max=paper_layouts.max_chars("extra_travelers"), message=PAPER_LENGTH_MESSAGE
            ),
        ],
    )


class OvertimeForm(ThaiFlaskForm):
    """ผู้จัดรถสลับสถานะงานนอกเวลา (OT) ของชุดรถหนึ่งชุด"""

    is_overtime = fields.BooleanField("งานนอกเวลา (OT)")


def validate_optional_picture(form, field):
    """รูปรถไม่บังคับ แต่ถ้าแนบมาต้องผ่านกฎเดียวกับรูปโปรไฟล์ (JPEG/PNG จริง ไม่เกิน 2 MB)"""
    if field.data:
        accounts.validate_picture_content(form, field)


class CarForm(ThaiFlaskForm):
    """ฟอร์มเพิ่ม/แก้ไขรถของระบบจองรถ (ที่นั่งบังคับกรอกในฟอร์มนี้ แต่เป็น optional ที่โมเดล
    เพื่อให้รถของระบบยืมรถ DIIS ยังใช้งานได้)"""

    license_plate = fields.StringField(
        "ป้ายทะเบียนรถ",
        render_kw={"placeholder": "เช่น นข 1234 สงขลา"},
        validators=[validators.DataRequired(), validators.Length(max=256)],
    )
    vehicle_type = fields.SelectField(
        "ประเภทรถ",
        choices=models.vehicles.VEHICLE_TYPES,
        validators=[validators.DataRequired()],
    )
    brand = fields.StringField(
        "ยี่ห้อ",
        render_kw={"placeholder": "เช่น Toyota"},
        validators=[validators.Optional(), validators.Length(max=128)],
    )
    car_model = fields.StringField(
        "รุ่น",
        render_kw={"placeholder": "เช่น Commuter"},
        validators=[validators.Optional(), validators.Length(max=128)],
    )
    seat_count = fields.IntegerField(
        "จำนวนที่นั่ง",
        render_kw={"placeholder": "เช่น 12"},
        validators=[validators.InputRequired(), validators.NumberRange(min=1, max=MAX_SEATS)],
        widget=widgets.NumberInput(),
    )
    description = fields.TextAreaField(
        "รายละเอียด/ลักษณะ",
        render_kw={"placeholder": "เช่น สีขาว ติดตราสัญลักษณ์มหาวิทยาลัย"},
        validators=[validators.Optional()],
    )
    status = fields.SelectField(
        "สถานะ",
        choices=models.vehicles.VEHICLE_STATUS,
        default="active",
        validators=[validators.DataRequired()],
    )
    upload_image = FileField(
        "รูปภาพรถ",
        validators=[
            FileAllowed(["jpg", "jpeg", "png"], "อนุญาตเฉพาะไฟล์ภาพ JPEG หรือ PNG"),
            validate_optional_picture,
        ],
    )


class SettingsForm(ThaiFlaskForm):
    """ตั้งค่าของระบบจองรถที่แอดมินองค์กรแก้ได้"""

    car_reservation_contact_phone = fields.StringField(
        "เบอร์โทรศัพท์ติดต่อฝ่ายจองรถ",
        render_kw={"placeholder": "เช่น 074282000"},
        validators=[validators.Optional(), validators.Length(max=32)],
    )
    car_reservation_campus_networks = fields.TextAreaField(
        "ช่วง IP ของมหาวิทยาลัย (หนึ่งช่วงต่อบรรทัด เช่น 10.0.0.0/8)",
        render_kw={"placeholder": "เช่น 10.0.0.0/8"},
        validators=[validators.Optional()],
    )

    def validate_car_reservation_campus_networks(self, field):
        for line in utils.campus_network.split_lines(field.data):
            if utils.campus_network.parse_network(line) is None:
                raise validators.ValidationError(f"ช่วง IP ไม่ถูกต้อง: {line}")


class DriverStatsFilterForm(ThaiFlaskForm):
    """ตัวกรอง dashboard ภาระงาน พขร. (GET จึงไม่มี CSRF) ช่วงวันที่ start_date/end_date
    (ขาด/ผิด/ยาวเกินถูกแทนด้วยเดือนนี้ใน view)

    organization_id ต้องติดไปกับ query ทุกครั้งที่ส่งฟอร์ม; driver choices ตั้งจาก พขร. ของ org ใน view
    """

    class Meta:
        csrf = False

    organization_id = fields.HiddenField()
    start_date = fields.DateField("ตั้งแต่วันที่", validators=[validators.Optional()])
    end_date = fields.DateField("ถึงวันที่", validators=[validators.Optional()])
    # แสดงด้วย renderer.dropdown_select (ค้นหาได้ ส่งฟอร์มเองเมื่อเลือก) ไม่ต้องมี onchange
    driver = fields.SelectField("พนักงานขับรถ", choices=[])
    # ตัวกรองเพิ่มเติมของหน้ารวม (choices ตั้งใน view; ค่าที่ไม่รู้จักถูกมองเป็น "ทั้งหมด")
    vehicle_type = fields.SelectField("ประเภทรถ", choices=[], validators=[validators.Optional()])
    request_type = fields.SelectField("ประเภทงาน", choices=[], validators=[validators.Optional()])
    availability = fields.SelectField("สถานะตอนนี้", choices=[], validators=[validators.Optional()])


class TimelineFilterForm(ThaiFlaskForm):
    """ตัวกรองหน้าตารางรถ (GET จึงไม่มี CSRF) ค่าทั้งหมดอยู่ใน query string

    สร้างจากค่าที่ผ่าน `car_timeline.parse_query` แล้ว (`data=`) ไม่ผูกกับ request.args ตรง ๆ
    ค่าที่ผิดรูปแบบจึงไม่ทำให้ฟอร์มแสดงผลพัง; driver choices ตั้งจาก พขร. ของ org ใน view
    วันเริ่มและจำนวนวัน (start, days) อยู่ในแถบนำทางของหน้า ไม่ใช่ฟอร์มนี้
    """

    class Meta:
        csrf = False

    organization_id = fields.HiddenField()
    vehicle_type = SelectMultipleField(
        "ประเภทรถ", choices=models.vehicles.VEHICLE_TYPES
    )
    q = fields.StringField("ทะเบียน", validators=[validators.Length(max=64)])
    driver = SelectField("พนักงานขับรถ", choices=[])
    status = SelectMultipleField(
        "สถานะ", choices=models.car_reservations.RESERVATION_STATUS_DISPLAY
    )
    # "ว่างช่วง" แยกวัน/เวลาเพื่อใช้ปฏิทิน (date_field) และตัวเลือกเวลา (time_picker) ของระบบ
    free_from_date = fields.DateField(
        "ว่างช่วง (วันที่เริ่มต้น)", validators=[validators.Optional()]
    )
    free_from_time = fields.TimeField(
        "ว่างช่วง (เวลาเริ่มต้น)", format="%H:%M", validators=[validators.Optional()]
    )
    free_to_date = fields.DateField(
        "ว่างช่วง (วันที่สิ้นสุด)", validators=[validators.Optional()]
    )
    free_to_time = fields.TimeField(
        "ว่างช่วง (เวลาสิ้นสุด)", format="%H:%M", validators=[validators.Optional()]
    )


class CarPickerFilterForm(ThaiForm):
    """ค้นหาและกรองรถในตารางเลือกรถ (กรองฝั่งเบราว์เซอร์อย่างเดียว)

    วางอยู่ในฟอร์มจัดรถ จึงผูกกับ form="car-picker-aux" ที่ไม่มีอยู่จริง เพื่อไม่ถูกส่งไปด้วย
    """

    search = fields.SearchField(
        "ค้นหารถจากเลขทะเบียน",
        render_kw={
            "form": "car-picker-aux",
            "data-role": "picker-search",
            "aria-label": "ค้นหารถจากเลขทะเบียน",
            "placeholder": "ค้นหาเลขทะเบียน",
            "autocomplete": "off",
            "maxlength": 64,
        },
    )
    hide_busy = fields.BooleanField(
        "ซ่อนรถที่ไม่ว่าง",
        default=True,
        render_kw={"form": "car-picker-aux", "data-role": "picker-hide-busy"},
    )


class DenyDecisionForm(ThaiFlaskForm):
    comment = fields.TextAreaField(
        "เหตุผลที่ไม่อนุมัติ",
        render_kw={"placeholder": "ระบุเหตุผลให้ผู้ขอทราบ"},
        validators=[validators.DataRequired(), validators.Length(max=516)],
    )
    next = fields.HiddenField()


class CancelRequestForm(ThaiFlaskForm):
    reason = fields.TextAreaField(
        "เหตุผลที่ยกเลิก (ถ้ามี)",
        render_kw={"placeholder": "เช่น เปลี่ยนกำหนดการ"},
        validators=[validators.Optional(), validators.Length(max=516)],
    )


class ReimbursementCancelForm(ThaiFlaskForm):
    reason = fields.TextAreaField(
        "เหตุผลที่ยกเลิกการส่งเบิก",
        render_kw={"placeholder": "ระบุเหตุผลให้การเงินทราบ"},
        validators=[validators.DataRequired(), validators.Length(max=516)],
    )


class CloseConfirmationForm(ThaiFlaskForm):
    """ผู้ขอยืนยันเวลาปิดงานของ พขร.: ถูกต้อง หรือ ไม่ถูกต้อง พร้อมเวลาสิ้นสุดจริง (และหมายเหตุ)"""

    decision = fields.SelectField(
        "คำตอบ",
        choices=[("correct", "ถูกต้อง"), ("incorrect", "ไม่ถูกต้อง")],
        validators=[validators.DataRequired()],
    )
    actual_end_date = fields.DateField(
        "วันสิ้นสุดงานจริง", validators=[validators.Optional()]
    )
    actual_end_time = fields.TimeField(
        "เวลาสิ้นสุดงานจริง", validators=[validators.Optional()]
    )
    note = fields.StringField(
        "หมายเหตุ",
        render_kw={"placeholder": "เช่น กลับถึงมหาวิทยาลัยช้ากว่าที่บันทึกไว้"},
        validators=[validators.Optional(), validators.Length(max=516)],
    )


MAX_MILEAGE_PHOTO_BYTES = 5 * 1024 * 1024


def validate_mileage_photo(form, field):
    """รูปเลขไมล์ต้องเป็นภาพ JPEG/PNG จริง ไม่เกิน 5 MB"""
    upload = field.data
    if not upload:
        return
    content = upload.read(MAX_MILEAGE_PHOTO_BYTES + 1)
    upload.seek(0)
    if len(content) > MAX_MILEAGE_PHOTO_BYTES:
        raise validators.ValidationError("รูปเลขไมล์ต้องมีขนาดไม่เกิน 5 MB")
    try:
        with Image.open(io.BytesIO(content)) as image:
            image.verify()
            image_format = image.format
    except (UnidentifiedImageError, OSError, SyntaxError):
        image_format = None
    if image_format not in ("JPEG", "PNG"):
        raise validators.ValidationError("รูปเลขไมล์ต้องเป็นภาพ JPEG หรือ PNG")


class TripCloseForm(ThaiFlaskForm):
    """พนักงานขับรถปิดงาน: เลข กม. ออก/กลับ น้ำมัน กรณีค่าใช้จ่าย และเป็นเงิน (ท้ายใบขอใช้รถ)"""

    mileage_out = fields.IntegerField(
        "เลข กม. ออก",
        render_kw={"placeholder": "เลขไมล์ตอนออกเดินทาง"},
        validators=[validators.InputRequired(), validators.NumberRange(min=0, max=MAX_MILEAGE)],
        widget=widgets.NumberInput(),
    )
    mileage_in = fields.IntegerField(
        "เลข กม. กลับ",
        render_kw={"placeholder": "เลขไมล์ตอนกลับถึง"},
        validators=[validators.InputRequired(), validators.NumberRange(min=0, max=MAX_MILEAGE)],
        widget=widgets.NumberInput(),
    )
    fuel_liters = fields.DecimalField(
        "น้ำมัน (ลิตร)",
        render_kw={"placeholder": "เช่น 35.50"},
        places=2,
        validators=[validators.Optional(), validators.NumberRange(min=0, max=MAX_FUEL_LITERS)],
        widget=widgets.NumberInput(step="0.01"),
    )
    expense_case = fields.SelectField(
        "กรณีค่าใช้จ่าย",
        choices=models.car_reservations.EXPENSE_CASES,
        validators=[validators.DataRequired()],
    )
    cost_baht = fields.DecimalField(
        "เป็นเงิน (บาท)",
        render_kw={"placeholder": "เช่น 1500.00"},
        places=2,
        validators=[validators.Optional(), validators.NumberRange(min=0, max=MAX_TRIP_COST)],
        widget=widgets.NumberInput(step="0.01"),
    )
    mileage_photo_in = FileField(
        "รูปเลขไมล์ขากลับ",
        validators=[
            FileRequired("กรุณาถ่ายรูปเลขไมล์ขากลับ"),
            validate_mileage_photo,
        ],
    )
