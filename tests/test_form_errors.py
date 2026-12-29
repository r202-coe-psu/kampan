import pytest
from flask_wtf import FlaskForm
from wtforms import StringField
from wtforms.validators import DataRequired

from kampan.utils.form_errors import CSRF_EXPIRED_MESSAGE, first_form_error


class _Form(FlaskForm):
    name = StringField(validators=[DataRequired("กรุณากรอกชื่อ")])


@pytest.fixture
def csrf_form(app):
    app.config["WTF_CSRF_ENABLED"] = True
    try:
        yield
    finally:
        app.config["WTF_CSRF_ENABLED"] = False


def test_csrf_error_becomes_thai_message(app, csrf_form):
    with app.test_request_context("/", method="POST", data={"name": "x", "csrf_token": "bad"}):
        form = _Form()
        assert not form.validate_on_submit()
        assert "csrf_token" in form.errors
        assert first_form_error(form, "default") == CSRF_EXPIRED_MESSAGE


def test_other_error_kept_and_default_used(app):
    with app.test_request_context("/", method="POST", data={"name": ""}):
        form = _Form()
        assert not form.validate_on_submit()
        assert first_form_error(form, "default") == "กรุณากรอกชื่อ"
    with app.test_request_context("/", method="POST", data={"name": "ok"}):
        form = _Form()
        assert form.validate_on_submit()
        assert first_form_error(form, "default") == "default"
