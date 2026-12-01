"""ปุ่ม "อนุมัติไม่ต่ออายุ" ที่หน้ารายการ MA (เฉพาะเจ้าหน้าที่พัสดุ / admin)"""

from kampan import models
from test_ma_structure import _q, client_for, existing_ma, world  # noqa: F401

BUTTON = 'data-action="approve-stop-ma"'


def _list_url(world):
    return f"/procurement/products?usage_status=&renewal_status=&{_q(world.org)}"


def _request(existing_ma, value):
    models.Procurement.objects(id=existing_ma.id).update(set__status="renewal-requested", set__renewal_request=value)


def test_button_only_for_admin_when_responsible_requested_stop(world, client_for, existing_ma):
    list_url = _list_url(world)
    # รอตรวจสอบ: ยังไม่มีคำขอ ไม่มีปุ่ม
    assert BUTTON not in client_for(world.admin).get(list_url).get_data(as_text=True)

    _request(existing_ma, "stop")
    html = client_for(world.admin).get(list_url).get_data(as_text=True)
    assert BUTTON in html and 'id="stop_confirm_modal"' in html
    assert f"/procurement/requisitions/{existing_ma.id}/non-renewal" in html
    for user in (world.responsible, world.creator, world.head):
        assert BUTTON not in client_for(user).get(list_url).get_data(as_text=True)


def test_no_button_when_request_is_renew(world, client_for, existing_ma):
    _request(existing_ma, "renew")
    assert BUTTON not in client_for(world.admin).get(_list_url(world)).get_data(as_text=True)


def test_post_from_list_returns_to_list_and_approves(world, client_for, existing_ma):
    _request(existing_ma, "stop")
    response = client_for(world.admin).post(
        f"/procurement/requisitions/{existing_ma.id}/non-renewal?{_q(world.org)}",
        data={"expected_request": "stop", "return_to": "list"},
    )
    assert response.status_code == 302
    assert "/procurement/products" in response.headers["Location"]
    existing_ma.reload()
    assert existing_ma.status == "disactive"


def test_non_admin_cannot_approve_stop(world, client_for, existing_ma):
    _request(existing_ma, "stop")
    client_for(world.responsible).post(
        f"/procurement/requisitions/{existing_ma.id}/non-renewal?{_q(world.org)}",
        data={"expected_request": "stop", "return_to": "list"},
    )
    existing_ma.reload()
    assert existing_ma.status == "renewal-requested"


def _approve_stop(world, client_for, existing_ma):
    _request(existing_ma, "stop")
    client_for(world.admin).post(
        f"/procurement/requisitions/{existing_ma.id}/non-renewal?{_q(world.org)}",
        data={"expected_request": "stop"},
    )
    existing_ma.reload()
    assert existing_ma.status == "disactive"


def test_approved_non_renewal_locks_editing_for_everyone(world, client_for, existing_ma):
    _approve_stop(world, client_for, existing_ma)
    edit_url = f"/procurement/products/{existing_ma.id}/edit?{_q(world.org)}"
    before = existing_ma.name
    for user in (world.admin, world.responsible, world.creator):
        client = client_for(user)
        response = client.get(edit_url)
        assert response.status_code == 302
        assert f"/procurement/payment/{existing_ma.id}" in response.headers["Location"]
        assert client.post(edit_url, data={"name": "hacked"}).status_code == 302
    existing_ma.reload()
    assert existing_ma.name == before


def test_approved_non_renewal_hides_edit_buttons_in_list(world, client_for, existing_ma):
    list_url = f"/procurement/products?usage_status=&renewal_status=&{_q(world.org)}"
    assert f"/procurement/products/{existing_ma.id}/edit" in client_for(world.admin).get(list_url).get_data(as_text=True)
    _approve_stop(world, client_for, existing_ma)
    html = client_for(world.admin).get(list_url.replace("renewal_status=", "renewal_status=disactive")).get_data(as_text=True)
    assert existing_ma.name in html
    assert f"/procurement/products/{existing_ma.id}/edit" not in html
