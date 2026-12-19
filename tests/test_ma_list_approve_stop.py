"""ไม่ต่ออายุ: ผู้รับผิดชอบเปลี่ยนสถานะเองได้ทันที (ไม่ต้องให้เจ้าหน้าที่พัสดุยืนยัน) จนกว่า MA จะหมดอายุ · MA ที่ไม่ต่ออายุแล้วแก้ข้อมูลไม่ได้"""

import datetime

from kampan import models
from test_ma_structure import _q, client_for, existing_ma, world  # noqa: F401


def _stop(client, existing_ma, world):
    return client.post(
        f"/procurement/requisitions/{existing_ma.id}/renewal-request?{_q(world.org)}", data={"request": "stop", "stop_reason": "[TEST] เหตุผล"}
    )


def _list_url(world):
    return f"/procurement/products?usage_status=&renewal_status=&{_q(world.org)}"


def test_no_admin_approve_stop_button_or_route(world, client_for, existing_ma):
    models.Procurement.objects(id=existing_ma.id).update(set__status="renewal-requested", set__renewal_request="stop")
    html = client_for(world.admin).get(_list_url(world)).get_data(as_text=True)
    assert "approve-stop-ma" not in html and 'id="stop_confirm_modal"' not in html

    response = client_for(world.admin).post(
        f"/procurement/requisitions/{existing_ma.id}/non-renewal?{_q(world.org)}", data={"expected_request": "stop"}
    )
    assert response.status_code in (404, 405)


def test_responsible_stop_then_edit_is_locked_for_everyone(world, client_for, existing_ma):
    _stop(client_for(world.responsible), existing_ma, world)
    existing_ma.reload()
    assert existing_ma.status == "disactive"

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


def test_stopped_ma_hides_edit_buttons_in_list(world, client_for, existing_ma):
    assert f"/procurement/products/{existing_ma.id}/edit" in client_for(world.admin).get(_list_url(world)).get_data(as_text=True)
    _stop(client_for(world.responsible), existing_ma, world)

    html = client_for(world.admin).get(_list_url(world).replace("renewal_status=", "renewal_status=disactive")).get_data(as_text=True)

    assert existing_ma.name in html
    assert f"/procurement/products/{existing_ma.id}/edit" not in html


def test_responsible_can_revert_a_stop_before_expiry_and_not_after(world, client_for, existing_ma):
    client = client_for(world.responsible)
    _stop(client, existing_ma, world)
    client.post(f"/procurement/requisitions/{existing_ma.id}/renewal-request?{_q(world.org)}", data={"request": "renew"})
    existing_ma.reload()
    assert (existing_ma.status, existing_ma.renewal_request) == ("renewal-requested", "renew")

    # หมดอายุแล้ว: เปลี่ยนสถานะไม่ได้ทั้งสองทาง
    past = datetime.datetime.now() - datetime.timedelta(days=5)
    models.ProcurementItem.objects(procurement=existing_ma).update(set__end_date=past)
    _stop(client, existing_ma, world)
    existing_ma.reload()
    assert existing_ma.status == "renewal-requested"
