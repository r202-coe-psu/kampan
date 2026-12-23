"""ส่งเบิกของระบบจองรถ: ผู้จัดรถส่งใบที่ปิดงานแล้วให้การเงิน การเงินปิดเป็น "เบิกแล้ว" หรือแก้กลับได้"""

import datetime
from unittest.mock import MagicMock, patch

import pytest

from kampan import models, utils
from kampan.utils import notifications
from kampan.web import redis_rq

BASE = "/car_reservation/requests"
reimbursement = utils.car_reservation_reimbursement
flow = utils.car_reservation_flow


@pytest.fixture(autouse=True)
def mail_queue():
    """คิวอีเมล (Redis) เป็นขอบระบบเดียวที่ mock"""
    queue = MagicMock()
    with patch.object(redis_rq.redis_queue, "queue", queue, create=True):
        yield queue


@pytest.fixture
def world(app, create_org, create_user, assign_user_to_org, login_as, create_car):
    class World:
        pass

    w = World()
    w.org = create_org("Reimbursement Org")
    w.org.enabled_modules = ["car_reservation"]
    w.org.save()

    def member(name, *roles, status="active", global_roles=()):
        user = create_user(name, "Person", roles=list(global_roles))
        assign_user_to_org(user, w.org, roles=list(roles), status=status)
        return user

    w.member = member
    w.requester = member("Requester", "staff")
    w.dispatcher = member("Dispatcher", "dispatcher")
    w.finance = member("Finance", "finance")
    w.admin = member("Orgadmin", "admin")
    w.driver = member("Driver", "driver")
    w.car = create_car(w.org, "กก 1234", vehicle_type="เก๋ง")
    w.client = lambda user: login_as(app.test_client(), user)

    def reservation(status="completed", request_type="domestic", org=None, **values):
        closed = datetime.datetime(2026, 11, 20, 16, 10) if status == "completed" else None
        fields = {
            "organization": org or w.org,
            "creator": w.requester,
            "request_type": request_type,
            "location": "กรุงเทพฯ",
            "request_reason": "ประชุม",
            "departure_datetime": datetime.datetime(2026, 11, 20, 8, 30),
            "return_datetime": datetime.datetime(2026, 11, 20, 16, 30),
            "status": status,
            "assignments": [
                models.CarAssignment(car=w.car, driver=w.driver, completed_at=closed)
            ],
            **values,
        }
        return models.CarReservation(**fields).save()

    w.reservation = reservation

    def post(user, app_, action, follow=False, **data):
        return w.client(user).post(
            f"{BASE}/{app_.id}/reimbursement/{action}?organization_id={w.org.id}",
            data=data,
            follow_redirects=follow,
        )

    w.post = post

    def sent(**values):
        app_ = reservation(**values)
        reimbursement.send(app_, w.dispatcher)
        return app_

    w.sent = sent
    return w


def history(app_):
    app_.reload()
    return [log.action for log in app_.audit_logs]


def refused(response):
    """403 ของระบบนี้พาไปหน้า login (acl.unauthorized_callback)"""
    return response.status_code == 403 or (
        response.status_code == 302 and "login" in response.headers["Location"]
    )


# --- ส่งเบิก ---------------------------------------------------------------


def test_dispatcher_sends_a_completed_request_for_reimbursement(world):
    app_ = world.reservation()

    response = world.post(world.dispatcher, app_, "send", follow=True)

    assert "ส่งเบิกเรียบร้อยแล้ว" in response.get_data(as_text=True)
    assert history(app_) == ["reimbursement_sent"]
    assert app_.reimbursement_sent_at is not None
    assert app_.reimbursement_sent_by == world.dispatcher
    assert app_.audit_logs[0].actor == world.dispatcher
    assert app_.audit_logs[0].get_action_display() == "ส่งเบิก"
