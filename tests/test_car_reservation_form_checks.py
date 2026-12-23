"""ตรวจเบอร์โทร (4/9/10 หลัก) ในฟอร์มขอใช้รถ: error ต้องขึ้นที่ช่องที่ผิด"""

import pytest

from kampan.web.forms import car_reservation as forms

PHONE_ERROR = "กรอกเบอร์ภายใน 4 หลัก เบอร์บ้าน 9 หลัก หรือมือถือ 10 หลัก"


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
