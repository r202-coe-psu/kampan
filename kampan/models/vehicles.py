import mongoengine as me
import datetime


VEHICLE_STATUS = [
    ("active", "สามารถใช้งานได้"),
    ("disactive", "ไม่สามารถใช้งานได้"),
]

VEHICLE_TYPES = [
    ("บัส", "รถบัส"),
    ("ตู้", "รถตู้"),
    ("เก๋ง", "รถเก๋ง"),
    ("มินิบัส", "รถมินิบัส"),
]


class BaseVehicle:
    image = me.ImageField()

    license_plate = me.StringField(default="", max_length=256, required=True)
    description = me.StringField(default="")

    status = me.StringField(default="active", choices=VEHICLE_STATUS)
    creator = me.ReferenceField("User", dbref=True)
    updater = me.ReferenceField("User", dbref=True)

    created_date = me.DateTimeField(required=True, default=datetime.datetime.now)
    updated_date = me.DateTimeField(
        required=True, default=datetime.datetime.now, auto_now=True
    )
    organization = me.ReferenceField("Organization", dbref=True, required=True)


class Car(BaseVehicle, me.Document):
    vehicle_type = me.StringField(choices=VEHICLE_TYPES)
    brand = me.StringField(default="", max_length=128)  # ยี่ห้อ เช่น Toyota (ไม่บังคับ)
    car_model = me.StringField(default="", max_length=128)  # รุ่น เช่น Commuter (ไม่บังคับ)
    seat_count = me.IntField(min_value=1)
    last_mileage = me.IntField(min_value=0, required=True, default=0)
    # คนขับประจำ (ไม่บังคับ): ฟอร์มจัดรถใส่ให้ก่อนเมื่อเลือกรถคันนี้ คนเดียวเป็นคนขับประจำได้หลายคัน
    default_driver = me.ReferenceField("User", dbref=True)

    def get_brand_and_model(self):
        """"Toyota Commuter" ไม่กรอกเลยได้ "" """
        return " ".join(part for part in (self.brand, self.car_model) if part)
    meta = {"collection": "cars"}


class CarFeedback(me.Document):
    car = me.ReferenceField("Car", dbref=True, required=True)
    start_date = me.DateTimeField(required=True, default=datetime.datetime.now)
    end_date = me.DateTimeField(required=True, default=datetime.datetime.now)
    driver_politeness_score = me.IntField(min_value=1, max_value=5, required=True)
    driving_safety_score = me.IntField(min_value=1, max_value=5, required=True)
    car_cleanliness_score = me.IntField(min_value=1, max_value=5, required=True)
    overall = me.IntField(min_value=1, max_value=5, required=True)
    comment = me.StringField(default="", max_length=512)

    meta = {"collection": "car_feedbacks"}


class Motorcycle(BaseVehicle, me.Document):
    last_mileage = me.IntField(min_value=0, required=True, default=0)

    meta = {"collection": "motorcycles"}
