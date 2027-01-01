import datetime
import re
from types import SimpleNamespace

import pytest
from flask import url_for

from kampan import models
from kampan.models.email_templates import (
    EMAIL_SYSTEMS,
    EMAIL_TEMPLATE_VARIABLES,
    EMAIL_TYPE,
    EMAIL_TYPE_INFO,
)
from kampan.utils import car_reservation_email, email_utils


def _person(name):
    return SimpleNamespace(get_name=lambda: name, email=f"{name}@test.com")


def _documented(email_type):
    return {name for name, _ in EMAIL_TEMPLATE_VARIABLES[email_type]}


NOW = datetime.datetime(2026, 11, 2, 9, 30)
ORGANIZATION = SimpleNamespace(name="Org")
DIVISION = SimpleNamespace(name="Div", description="desc", organization=ORGANIZATION)


def test_every_email_type_documents_its_variables():
    assert set(EMAIL_TEMPLATE_VARIABLES) == {value for value, _ in EMAIL_TYPE}


def test_every_email_type_belongs_to_a_known_system():
    assert set(EMAIL_TYPE_INFO) == {value for value, _ in EMAIL_TYPE}
    systems = {value for value, _ in EMAIL_SYSTEMS}
    for info in EMAIL_TYPE_INFO.values():
        assert info["system"] in systems
        assert info["recipient"] and info["trigger"]


@pytest.mark.parametrize(
    "email_type", ["to endorser", "to supervisor supplier", "to admin"]
)
def test_order_variables_match_what_is_sent(email_type):
    order = SimpleNamespace(
        created_by=_person("creator"),
        updated_date=NOW,
        sent_item_date=NOW,
        description="objective",
    )
    sent = email_utils.get_endorser_text_format(
        DIVISION, _person("sender"), _person("endorser"), order, "http://x"
    )
    assert _documented(email_type) == set(sent)


def test_staff_variables_are_sent_without_approval_link():
    order = SimpleNamespace(
        created_by=_person("creator"), updated_date=NOW, sent_item_date=None, description=""
    )
    sent = email_utils.get_endorser_text_format(
        DIVISION, _person("sender"), _person("endorser"), order, ""
    )
    assert _documented("to staff") == set(sent) - {"endorsement_url"}


def test_lost_break_variables_match_what_is_sent():
    lost_break_item = SimpleNamespace(
        created_date=NOW,
        user=_person("reporter"),
        description="broken",
        item=SimpleNamespace(name="Pen"),
        quantity=2,
    )
    sent = email_utils.get_send_email_lost_break_text_format(
        ORGANIZATION, _person("sender"), _person("endorser"), lost_break_item, "http://x"
    )
    assert _documented("lost_break") == set(sent)


def test_car_application_variables_match_what_is_sent():
    car_application = SimpleNamespace(
        creator=_person("driver"),
        departure_datetime=NOW,
        request_reason="trip",
        car=SimpleNamespace(license_plate="กข 1234"),
    )
    sent = email_utils.get_car_application_text_format(
        DIVISION, _person("sender"), _person("endorser"), car_application, "http://x"
    )
    assert _documented("car_application") == set(sent)


@pytest.fixture
def email_setup(app, create_org, create_user, assign_user_to_org):
    org = create_org("Mail Org")
    other_org = create_org("Other Org")
    admin = create_user("Mailadmin", "Org")
    assign_user_to_org(admin, org, roles=["admin"])
    template = models.EmailTemplate(
        name="แจ้งผู้อนุมัติ",
        subject="ขออนุมัติ {{ order_creator }}",
        body="เรียน {{ endorser_name }}\nกรุณาอนุมัติ",
        type="lost_break",
        organization=org,
    ).save()
    foreign = models.EmailTemplate(
        name="ของอีกองค์กร", subject="s", body="b", organization=other_org
    ).save()
    return SimpleNamespace(org=org, admin=admin, template=template, foreign=foreign)


def _get(app, client, endpoint, **values):
    with app.test_request_context():
        url = url_for(endpoint, **values)
    return client.get(url)


def test_index_uses_icon_actions_with_tooltips(app, login_as, email_setup):
    s = email_setup
    with app.test_client() as client:
        login_as(client, s.admin)
        html = _get(app, client, "email_templates.index", organization_id=str(s.org.id)).get_data(as_text=True)

    tbody = html[html.index("<tbody>"):html.index("</tbody>")]
    for label in ("ดูรายละเอียด", "แก้ไข", "ลบ"):
        assert f'data-tip="{label}"' in tbody
    assert "ของอีกองค์กร" not in tbody
    # modal ต้องอยู่นอกตาราง ไม่งั้นรับ whitespace-nowrap ของคอลัมน์จัดการแล้วข้อความล้นกล่อง
    assert "<dialog" not in tbody
    assert 'class="toggle toggle-success toggle-sm"' in tbody
    assert "ph-star" not in html


def test_detail_shows_variables_of_its_type(app, login_as, email_setup):
    s = email_setup
    with app.test_client() as client:
        login_as(client, s.admin)
        html = _get(
            app, client, "email_templates.detail",
            organization_id=str(s.org.id), email_template_id=str(s.template.id),
        ).get_data(as_text=True)

    visible = re.search(r'data-email-type="lost_break" class="mt-4 "', html)
    assert visible, "panel ของประเภท lost_break ต้องไม่ถูกซ่อน"
    assert 'data-email-type="car_application" class="mt-4 hidden"' in html
    assert "{{ lost_break_item_name }}" in html
    assert "{{ user_name }}" not in html
    assert "เรียน {{ endorser_name }}" in html


def test_cannot_open_or_delete_another_organizations_template(app, login_as, email_setup):
    s = email_setup
    with app.test_client() as client:
        login_as(client, s.admin)
        detail = _get(
            app, client, "email_templates.detail",
            organization_id=str(s.org.id), email_template_id=str(s.foreign.id),
        )
        with app.test_request_context():
            delete_url = url_for(
                "email_templates.delete_email_template",
                organization_id=str(s.org.id), email_template_id=str(s.foreign.id),
            )
        deleted = client.post(delete_url)

    assert detail.status_code == 404
    assert deleted.status_code == 404
    assert models.EmailTemplate.objects(id=s.foreign.id).count() == 1


def test_car_application_result_variables_match_what_is_sent():
    car_application = SimpleNamespace(
        creator=_person("requester"),
        status="denied by admin",
        denied_reason="รถไม่ว่าง",
        departure_datetime=NOW,
        return_datetime=NOW,
        location="หาดใหญ่",
        request_reason="trip",
        car=None,
        driver=None,
    )
    sent = email_utils.get_car_application_result_text_format(
        DIVISION, _person("admin"), car_application, "http://x"
    )
    assert _documented("car_application_result") == set(sent)
    assert sent["status_label"] == "ปฏิเสธ"
    assert sent["denied_reason"] == "รถไม่ว่าง"


def test_index_filters_templates_by_system(app, login_as, email_setup):
    s = email_setup
    models.EmailTemplate(
        name="แจ้งผลยืมรถ", subject="s", body="b",
        type="car_application_result", organization=s.org,
    ).save()
    with app.test_client() as client:
        login_as(client, s.admin)
        all_html = _get(app, client, "email_templates.index", organization_id=str(s.org.id)).get_data(as_text=True)
        car_html = _get(
            app, client, "email_templates.index",
            organization_id=str(s.org.id), system="vehicle_lending",
        ).get_data(as_text=True)
        bogus_html = _get(
            app, client, "email_templates.index",
            organization_id=str(s.org.id), system="nope",
        ).get_data(as_text=True)

    def tbody(html):
        return html[html.index("<tbody>"):html.index("</tbody>")]

    assert "แจ้งผู้อนุมัติ" in tbody(all_html) and "แจ้งผลยืมรถ" in tbody(all_html)
    assert "ระบบพัสดุ" in tbody(all_html) and "ระบบยืมรถ" in tbody(all_html)
    assert "แจ้งผลยืมรถ" in tbody(car_html)
    assert "แจ้งผู้อนุมัติ" not in tbody(car_html)
    assert "แจ้งผู้อนุมัติ" in tbody(bogus_html)


def test_create_form_groups_types_by_system(app, login_as, email_setup):
    s = email_setup
    with app.test_client() as client:
        login_as(client, s.admin)
        html = _get(app, client, "email_templates.create_or_edit", organization_id=str(s.org.id)).get_data(as_text=True)

    inventory = html.index('<optgroup label="ระบบพัสดุ">')
    vehicle = html.index('<optgroup label="ระบบยืมรถ">')
    assert inventory < html.index('value="to endorser"') < vehicle < html.index('value="car_application"')
    assert "ส่งเมื่อ" in html and EMAIL_TYPE_INFO["to staff"]["recipient"] in html


CAR_RESERVATION_TYPES = [
    "car_reservation_submitted",
    "car_reservation_approved",
    "car_reservation_active",
    "car_reservation_denied",
    "car_reservation_cancel_requested",
    "car_reservation_cancelled",
    "car_reservation_completed",
    "car_reservation_close_disputed",
    "car_reservation_vehicle_count_reduced",
    "car_reservation_time_changed",
    "car_reservation_inserted",
    "car_reservation_reimbursement_sent",
    "car_reservation_reimbursement_completed",
]


def test_create_form_lists_car_reservation_types_in_their_own_group(app, login_as, email_setup):
    s = email_setup
    s.org.update(set__enabled_modules=["inventory", "car", "car_reservation"])
    s.org.reload()
    with app.test_client() as client:
        login_as(client, s.admin)
        html = _get(app, client, "email_templates.create_or_edit", organization_id=str(s.org.id)).get_data(as_text=True)

    group = html.index('<optgroup label="ระบบจองรถ">')
    group_end = html.index("</optgroup>", group)
    for email_type in CAR_RESERVATION_TYPES:
        assert group < html.index(f'value="{email_type}"') < group_end


def test_index_filters_templates_by_car_reservation_system(app, login_as, email_setup):
    s = email_setup
    s.org.update(set__enabled_modules=["inventory", "car", "car_reservation"])
    s.org.reload()
    models.EmailTemplate(
        name="ใบจองรถรอพิจารณา", subject="s", body="b",
        type="car_reservation_submitted", organization=s.org,
    ).save()
    with app.test_client() as client:
        login_as(client, s.admin)
        html = _get(
            app, client, "email_templates.index",
            organization_id=str(s.org.id), system="car_reservation",
        ).get_data(as_text=True)

    tbody = html[html.index("<tbody>"):html.index("</tbody>")]
    assert "ใบจองรถรอพิจารณา" in tbody
    assert "ระบบจองรถ" in tbody
    assert "แจ้งผู้อนุมัติ" not in tbody


def _assignment(car, driver):
    return SimpleNamespace(car=car, driver=driver)


def _reservation(car=None, driver=None, audit_logs=(), status="pending", assignments=None):
    """ไม่ระบุ assignments แต่ระบุ car/driver = ชุดเดียว; ไม่ระบุทั้งคู่ = ยังไม่จัดรถ"""
    if assignments is None:
        assignments = [_assignment(car, driver)] if car or driver else []
    return SimpleNamespace(
        id="abc123",
        organization=SimpleNamespace(id="org1", name="Org"),
        creator=_person("requester"),
        contact_name="",
        contact_email="",
        request_type="domestic",
        location="หาดใหญ่",
        departure_datetime=datetime.datetime(2026, 12, 25, 8, 30),
        return_datetime=datetime.datetime(2026, 12, 26, 17, 0),
        pickup_time="08:00",
        status=status,
        route_snapshot=["supervisor", "dispatcher"],
        current_step=1,
        assignments=assignments,
        cars=[a.car for a in assignments if a.car is not None],
        drivers=[a.driver for a in assignments if a.driver is not None],
        details=None,
        request_reason="ประชุม",
        audit_logs=list(audit_logs),
    )


@pytest.mark.parametrize("email_type", CAR_RESERVATION_TYPES)
def test_car_reservation_variables_match_what_is_sent(email_type):
    sent = car_reservation_email.template_variables(_reservation(), "http://x")
    assert _documented(email_type) == set(sent)


def test_car_reservation_variables_carry_trip_details_as_text():
    reservation = _reservation(
        car=SimpleNamespace(id="car789", license_plate="กก 1234"),
        driver=_person("driver"),
        audit_logs=[SimpleNamespace(action="denied", comment="รถไม่ว่าง")],
        status="denied",
    )
    sent = car_reservation_email.template_variables(reservation, "http://x")
    assert sent["organization_name"] == "Org"
    assert sent["requester_name"] == "requester"
    assert sent["request_type_label"] == "ใบขอใช้รถยนต์ไปปฏิบัติงานภายในประเทศ"
    assert sent["departure"] == "25 ธ.ค. 2569 08:30 น."
    assert sent["return_at"] == "26 ธ.ค. 2569 17:00 น."
    assert sent["status_label"] == "ไม่อนุมัติ"
    assert sent["car_plate"] == "กก 1234"
    assert sent["driver_name"] == "driver"
    assert sent["reason"] == "ประชุม"
    assert sent["comment"] == "รถไม่ว่าง"
    assert sent["request_url"] == "http://x/car_reservation/requests/abc123?organization_id=org1"
    assert (
        sent["feedback_url"]
        == "http://x/car_reservation/cars/car789/feedback?reservation_id=abc123"
    )


def test_car_reservation_feedback_url_is_empty_until_a_car_is_assigned():
    sent = car_reservation_email.template_variables(_reservation(), "http://x")
    assert sent["feedback_url"] == ""


def _car(car_id, plate):
    return SimpleNamespace(id=car_id, license_plate=plate)


def test_car_reservation_variables_join_every_car_and_driver_and_list_a_link_per_car():
    reservation = _reservation(
        assignments=[
            _assignment(_car("car1", "กก 1111"), _person("driver one")),
            _assignment(_car("car2", "ขข 2222"), _person("driver two")),
        ],
        status="active",
    )

    sent = car_reservation_email.template_variables(reservation, "http://x")

    assert sent["car_plate"] == "กก 1111, ขข 2222"
    assert sent["driver_name"] == "driver one, driver two"
    assert sent["assigned_vehicle_count"] == 2
    assert sent["feedback_links"] == [
        {"car_plate": "กก 1111", "url": "http://x/car_reservation/cars/car1/feedback?reservation_id=abc123"},
        {"car_plate": "ขข 2222", "url": "http://x/car_reservation/cars/car2/feedback?reservation_id=abc123"},
    ]
    # feedback_url คือลิงก์ของรถคันแรก (template เดิมที่เขียนไว้ยังใช้ได้)
    assert sent["feedback_url"] == sent["feedback_links"][0]["url"]


def test_car_reservation_variables_report_the_requested_count_from_the_reduction_log():
    reduced = SimpleNamespace(
        action="vehicle_count_reduced",
        comment="รถไม่พอ",
        changes=[SimpleNamespace(field="vehicle_count", old="3", new="2")],
    )
    reservation = _reservation(
        assignments=[
            _assignment(_car("car1", "กก 1111"), _person("driver one")),
            _assignment(_car("car2", "ขข 2222"), _person("driver two")),
        ],
        audit_logs=[reduced],
    )

    sent = car_reservation_email.template_variables(reservation, "http://x")

    assert (sent["requested_vehicle_count"], sent["assigned_vehicle_count"]) == (3, 2)
    assert sent["comment"] == "รถไม่พอ"


def test_org_sees_only_email_systems_of_its_enabled_modules():
    from kampan.models.email_templates import get_email_systems, get_email_types_by_system

    org = models.Organization(enabled_modules=["car_reservation"])
    assert get_email_systems(org) == [("car_reservation", "ระบบจองรถ")]
    assert [system for system, _, _ in get_email_types_by_system(org)] == ["car_reservation"]

    legacy = models.Organization(enabled_modules=None)
    assert "car_reservation" not in dict(get_email_systems(legacy))
    assert {"inventory", "vehicle_lending", "procurement"} <= set(dict(get_email_systems(legacy)))


def test_every_email_system_maps_to_an_org_module():
    from kampan.models.email_templates import EMAIL_SYSTEM_ORG_MODULE

    assert {system for system, _ in EMAIL_SYSTEMS} <= set(EMAIL_SYSTEM_ORG_MODULE)


def test_editing_template_of_disabled_system_keeps_its_type(app, login_as, email_setup):
    s = email_setup
    template = models.EmailTemplate(
        name="แจ้งยืมรถ", subject="s", body="b",
        type="car_application", organization=s.org,
    ).save()
    s.org.update(set__enabled_modules=["inventory"])
    s.org.reload()
    with app.test_client() as client:
        login_as(client, s.admin)
        html = _get(
            app, client, "email_templates.create_or_edit",
            organization_id=str(s.org.id), email_template_id=str(template.id),
        ).get_data(as_text=True)

    assert '<option value="car_application" selected>' in html
    assert '<optgroup label="ระบบยืมรถ">' in html
    assert '<optgroup label="ระบบจองรถ">' not in html


def test_create_rejects_type_of_disabled_system(app, login_as, email_setup):
    s = email_setup
    s.org.update(set__enabled_modules=["inventory"])
    s.org.reload()
    with app.test_client() as client:
        login_as(client, s.admin)
        with app.test_request_context():
            url = url_for("email_templates.create_or_edit", organization_id=str(s.org.id))
        client.post(url, data={
            "name": "แอบสร้าง", "type": "car_application", "subject": "s", "body": "b",
        })

    assert models.EmailTemplate.objects(name="แอบสร้าง").count() == 0


def test_create_defaults_to_first_type_of_an_enabled_system(app, login_as, email_setup):
    s = email_setup
    s.org.update(set__enabled_modules=["car_reservation"])
    s.org.reload()
    with app.test_client() as client:
        login_as(client, s.admin)
        html = _get(app, client, "email_templates.create_or_edit", organization_id=str(s.org.id)).get_data(as_text=True)

    assert '<option value="car_reservation_submitted" selected>' in html
    assert 'data-email-type="car_reservation_submitted" class="mt-4 "' in html


def test_org_without_email_systems_sees_empty_state(app, login_as, email_setup):
    s = email_setup
    s.org.update(set__enabled_modules=["motorcycle"])
    s.org.reload()
    with app.test_client() as client:
        login_as(client, s.admin)
        index = _get(app, client, "email_templates.index", organization_id=str(s.org.id))
        create = _get(app, client, "email_templates.create_or_edit", organization_id=str(s.org.id))

    html = index.get_data(as_text=True)
    assert "ยังไม่ได้เปิดใช้ระบบที่ส่งอีเมล" in html
    assert 'role="tablist"' not in html
    assert create.status_code == 302


def test_index_tells_how_many_templates_belong_to_disabled_systems(app, login_as, email_setup):
    s = email_setup
    models.EmailTemplate(
        name="แจ้งยืมรถ", subject="s", body="b",
        type="car_application", organization=s.org,
    ).save()
    with app.test_client() as client:
        login_as(client, s.admin)
        before = _get(app, client, "email_templates.index", organization_id=str(s.org.id)).get_data(as_text=True)
        s.org.update(set__enabled_modules=["inventory"])
        after = _get(app, client, "email_templates.index", organization_id=str(s.org.id)).get_data(as_text=True)

    assert 'data-role="hidden-templates"' not in before
    notice = after[after.index('data-role="hidden-templates"'):]
    assert "1 รายการ" in notice[:notice.index("</div>")]
    assert "แจ้งยืมรถ" not in after[after.index("<tbody>"):after.index("</tbody>")]


def test_legacy_type_is_not_counted_as_hidden_and_stays_in_all_tab(app, login_as, email_setup):
    s = email_setup
    models.EmailTemplate._get_collection().insert_one({
        "name": "แบบเก่า", "subject": "s", "body": "b",
        "type": "retired_type", "organization": s.org.to_dbref(),
    })
    with app.test_client() as client:
        login_as(client, s.admin)
        html = _get(app, client, "email_templates.index", organization_id=str(s.org.id)).get_data(as_text=True)

    assert 'data-role="hidden-templates"' not in html
    assert "แบบเก่า" in html[html.index("<tbody>"):html.index("</tbody>")]
