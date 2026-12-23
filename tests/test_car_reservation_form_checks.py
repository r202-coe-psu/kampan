"""ตรวจเบอร์โทร (4/9/10 หลัก) และวันเวลากลับในฟอร์มขอใช้รถ: error ต้องขึ้นที่ช่องที่ผิด"""

import datetime

import pytest

from kampan.web.forms import car_reservation as forms

PHONE_ERROR = "กรอกเบอร์ภายใน 4 หลัก เบอร์บ้าน 9 หลัก หรือมือถือ 10 หลัก"
DAY = datetime.date(2027, 1, 20)


def validated(app, form_class, **data):
    with app.test_request_context(method="POST", data=data):
        form = form_class(meta={"csrf": False})
        form.validate()
    return form


@pytest.mark.parametrize(
    "typed, saved",
    [
        ("081-234-5678", "0812345678"),
        (" 081 234 5678 ", "0812345678"),
        ("081–234—5678", "0812345678"),
        ("0 8 1 2 3 4 5 6 7 8", "0812345678"),
        ("1234", "1234"),
        ("074123456", "074123456"),
    ],
)
def test_phone_is_stripped_and_accepted(app, typed, saved):
    form = validated(app, forms.DomesticReservationForm, phone=typed)
    assert form.phone.data == saved
    assert not form.phone.errors


@pytest.mark.parametrize(
    "typed", ["12345", "abc", "12345678", "0" * 11, "0" * 60, "๐๘๑๒๓๔๕๖๗๘", "+6681234567"]
)
def test_phone_in_another_format_is_refused_with_one_message(app, typed):
    form = validated(app, forms.DomesticReservationForm, phone=typed)
    assert form.phone.errors == [PHONE_ERROR]


@pytest.mark.parametrize("typed", ["", "---", "  "])
def test_phone_is_required(app, typed):
    form = validated(app, forms.DomesticReservationForm, phone=typed)
    assert form.phone.errors == ["กรุณากรอกข้อมูล"]


def test_coordinator_phone_follows_the_same_rule(app):
    form = validated(app, forms.AbroadReservationForm, coordinator_phone="12345")
    assert form.coordinator_phone.errors == [PHONE_ERROR]


def test_passenger_phone_error_is_on_its_row_and_blank_rows_are_fine(app):
    form = validated(
        app,
        forms.AirportReservationForm,
        **{"passengers-0-name": "นภา", "passengers-0-phone": "12345"},
    )
    assert form.passengers[0].form.phone.errors == [PHONE_ERROR]
    assert not form.passengers[1].form.phone.errors


def trip(app, form_class, back_day, back_time):
    return validated(
        app,
        form_class,
        departure_date=DAY.isoformat(),
        departure_time="13:00",
        return_date=back_day.isoformat(),
        return_time=back_time,
    )


def test_return_time_before_departure_is_reported_on_the_time_field(app):
    form = trip(app, forms.DomesticReservationForm, DAY, "09:00")
    assert form.return_time.errors == ["เวลากลับต้องไม่ก่อนเวลาออกเดินทาง"]
    assert not form.return_date.errors


def test_return_date_before_departure_is_reported_on_the_date_field(app):
    form = trip(app, forms.DomesticReservationForm, DAY - datetime.timedelta(days=1), "15:00")
    assert form.return_date.errors == ["วันกลับต้องไม่ก่อนวันออกเดินทาง"]
    assert not form.return_time.errors


@pytest.mark.parametrize("days, time", [(0, "13:00"), (0, "15:00"), (1, "09:00")])
def test_return_at_or_after_departure_is_accepted(app, days, time):
    form = trip(app, forms.DomesticReservationForm, DAY + datetime.timedelta(days=days), time)
    assert not form.return_date.errors and not form.return_time.errors


@pytest.mark.parametrize("time", ["09:00", "13:00"])
def test_insert_job_must_end_after_it_starts_on_the_time_field(app, time):
    form = trip(app, forms.InsertJobForm, DAY, time)
    assert form.return_time.errors == ["เวลาสิ้นสุดต้องหลังเวลาเริ่ม"]


def test_missing_times_do_not_crash_the_check(app):
    form = validated(app, forms.DomesticReservationForm, return_date=DAY.isoformat())
    assert not form.return_date.errors
    assert form.return_time.errors == ["กรุณากรอกข้อมูล"]
