import datetime
import os

import pytest
import mongoengine as me
import mongomock
from flask import Flask
from mongomock import gridfs as mongomock_gridfs

from kampan import models
from kampan.web import acl, oauth2, redis_rq, views


# ImageField เก็บไฟล์ผ่าน GridFS ซึ่งไม่รู้จัก mongomock เอง ต้องเปิด integration ก่อน
mongomock_gridfs.enable_gridfs_integration()


@pytest.fixture(scope="session")
def app():
    template_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../kampan/web/templates"))
    static_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../kampan/web/static"))

    flask_app = Flask("kampan.web", template_folder=template_dir, static_folder=static_dir)
    flask_app.config["SECRET_KEY"] = "test-secret-key"
    flask_app.config["TESTING"] = True
    flask_app.config["WTF_CSRF_ENABLED"] = False
    # หน้าอัปโหลดไฟล์ปิดเป็นค่าตั้งต้น เทสต์ของหน้านี้จึงเปิดไว้ · เทสต์ที่ตรวจตอนปิดใช้ monkeypatch เอง
    flask_app.config["PROCUREMENT_UPLOAD_FILES_ENABLED"] = True
    # คู่มือเก่าซ่อนเป็นค่าตั้งต้น เทสต์คู่มือเก่าจึงเปิดไว้ · เทสต์คู่มือใหม่ปิดด้วย monkeypatch
    flask_app.config["PROCUREMENT_LEGACY_MANUAL_ENABLED"] = True
    flask_app.config["MONGODB_SETTINGS"] = {
        "db": "kampan_test_db",
        "mongo_client_class": mongomock.MongoClient,
    }

    # Initialize extensions
    models.init_db(flask_app)
    acl.init_acl(flask_app)
    views.register_blueprint(flask_app)

    return flask_app


@pytest.fixture(autouse=True)
def clean_db():
    """Clean all collections before each test."""
    yield
    try:
        db = me.connection.get_db()
        for collection in db.list_collection_names():
            if not collection.startswith("system."):
                db.drop_collection(collection)
    except Exception:
        pass


@pytest.fixture(autouse=True)
def assignment_emails(monkeypatch):
    """ไม่ส่ง / ไม่ enqueue อีเมลแจ้งมอบหมาย MA จริงในเทสต์ (เก็บ log ที่ถูกใส่คิวไว้ให้เทสต์ตรวจ)"""
    from kampan.utils import ma_assignments

    # clean_db ลบ collection (และ unique index ของ dedupe_key) ทุกเทสต์ จึงสร้าง index ใหม่ให้
    models.ReminderLog.ensure_indexes()
    queued = []
    monkeypatch.setattr(ma_assignments, "enqueue_email_job", lambda log, settings: queued.append(log))
    return queued


@pytest.fixture
def create_org():
    def _create_org(name="Test Org", status="active"):
        org = models.Organization(name=name, status=status)
        org.save()
        return org
    return _create_org


@pytest.fixture
def create_user():
    def _create_user(first_name="Test", last_name="User", roles=None):
        user = models.User(
            first_name=first_name,
            last_name=last_name,
            email=f"{first_name.lower()}@test.com",
            username=f"{first_name.lower()}_{last_name.lower()}",
            roles=roles or [],
        )
        user.save()
        return user
    return _create_user


@pytest.fixture
def assign_user_to_org():
    def _assign(user, org, roles=None, status="active", added_by=None):
        admin_ref = added_by or user
        org_user_role = models.OrganizationUserRole(
            user=user,
            organization=org,
            roles=roles or ["staff"],
            status=status,
            added_by=admin_ref,
            last_modifier=admin_ref,
        )
        org_user_role.save()
        return org_user_role
    return _assign


@pytest.fixture
def login_as(app):
    """เปิด test client แล้วผูก session ให้เป็นผู้ใช้ที่ระบุ"""

    def _login_as(client, user):
        with client.session_transaction() as sess:
            sess["_user_id"] = str(user.id)
            sess["_fresh"] = True
        return client

    return _login_as


@pytest.fixture
def create_car():
    def _create_car(organization, license_plate="กก 1111", status="active", vehicle_type=None):
        car = models.vehicles.Car(
            license_plate=license_plate,
            organization=organization,
            status=status,
            vehicle_type=vehicle_type,
        )
        car.save()
        return car

    return _create_car


@pytest.fixture
def create_car_application():
    def _create_car_application(
        organization,
        car,
        location="สนามบินหาดใหญ่",
        status="active",
        departure_datetime=None,
        travel_type="one way",
    ):
        application = models.vehicle_applications.CarApplication(
            organization=organization,
            car=car,
            location=location,
            status=status,
            travel_type=travel_type,
            using_type="general",
            request_reason="ไปราชการ",
            departure_datetime=departure_datetime or datetime.datetime(2026, 1, 15, 8, 0),
            return_datetime=departure_datetime or datetime.datetime(2026, 1, 15, 17, 0),
        )
        application.save()
        return application

    return _create_car_application


@pytest.fixture
def create_car_reservation():
    """เที่ยวรถของระบบจองรถ (CarReservation) ที่ผูกรถแล้ว ใช้เป็นเที่ยวของแบบประเมิน"""

    def _create_car_reservation(
        organization,
        car=None,
        location="สนามบินหาดใหญ่",
        status="active",
        departure_datetime=None,
        driver=None,
        assignments=None,
    ):
        """car/driver สร้างชุดเดียว (ไม่ระบุทั้งคู่และไม่มี assignments = ยังไม่จัดรถ) หรือส่ง assignments เอง"""
        departure = departure_datetime or datetime.datetime(2026, 1, 15, 8, 0)
        if assignments is None:
            assignments = (
                [models.CarAssignment(car=car, driver=driver)]
                if car is not None or driver is not None
                else []
            )
        reservation = models.CarReservation(
            organization=organization,
            assignments=list(assignments),
            location=location,
            status=status,
            request_type="domestic",
            request_reason="ไปราชการ",
            departure_datetime=departure,
            return_datetime=departure + datetime.timedelta(hours=9),
        )
        reservation.save()
        return reservation

    return _create_car_reservation


@pytest.fixture
def make_question():
    """สร้าง QuestionTemplate แบบสั้น ๆ สำหรับประกอบแบบประเมินในเทสต์"""

    def _make_question(question_type="score", question_text=None, choice_list=None, is_required=False):
        return models.QuestionTemplate(
            question_text=question_text or f"คำถาม {question_type}",
            question_type=question_type,
            choice_list=choice_list or [],
            is_required=is_required,
        )

    return _make_question


@pytest.fixture
def create_feedback_template():
    def _create_feedback_template(organization, cars, name="แบบประเมินรถ", questions=None, description=""):
        template = models.CarFeedbackTemplate(
            name=name,
            organization=organization,
            cars=list(cars),
            description=description,
            questions=list(questions or []),
        )
        template.save()
        return template

    return _create_feedback_template


@pytest.fixture
def create_feedback_response():
    def _create_feedback_response(
        template, car, answers=None, car_application=None, car_reservation=None, created_date=None
    ):
        response = models.CarFeedbackResponse(
            feedback_template=template,
            organization=template.organization,
            car=car,
            car_application=car_application,
            car_reservation=car_reservation,
            answers=list(answers or []),
            created_date=created_date or datetime.datetime(2026, 2, 1, 10, 0),
        )
        response.save()
        return response

    return _create_feedback_response


@pytest.fixture
def make_answer():
    def _make_answer(question, score=None, text=None, boolean=None, choices=None):
        return models.Answer(
            question_id=question.question_id,
            answer_score=score,
            answer_text=text,
            answer_boolean=boolean,
            answer_choices=list(choices or []),
        )

    return _make_answer


@pytest.fixture
def create_ma():
    """สร้าง MA รูปแบบหัวสัญญา → รายการย่อย ผ่านทางบันทึกจริง (save_with_items)

    ค่าเริ่มต้นคือรายการย่อย 1 รายการ ยอดเท่ายอด MA และมี 1 งวดครบกำหนดในอีก 30 วัน
    """
    from decimal import Decimal

    def _create_ma(
        organization,
        user=None,
        name="MA contract",
        status="review",
        responsible=None,
        total_amount="1000.00",
        items=None,
        psu_disbursement_number="PSU-0001",
        company="Vendor Co.",
        days_to_end=None,
    ):
        now = datetime.datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
        if items is None:
            items = [
                models.ProcurementItem(
                    name=name,
                    category="software",
                    amount=Decimal(total_amount),
                    start_date=now - datetime.timedelta(days=335),
                    end_date=now + datetime.timedelta(days=days_to_end or (200 if status in ("active", "review") else 30)),
                    responsible_by=list(responsible or []),
                    installment_mode=True,
                    installments=[
                        models.Installment(
                            due_date=now + datetime.timedelta(days=days_to_end or (200 if status in ("active", "review") else 30))
                        )
                    ],
                    created_by=user,
                    last_updated_by=user,
                )
            ]
        procurement = models.Procurement(
            psu_disbursement_number=psu_disbursement_number,
            name=name,
            company=company,
            organization=organization,
            status=status,
            total_amount=Decimal(total_amount),
            created_by=user,
            last_updated_by=user,
        )
        procurement.save_with_items(items)
        return procurement

    return _create_ma


@pytest.fixture
def assignments_revealed(monkeypatch):
    """ผู้ขอเห็นรถ/พขร. ทันที สำหรับเทสต์ที่ใช้วันเดินทางไกลในอนาคตแต่ไม่ได้ทดสอบการซ่อนผลการจัดรถ

    การซ่อนจนเหลือ 3 วันทำการทดสอบที่ test_car_reservation_assignment_reveal.py
    """
    from kampan.utils import car_reservation_flow

    monkeypatch.setattr(
        car_reservation_flow, "assignment_hidden_from_requester", lambda app, today=None: False
    )


@pytest.fixture
def progress_revealed(monkeypatch):
    """ผู้ขอเห็นสถานะของคำขอที่ยังดำเนินการอยู่ทันที สำหรับเทสต์ที่ใช้วันเดินทางไกลในอนาคตแต่ไม่ได้ทดสอบการซ่อนความคืบหน้า

    การซ่อนจนเหลือ 3 วันทำการทดสอบที่ test_car_reservation_progress_reveal.py
    """
    from kampan.utils import car_reservation_flow

    monkeypatch.setattr(car_reservation_flow, "HIDDEN_PROGRESS_STATUSES", ())
