"""ตำแหน่งผู้อนุมัติของระบบจองรถเป็น organization role และองค์กรเลือกเปิดใช้ได้ (Organization.enabled_roles)"""

import pathlib

from kampan import models
from kampan.models.organizations import ORGANIZATION_ROLES

ORIGINAL_ROLE_KEYS = [
    "staff",
    "endorser",
    "head",
    "supervisor supplier",
    "admin",
    "driver",
    "director",
    "manager",
]

APPROVAL_ROLES = [
    ("dispatcher", "ผู้จัดรถ"),
    ("vehicle_unit_head", "หัวหน้าหน่วยยานพาหนะ"),
    ("strategy_head", "หัวหน้างานยุทธศาสตร์และบริการกลาง"),
    ("physical_director", "ผู้อำนวยการกองกายภาพและสิ่งแวดล้อม"),
    ("vice_president_hatyai", "รองอธิการบดีวิทยาเขตหาดใหญ่"),
    ("president", "อธิการบดี"),
]

SETUP_CSS = (
    pathlib.Path(__file__).resolve().parent.parent
    / "kampan"
    / "web"
    / "static"
    / "css"
    / "setup.css"
)


def test_six_approval_positions_are_organization_roles():
    for item in APPROVAL_ROLES:
        assert item in ORGANIZATION_ROLES


def test_organization_that_never_set_roles_offers_only_the_original_eight(app, create_org):
    org = create_org("Plain Org")

    assert org.enabled_roles is None
    assert [key for key, _ in org.available_roles()] == ORIGINAL_ROLE_KEYS


def test_organization_with_enabled_roles_offers_exactly_those_with_labels(app, create_org):
    org = create_org("Reservation Org")
    org.enabled_roles = ["admin", "dispatcher"]
    org.save()
    org.reload()

    assert org.available_roles() == [
        ("admin", "ผู้ดูแล/เจ้าหน้าที่พัสดุ"),
        ("dispatcher", "ผู้จัดรถ"),
    ]


def test_every_approval_role_has_a_badge_color():
    css = SETUP_CSS.read_text()

    for key, _ in APPROVAL_ROLES:
        assert f".role-{key} " in css


def test_finance_officer_is_a_role_the_organization_has_to_enable(app, create_org):
    assert ("finance", "เจ้าหน้าที่การเงิน") in ORGANIZATION_ROLES
    org = create_org("Finance Role Org")
    assert "finance" not in dict(org.available_roles())

    org.enabled_roles = ["admin", "finance"]
    org.save()
    org.reload()

    assert ("finance", "เจ้าหน้าที่การเงิน") in org.available_roles()


def test_an_admin_gives_finance_together_with_another_role_only_when_it_is_enabled(
    app, create_org, create_user, assign_user_to_org, login_as
):
    org = create_org("Finance Role Org")
    admin = create_user("Admin", "Role")
    assign_user_to_org(admin, org, roles=["admin"])
    member = assign_user_to_org(create_user("Money", "Person"), org, roles=["staff"])
    url = f"/organizations/{org.id}/members/{member.id}/edit_roles"
    data = {
        "first_name": "Money",
        "last_name": "Person",
        "email": "money@test.com",
        "roles": ["dispatcher", "driver", "finance"],
    }
    client = login_as(app.test_client(), admin)

    client.post(url, data={**data, "roles": ["staff", "finance"]})
    member.reload()
    assert member.roles == ["staff"]

    org.enabled_roles = ["admin", "staff", "driver", "finance"]
    org.save()
    response = client.post(url, data={**data, "roles": ["driver", "finance"]})

    assert response.status_code == 302
    member.reload()
    assert sorted(member.roles) == ["driver", "finance"]


def test_finance_officer_is_not_in_the_approval_chain(app, create_org, create_user, assign_user_to_org):
    from kampan.utils import car_reservation_flow

    org = create_org("Finance Role Org")
    user = create_user("Money", "Person")
    assign_user_to_org(user, org, roles=["finance"])

    assert not car_reservation_flow.is_approver(org, user)


def test_finance_officer_has_a_badge_color():
    assert ".role-finance " in SETUP_CSS.read_text()
