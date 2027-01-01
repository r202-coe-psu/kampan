"""ส่งเบิกของระบบจองรถ: ผู้จัดรถส่งใบที่ปิดงานแล้วให้การเงิน การเงินปิดเป็น "เบิกแล้ว" หรือแก้กลับได้"""

import datetime
from unittest.mock import MagicMock, patch

import pytest
from lxml import html as lxml_html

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
        if action == "complete":
            data.setdefault("version", shown_version(app_))
        return w.client(user).post(
            f"{BASE}/{app_.id}/reimbursement/{action}?organization_id={w.org.id}",
            data=data,
            follow_redirects=follow,
        )

    w.post = post

    def sent(filled=True, **values):
        app_ = reservation(**values)
        reimbursement.send(app_, w.dispatcher)
        if filled:
            fill(app_)
        return app_

    w.sent = sent
    return w


def fill(app_):
    """ใบเบิกที่การเงินบันทึกไว้แล้ว (เบิกแล้วต้องมี)"""
    if utils.car_reservation_finance.saved_claim(app_) is None:
        models.CarReservationFinanceDocument(
            organization=app_.organization, reservation=app_, vehicle_cost=100
        ).save()


def shown_version(app_):
    """รุ่นของใบเบิกที่หน้าเบิกแสดงอยู่ตอนนี้"""
    finance = utils.car_reservation_finance
    return finance.version_of(finance.saved_claim(app_))


def complete(app_, user):
    fill(app_)
    reimbursement.complete(app_, user, shown_version(app_))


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


@pytest.mark.parametrize("status", ["pending", "active", "denied", "cancelled"])
def test_a_request_that_is_not_completed_cannot_be_sent(world, status):
    app_ = world.reservation(status=status)

    response = world.post(world.dispatcher, app_, "send", follow=True)

    assert "ต้องปิดงานก่อน" in response.get_data(as_text=True)
    assert history(app_) == []
    assert app_.reimbursement_sent_at is None


@pytest.mark.parametrize("request_type", ["domestic", "airport", "welfare", "abroad"])
@pytest.mark.parametrize("is_insert", [False, True])
def test_every_request_type_and_inserted_job_can_be_sent(world, request_type, is_insert):
    app_ = world.reservation(request_type=request_type, is_insert=is_insert)

    world.post(world.dispatcher, app_, "send")

    assert history(app_) == ["reimbursement_sent"]


@pytest.mark.parametrize(
    "role",
    ["staff", "driver", "finance", "head", "vehicle_unit_head", "strategy_head", "physical_director", "president"],
)
def test_other_roles_cannot_send(world, role):
    app_ = world.reservation()

    response = world.post(world.member("Someone", role), app_, "send")

    assert refused(response)
    assert history(app_) == []


def test_org_admin_and_system_admin_can_send(world, create_user):
    for admin in (world.admin, create_user("Root", "Person", roles=["admin"])):
        app_ = world.reservation()
        world.post(admin, app_, "send")
        assert history(app_) == ["reimbursement_sent"]


# ทุกปุ่ม: สถานะที่ปุ่มนั้นกดได้พอดี การปฏิเสธจึงมาจาก org หรือ CSRF ไม่ใช่สถานะ
READY_FOR = {
    "send": {},
    "cancel": {"reimbursement_sent_at": datetime.datetime(2026, 12, 1, 9, 0)},
    "complete": {"reimbursement_sent_at": datetime.datetime(2026, 12, 1, 9, 0)},
    "reopen": {
        "reimbursement_sent_at": datetime.datetime(2026, 12, 1, 9, 0),
        "reimbursed_at": datetime.datetime(2026, 12, 2, 9, 0),
    },
}


@pytest.mark.parametrize("action", READY_FOR)
def test_a_request_of_another_organization_is_not_found(world, create_org, create_user, action):
    app_ = world.reservation(org=create_org("Other Org"), **READY_FOR[action])

    # admin ของระบบมีสิทธิ์ทุก org: กันได้ด้วยการหาใบใน org ที่ดูอยู่เท่านั้น
    for user in (world.admin, create_user("Root", "Person", roles=["admin"])):
        assert world.post(user, app_, action, reason="x").status_code == 404
    assert history(app_) == []


@pytest.mark.parametrize("action", READY_FOR)
def test_every_action_needs_a_csrf_token(world, app, monkeypatch, action):
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
    app_ = world.reservation(**READY_FOR[action])

    assert world.post(world.admin, app_, action, reason="x").status_code == 400
    assert history(app_) == []


def test_the_second_person_to_send_is_told_it_was_already_handled(world):
    app_ = world.reservation()
    stale = models.CarReservation.objects.get(id=app_.id)

    world.post(world.dispatcher, app_, "send")
    response = world.post(world.admin, app_, "send", follow=True)

    assert flow.ALREADY_HANDLED in response.get_data(as_text=True)
    with pytest.raises(flow.ConcurrentChangeError):
        reimbursement.send(stale, world.admin)
    assert history(app_) == ["reimbursement_sent"]
    assert app_.reimbursement_sent_by == world.dispatcher


def test_sending_keeps_what_someone_else_saved_meanwhile(world):
    app_ = world.reservation()
    app_.assignments[0].completed_at = datetime.datetime.now()
    app_.save()
    stale = models.CarReservation.objects.get(id=app_.id)
    flow.confirm_close(app_, world.requester, app_.assignments[0], correct=True)

    reimbursement.send(stale, world.dispatcher)

    assert history(app_) == ["close_confirmed", "reimbursement_sent"]
    assert app_.assignments[0].close_confirmation == "confirmed"


# --- แจ้งการเงิน -----------------------------------------------------------


def emails(mail_queue):
    """[(event, ผู้รับ)] ของอีเมลที่เข้าคิว"""
    return [
        (call.kwargs["args"][1], call.kwargs["args"][2])
        for call in mail_queue.enqueue.call_args_list
        if call.args[0] is utils.car_reservation_email.send_car_reservation_email
    ]


def notices(world, user):
    """[(event, ข้อความ)] ที่ผู้ใช้เห็นในหน้าแจ้งเตือน"""
    return [(n.event, n.message) for n in notifications.inbox(user, world.org)]


def test_every_active_finance_officer_is_told_in_app_and_by_email(world, mail_queue):
    second = world.member("Second", "staff", "finance")
    former = world.member("Former", "finance", status="disactive")
    app_ = world.reservation()

    world.post(world.dispatcher, app_, "send")

    for officer in (world.finance, second):
        assert notices(world, officer) == [("reimbursement_sent", "กรุงเทพฯ")]
    for other in (former, world.requester, world.driver, world.admin, world.dispatcher):
        assert notices(world, other) == []
    ((event, recipients),) = emails(mail_queue)
    assert event == "reimbursement_sent"
    assert sorted(recipients) == sorted([world.finance.email, second.email])


def test_a_second_send_tells_finance_nothing_new(world, mail_queue):
    app_ = world.reservation()

    world.post(world.dispatcher, app_, "send")
    world.post(world.admin, app_, "send")

    assert len(notices(world, world.finance)) == 1
    assert len(emails(mail_queue)) == 1


def test_the_contact_person_gets_no_reimbursement_email_even_when_the_requester_is_finance(
    world, mail_queue
):
    app_ = world.reservation(creator=world.finance, contact_email="contact@example.com")

    world.post(world.dispatcher, app_, "send")

    assert emails(mail_queue) == [("reimbursement_sent", [world.finance.email])]


def test_sending_works_when_nobody_holds_the_finance_role(world, mail_queue):
    member = models.OrganizationUserRole.objects(user=world.finance).first()
    member.update(set__roles=["staff"])
    app_ = world.reservation()

    world.post(world.dispatcher, app_, "send")

    assert history(app_) == ["reimbursement_sent"]
    assert emails(mail_queue) == []


def sent_mail(app_, recipients, event="reimbursement_sent"):
    """(หัวข้อ, เนื้อหา) ที่ worker ส่งจริงผ่าน SMTP (ขอบระบบ)"""
    with patch.object(utils.car_reservation_email.email_utils, "PSUSMTP") as smtp:
        utils.car_reservation_email.send_car_reservation_email(
            str(app_.id), event, recipients, "https://x.test"
        )
        _, subject, body = smtp.return_value.send_email.call_args.args
    return subject, body


def test_the_email_describes_the_request_and_links_to_it(world):
    app_ = world.sent()

    subject, body = sent_mail(app_, [world.finance.email])

    assert "ส่งเบิก" in subject
    assert "กรุงเทพฯ" in body
    assert f"https://x.test/car_reservation/requests/{app_.id}" in body


def test_an_organization_can_write_its_own_reimbursement_email(world):
    models.EmailTemplate(
        name="ส่งเบิก", type="car_reservation_reimbursement_sent", organization=world.org,
        is_default=True, subject="เบิก {{ destination }}", body="จาก {{ requester_name }}",
    ).save()

    subject, body = sent_mail(world.sent(), [world.finance.email])

    assert subject == "เบิก กรุงเทพฯ"
    assert body.startswith("จาก Requester")


# --- ยกเลิกการส่ง ------------------------------------------------------------


def test_cancelling_a_send_puts_the_request_back_and_tells_finance_why(world, mail_queue):
    app_ = world.sent()

    response = world.post(world.dispatcher, app_, "cancel", follow=True, reason="ส่งผิดใบ")

    assert "ยกเลิกการส่งเบิกแล้ว" in response.get_data(as_text=True)
    assert history(app_) == ["reimbursement_sent", "reimbursement_cancelled"]
    assert app_.reimbursement_sent_at is None and app_.reimbursement_sent_by is None
    log = app_.audit_logs[-1]
    assert (log.actor, log.comment, log.get_action_display()) == (
        world.dispatcher, "ส่งผิดใบ", "ยกเลิกการส่งเบิก",
    )
    ((event, message),) = notices(world, world.finance)
    assert event == "reimbursement_cancelled"
    assert "กรุงเทพฯ" in message and "ส่งผิดใบ" in message
    assert emails(mail_queue) == []


@pytest.mark.parametrize("reason", ["", "   ", "ก" * 517])
def test_cancelling_a_send_needs_a_usable_reason(world, reason):
    app_ = world.sent()

    response = world.post(world.dispatcher, app_, "cancel", follow=True, reason=reason)

    assert "ยกเลิกการส่งเบิกไม่สำเร็จ" in response.get_data(as_text=True)
    assert history(app_) == ["reimbursement_sent"]
    assert app_.reimbursement_sent_at is not None


def test_the_longest_place_and_reason_still_reach_finance(world):
    app_ = world.sent(location="ส" * 516)

    world.post(world.dispatcher, app_, "cancel", reason="ห" * 516)

    ((_, message),) = notices(world, world.finance)
    assert "ส" * 400 in message and message.count("ห") >= 516


def test_a_cancelled_send_can_be_sent_again(world):
    app_ = world.sent()

    world.post(world.admin, app_, "cancel", reason="ส่งผิดใบ")
    world.post(world.dispatcher, app_, "send")

    assert history(app_)[-2:] == ["reimbursement_cancelled", "reimbursement_sent"]
    assert app_.reimbursement_sent_by == world.dispatcher


def test_finance_and_others_cannot_cancel_a_send(world):
    app_ = world.sent()

    for user in (world.finance, world.requester, world.driver):
        assert refused(world.post(user, app_, "cancel", reason="x"))
    assert history(app_) == ["reimbursement_sent"]


def test_cancelling_what_was_not_sent_changes_nothing(world):
    app_ = world.reservation()

    response = world.post(world.dispatcher, app_, "cancel", follow=True, reason="x")

    assert flow.ALREADY_HANDLED in response.get_data(as_text=True)
    assert history(app_) == []
    assert notices(world, world.finance) == []


# --- เบิกแล้ว / แก้กลับ --------------------------------------------------------


def test_finance_marks_a_request_reimbursed_and_only_the_sender_is_told(world, mail_queue):
    app_ = world.sent()

    response = world.post(world.finance, app_, "complete", follow=True)

    assert "บันทึกว่าเบิกแล้ว" in response.get_data(as_text=True)
    assert history(app_) == ["reimbursement_sent", "reimbursement_completed"]
    assert app_.reimbursed_at is not None and app_.reimbursed_by == world.finance
    assert app_.reimbursement_sent_by == world.dispatcher
    assert notices(world, world.dispatcher) == [("reimbursement_completed", "กรุงเทพฯ")]
    for other in (world.requester, world.driver, world.admin, world.finance):
        assert notices(world, other) == []
    assert emails(mail_queue) == [("reimbursement_completed", [world.dispatcher.email])]


def test_the_contact_person_is_not_emailed_when_the_requester_sent_the_claim(world, mail_queue):
    app_ = world.reservation(creator=world.dispatcher, contact_email="contact@example.com")
    reimbursement.send(app_, world.dispatcher)
    fill(app_)

    world.post(world.finance, app_, "complete")

    assert emails(mail_queue) == [("reimbursement_completed", [world.dispatcher.email])]


def test_the_reimbursed_email_describes_the_request_and_can_be_rewritten(world):
    app_ = world.sent()

    subject, body = sent_mail(app_, [world.dispatcher.email], "reimbursement_completed")
    assert "เบิกแล้ว" in subject
    assert "กรุงเทพฯ" in body
    assert f"https://x.test/car_reservation/requests/{app_.id}" in body

    models.EmailTemplate(
        name="เบิกแล้ว", type="car_reservation_reimbursement_completed", organization=world.org,
        is_default=True, subject="จ่ายแล้ว {{ destination }}", body="จาก {{ requester_name }}",
    ).save()
    subject, body = sent_mail(app_.reload(), [world.dispatcher.email], "reimbursement_completed")
    assert subject == "จ่ายแล้ว กรุงเทพฯ"
    assert body.startswith("จาก Requester")


def test_a_reimbursed_request_can_no_longer_be_cancelled_or_sent(world):
    app_ = world.sent()
    world.post(world.finance, app_, "complete")

    for action in ("cancel", "send"):
        response = world.post(world.dispatcher, app_, action, follow=True, reason="x")
        assert flow.ALREADY_HANDLED in response.get_data(as_text=True)

    assert history(app_) == ["reimbursement_sent", "reimbursement_completed"]
    assert app_.reimbursement_sent_at is not None


def test_finance_reopens_a_reimbursed_request_without_telling_anyone(world, mail_queue):
    app_ = world.sent()
    world.post(world.finance, app_, "complete")
    before = len(notices(world, world.dispatcher))
    mail_queue.reset_mock()

    response = world.post(world.finance, app_, "reopen", follow=True)

    assert "แก้กลับเป็นรอเบิกแล้ว" in response.get_data(as_text=True)
    assert history(app_)[-1] == "reimbursement_reopened"
    assert app_.reimbursed_at is None and app_.reimbursed_by is None
    assert app_.reimbursement_sent_at is not None
    assert len(notices(world, world.dispatcher)) == before
    assert emails(mail_queue) == []
    # เบิกแล้วรอบใหม่แจ้งอีกครั้ง
    world.post(world.finance, app_, "complete")
    assert emails(mail_queue) == [("reimbursement_completed", [world.dispatcher.email])]
    world.post(world.finance, app_, "reopen")
    # แก้กลับแล้วผู้จัดรถดึงใบกลับได้อีก
    world.post(world.dispatcher, app_, "cancel", reason="ส่งผิดใบ")
    assert app_.reload().reimbursement_sent_at is None


def test_admins_can_mark_reimbursed_and_reopen(world, create_user):
    for admin in (world.admin, create_user("Root", "Person", roles=["admin"])):
        app_ = world.sent()
        world.post(admin, app_, "complete")
        world.post(admin, app_, "reopen")
        assert history(app_)[1:] == ["reimbursement_completed", "reimbursement_reopened"]


@pytest.mark.parametrize("role", ["dispatcher", "staff", "driver", "head", "president"])
def test_people_without_the_finance_role_cannot_mark_or_reopen(world, role):
    waiting, done = world.sent(), world.sent()
    world.post(world.finance, done, "complete")
    someone = world.member("Someone", role)

    assert refused(world.post(someone, waiting, "complete"))
    assert refused(world.post(someone, done, "reopen"))
    assert history(waiting) == ["reimbursement_sent"]
    assert history(done) == ["reimbursement_sent", "reimbursement_completed"]


def test_marking_twice_or_marking_an_unsent_request_is_already_handled(world):
    done, unsent = world.sent(), world.reservation()
    world.post(world.finance, done, "complete")

    for app_, action in ((done, "complete"), (unsent, "complete"), (unsent, "reopen")):
        response = world.post(world.finance, app_, action, follow=True)
        assert flow.ALREADY_HANDLED in response.get_data(as_text=True)

    assert history(done) == ["reimbursement_sent", "reimbursement_completed"]
    assert history(unsent) == []
    assert len(notices(world, world.dispatcher)) == 1


def claim_page(world, app_, user=None):
    return open_page(world, user or world.finance, f"{app_.id}/finance")


@pytest.mark.parametrize("request_type", ["domestic", "airport", "welfare", "abroad"])
def test_a_request_needs_a_saved_document_before_it_is_reimbursed(world, mail_queue, request_type):
    app_ = world.sent(filled=False, request_type=request_type)
    (button,) = by_role(claim_page(world, app_), "open-complete")
    assert button.get("disabled") is not None
    assert "ต้องบันทึกใบเบิกก่อน" in by_role(claim_page(world, app_), "complete-reason")[0].text_content()

    response = world.post(world.finance, app_, "complete", follow=True)

    assert reimbursement.DOCUMENT_REQUIRED in response.get_data(as_text=True)
    assert history(app_) == ["reimbursement_sent"]
    assert app_.reimbursed_at is None
    assert notices(world, world.dispatcher) == [] and emails(mail_queue) == []

    save_claim(world, app_)
    assert by_role(claim_page(world, app_), "open-complete")[0].get("disabled") is None
    world.post(world.finance, app_, "complete")
    assert history(app_)[-1] == "reimbursement_completed"


def test_a_document_of_another_request_does_not_count(world):
    world.sent()
    app_ = world.sent(filled=False)

    with pytest.raises(flow.FlowError, match=reimbursement.DOCUMENT_REQUIRED):
        reimbursement.complete(app_, world.finance, "")


def test_the_complete_modal_says_who_is_emailed_what_is_saved_and_that_it_locks(world):
    app_ = world.sent(filled=False)
    save_claim(world, app_)

    (dialog,) = claim_page(world, app_).xpath("//dialog[@id='complete-claim']")

    text = dialog.text_content()
    assert "ส่งอีเมล" in text and world.dispatcher.get_name() in text
    assert "แก้ไขไม่ได้" in text
    (total,) = by_role(dialog, "saved-total")
    assert "150 บาท" in total.text_content()


def test_the_complete_modal_does_not_promise_an_email_to_a_sender_without_one(world):
    app_ = world.sent()
    models.User.objects(id=world.dispatcher.id).update(unset__email=1)

    (dialog,) = claim_page(world, app_).xpath("//dialog[@id='complete-claim']")

    assert "ในระบบอย่างเดียว" in dialog.text_content()
    assert "ส่งอีเมล" not in dialog.text_content()


def test_marking_and_reopening_return_to_the_claim_page(world):
    app_ = world.sent()
    client = world.client(world.finance)

    response = submit_modal(client, claim_page(world, app_), "complete-claim")
    assert f"{BASE}/{app_.id}/finance?" in response.headers["Location"]

    page = claim_page(world, app_)
    assert page.xpath("//dialog[@id='complete-claim']") == []
    (form,) = page.xpath("//form[.//*[@data-role='reopen']]")
    response = client.post(form.get("action"), data=dict(form.form_values()))
    assert f"{BASE}/{app_.id}/finance?" in response.headers["Location"]
    assert history(app_)[1:] == ["reimbursement_completed", "reimbursement_reopened"]


# --- ผู้ขอโต้แย้งเวลาปิดงานหลังส่งเบิก ----------------------------------------------


def dispute(world, app_):
    app_.assignments[0].completed_at = datetime.datetime.now()
    app_.save()
    response = world.client(app_.creator).post(
        f"{BASE}/{app_.id}/close_confirmation/{app_.assignments[0].assignment_id}"
        f"?organization_id={world.org.id}",
        data={"decision": "incorrect", "actual_end_date": "2026-11-20", "actual_end_time": "18:00"},
    )
    assert response.status_code == 302
    assert history(app_)[-1] == "close_disputed"


@pytest.mark.parametrize("state, told", [("unsent", False), ("waiting", True), ("done", True)])
def test_finance_is_told_in_app_when_the_closing_time_of_a_sent_request_is_disputed(
    world, mail_queue, state, told
):
    app_ = world.reservation() if state == "unsent" else world.sent()
    if state == "done":
        complete(app_, world.finance)

    dispute(world, app_)

    assert [event for event, _ in notices(world, world.finance)] == ["close_disputed"] * told
    assert "close_disputed" in [event for event, _ in notices(world, world.dispatcher)]
    # อีเมลยังถึงผู้จัดรถอย่างเดียวเหมือนเดิม
    assert emails(mail_queue) == [("close_disputed", [world.dispatcher.email])]


# --- หน้าคำขอรอเบิก ------------------------------------------------------------


def open_page(world, user, path, **params):
    query = "&".join(f"{key}={value}" for key, value in params.items())
    response = world.client(user).get(f"{BASE}/{path}?organization_id={world.org.id}&{query}")
    if refused(response):
        return None
    assert response.status_code == 200
    return lxml_html.fromstring(response.get_data(as_text=True))


def by_role(node, role):
    return node.xpath(f".//*[@data-role='{role}']")


def listed(doc):
    """เรื่องของคำขอในตาราง ตามลำดับที่แสดง (การ์ดมือถือต้องแสดงชุดเดียวกัน)"""
    titles = [node.text_content().strip() for node in doc.xpath("//tr//*[@data-role='request-title']")]
    cards = by_role(doc, "request-card")
    assert [by_role(card, "request-title")[0].text_content().strip() for card in cards] == titles
    return titles


def row_of(doc, app_):
    (row,) = doc.xpath(f"//tr[@data-request='{app_.id}']")
    return row


def sent_on(world, day, reason, **values):
    app_ = world.reservation(request_reason=reason, **values)
    app_.update(
        set__reimbursement_sent_at=datetime.datetime(2026, 12, day, 9, 0),
        set__reimbursement_sent_by=world.dispatcher,
    )
    return app_.reload()


def test_the_finance_queue_lists_waiting_requests_newest_sent_first(world, create_org):
    sent_on(world, 1, "เก่า")
    sent_on(world, 3, "ใหม่")
    done = sent_on(world, 2, "เบิกไปแล้ว")
    complete(done, world.finance)
    world.reservation(request_reason="ยังไม่ส่ง")
    sent_on(world, 4, "ต่างหน่วยงาน", org=create_org("Other Org"))

    assert listed(open_page(world, world.finance, "reimbursements")) == ["ใหม่", "เก่า"]
    assert listed(open_page(world, world.finance, "reimbursements", tab="done")) == ["เบิกไปแล้ว"]
    assert listed(open_page(world, world.finance, "reimbursements", tab="nonsense")) == ["ใหม่", "เก่า"]


def test_only_finance_and_admins_open_the_queue(world, create_user):
    for user in (world.admin, create_user("Root", "Person", roles=["admin"])):
        assert open_page(world, user, "reimbursements") is not None
    for user in (world.dispatcher, world.requester, world.driver, world.member("Boss", "head")):
        assert open_page(world, user, "reimbursements") is None


def save_claim(world, app_):
    """การเงินบันทึกใบเบิกผ่านหน้าเบิก"""
    response = world.client(world.finance).post(
        f"{BASE}/{app_.id}/finance?organization_id={world.org.id}",
        data={"allowance_amount": "150", "action": "save"},
    )
    assert response.status_code == 302


@pytest.mark.parametrize("tab", ["", "done"])
@pytest.mark.parametrize("request_type", ["domestic", "airport"])
def test_each_queue_row_only_leads_to_the_claim_page(world, tab, request_type):
    app_ = sent_on(world, 1, "งาน", request_type=request_type)
    save_claim(world, app_)
    if tab:
        complete(app_, world.finance)
    doc = open_page(world, world.finance, "reimbursements", tab=tab)

    for where in (row_of(doc, app_), by_role(doc, "request-card")[0]):
        links = where.xpath(".//a/@href")
        assert len(links) == 2 and len(set(links)) == 1  # ชื่องานและไอคอนตา
        assert f"{BASE}/{app_.id}/finance?" in links[0]
        assert len(by_role(where, "open-claim")) == 1
        assert where.xpath(".//form | .//button") == []


def test_the_queue_says_which_requests_have_a_saved_document(world):
    empty, filled = sent_on(world, 1, "ว่าง"), sent_on(world, 2, "มียอด")
    save_claim(world, filled)
    doc = open_page(world, world.finance, "reimbursements")

    states = {app_.id: by_role(row_of(doc, app_), "claim-state")[0] for app_ in (empty, filled)}
    assert states[empty.id].text_content().strip() == "ยังไม่กรอก"
    assert states[filled.id].text_content().strip() == "กรอกแล้ว"
    cards = [by_role(card, "claim-state")[0].text_content().strip() for card in by_role(doc, "request-card")]
    assert cards == ["กรอกแล้ว", "ยังไม่กรอก"]


def test_the_queue_looks_up_saved_documents_once_however_many_rows(world, monkeypatch):
    from mongomock.collection import Collection

    for day in range(1, 7):
        save_claim(world, sent_on(world, day, f"งาน {day}"))
    lookups = []
    find = Collection.find
    monkeypatch.setattr(
        Collection, "find", lambda self, *a, **k: lookups.append(self.name) or find(self, *a, **k)
    )

    open_page(world, world.finance, "reimbursements")

    assert lookups.count("car_reservation_finance_documents") == 1


@pytest.mark.parametrize(
    "target", ["https://evil.example/car_reservation/requests/reimbursements", "//evil.example", "/accounts"]
)
def test_an_unknown_return_address_never_leaves_the_module(world, target):
    app_ = world.sent()

    response = world.post(world.finance, app_, "complete", next=target)

    assert "evil" not in response.headers["Location"]
    assert response.headers["Location"].startswith(f"{BASE}/")


def test_the_queue_has_pages_and_an_emptied_last_page_falls_back(world):
    for day in range(1, 32):
        sent_on(world, day, f"งาน {day}")

    first = listed(open_page(world, world.finance, "reimbursements"))
    assert (len(first), first[0]) == (30, "งาน 31")
    assert listed(open_page(world, world.finance, "reimbursements", page=2)) == ["งาน 1"]
    # ใบสุดท้ายของหน้า 2 ถูกกดเบิกแล้ว: กลับมาหน้าเดิมต้องไม่เป็น 404
    complete(
        models.CarReservation.objects.get(request_reason="งาน 1"), world.finance
    )
    assert len(listed(open_page(world, world.finance, "reimbursements", page=2))) == 30


def test_the_menu_badge_counts_what_is_waiting(world):
    sent_on(world, 1, "ก")
    sent_on(world, 2, "ข")
    complete(sent_on(world, 3, "ค"), world.finance)

    doc = open_page(world, world.finance, "reimbursements")

    (badge,) = doc.xpath("//*[@data-testid='reimbursement-count']")
    assert badge.text_content().strip() == "2"


# --- หน้าคำขอทั้งหมด -----------------------------------------------------------


def test_all_jobs_lists_approved_and_completed_requests_newest_first(world, create_org):
    def job(day, reason, **values):
        world.reservation(
            request_reason=reason, created_date=datetime.datetime(2026, 11, day, 8, 0), **values
        )

    job(1, "ปิดแล้วเก่า")
    job(9, "ปิดแล้วใหม่")
    job(5, "อนุมัติแล้ว", status="active")
    for status in ("pending", "denied", "cancelled", "cancel_requested"):
        job(7, status, status=status)
    job(8, "ต่างหน่วยงาน", org=create_org("Other Org"))

    expected = ["ปิดแล้วใหม่", "อนุมัติแล้ว", "ปิดแล้วเก่า"]
    assert listed(open_page(world, world.dispatcher, "all")) == expected
    # พารามิเตอร์สถานะของหน้า "คำขอของฉัน" ต้องไม่เปิดเผยใบนอกขอบเขต
    assert listed(open_page(world, world.dispatcher, "all", status="pending")) == expected


def test_all_jobs_shows_the_type_of_each_request_as_a_coloured_badge(world):
    for request_type in ("domestic", "airport", "welfare", "abroad"):
        world.reservation(request_type=request_type)

    doc = open_page(world, world.dispatcher, "all")

    badges = {
        badge.get("data-request-type"): (badge.text_content(), badge.get("class"))
        for badge in doc.xpath("//table//*[@data-request-type]")
    }
    assert {key: text for key, (text, _) in badges.items()} == {
        "domestic": "ในประเทศ",
        "airport": "รับ-ส่งสนามบิน",
        "welfare": "สวัสดิการ",
        "abroad": "ต่างประเทศ",
    }
    assert all(f"request-type-{key}" in css for key, (_, css) in badges.items())


@pytest.mark.parametrize(
    "sort, selected, expected",
    [
        (None, "newest", ["ค", "ข", "ก"]),
        ("newest", "newest", ["ค", "ข", "ก"]),
        ("departure_desc", "departure_desc", ["ก", "ค", "ข"]),
        ("departure_asc", "departure_asc", ["ข", "ค", "ก"]),
        ("-creator", "newest", ["ค", "ข", "ก"]),
    ],
)
def test_all_jobs_can_be_sorted(world, sort, selected, expected):
    # (วันที่ยื่น, วันออกเดินทาง) เรียงคนละลำดับกัน
    for reason, created, departure in (("ก", 1, 20), ("ข", 2, 10), ("ค", 3, 15)):
        world.reservation(
            request_reason=reason,
            created_date=datetime.datetime(2026, 11, created, 9, 0),
            departure_datetime=datetime.datetime(2026, 11, departure, 8, 0),
        )

    doc = open_page(world, world.dispatcher, "all", **({"sort": sort} if sort else {}))

    assert listed(doc) == expected
    assert doc.xpath("//select[@name='sort']/option[@selected]/@value") == [selected]
    # เห็นวันที่ยื่นในรายการ จะได้รู้ว่าเรียงจากอะไร
    assert "ยื่นเมื่อ 03/11/2026" in doc.text_content()


def test_only_the_dispatcher_and_admins_open_all_jobs(world, create_user):
    for user in (world.admin, create_user("Root", "Person", roles=["admin"])):
        assert open_page(world, user, "all") is not None
    for user in (world.finance, world.requester, world.driver, world.member("Boss", "head")):
        assert open_page(world, user, "all") is None


def test_all_jobs_filters(world):
    world.reservation(request_reason="ยังไม่ปิด", status="active")
    world.reservation(request_reason="ยังไม่ส่ง", location="ภูเก็ต", request_type="airport")
    world.sent(request_reason="รอเบิก", departure_datetime=datetime.datetime(2026, 11, 1, 8, 0))
    done = world.sent(request_reason="เบิกแล้ว")
    complete(done, world.finance)

    def found(**params):
        return sorted(listed(open_page(world, world.dispatcher, "all", **params)))

    assert found(reimbursement="unsent") == ["ยังไม่ส่ง"]
    assert found(reimbursement="waiting") == ["รอเบิก"]
    assert found(reimbursement="done") == ["เบิกแล้ว"]
    assert len(found(reimbursement="nonsense")) == 4
    assert found(request_type="airport") == ["ยังไม่ส่ง"]
    assert found(q="ภูเก็ต") == ["ยังไม่ส่ง"]
    assert found(date_from="2026-11-01", date_to="2026-11-02") == ["รอเบิก"]
    assert found(q="กรุงเทพ", reimbursement="done") == ["เบิกแล้ว"]
    assert found(q="ไม่มีเลย") == []


def test_each_job_shows_what_can_be_done_about_its_reimbursement(world):
    active = world.reservation(status="active")
    unsent = world.reservation()
    waiting = world.sent()
    done = world.sent()
    complete(done, world.finance)
    doc = open_page(world, world.dispatcher, "all")

    def controls(app_):
        roles = ("send-disabled", "open-send", "open-cancel-send")
        return [role for role in roles if by_role(row_of(doc, app_), role)]

    assert controls(active) == ["send-disabled"]
    assert controls(unsent) == ["open-send"]
    assert controls(waiting) == ["open-cancel-send"]
    assert controls(done) == []
    states = {
        app_.id: [node.get("data-state") for node in by_role(row_of(doc, app_), "reimbursement-status")]
        for app_ in (active, unsent, waiting, done)
    }
    assert states == {active.id: [], unsent.id: [], waiting.id: ["waiting"], done.id: ["done"]}


def test_the_disabled_send_button_explains_itself_to_mouse_and_keyboard_users(world):
    app_ = world.reservation(status="active")

    (button,) = by_role(row_of(open_page(world, world.dispatcher, "all"), app_), "send-disabled")

    # aria-disabled ไม่ใช่ disabled: ปุ่มยังรับ focus ได้ tooltip จึงขึ้นตอนใช้คีย์บอร์ด
    assert button.get("aria-disabled") == "true" and button.get("disabled") is None
    assert button.get("type") == "button" and button.get("onclick") is None
    assert button.getparent().get("data-tip") == "ต้องปิดงานก่อน"
    assert "ต้องปิดงานก่อน" in button.get("aria-label")


def submit_modal(client, doc, dialog_id, **data):
    """ส่งฟอร์มใน modal ตามที่เบราว์เซอร์ส่ง"""
    (form,) = doc.xpath(f"//dialog[@id='{dialog_id}']/form[@method='post']")
    return client.post(form.get("action"), data={**dict(form.form_values()), **data})


def test_sending_and_cancelling_from_the_list_return_to_the_same_filtered_page(world):
    app_ = world.reservation(request_reason="งานหนึ่ง")
    client = world.client(world.dispatcher)

    doc = open_page(world, world.dispatcher, "all", q="งานหนึ่ง", request_type="domestic", sort="departure_asc")
    location = submit_modal(client, doc, f"send-{app_.id}").headers["Location"]
    back_page = client.get(location)
    assert back_page.request.path == f"{BASE}/all"
    assert back_page.request.args["q"] == "งานหนึ่ง"
    assert back_page.request.args["request_type"] == "domestic"
    assert back_page.request.args["sort"] == "departure_asc"
    assert history(app_) == ["reimbursement_sent"]

    doc = lxml_html.fromstring(back_page.get_data(as_text=True))
    submit_modal(client, doc, f"cancel-send-{app_.id}", reason="ส่งผิดใบ")
    assert history(app_) == ["reimbursement_sent", "reimbursement_cancelled"]


def warnings_for(world, app_):
    doc = open_page(world, world.dispatcher, "all")
    (dialog,) = doc.xpath(f"//dialog[@id='send-{app_.id}']")
    return " ".join(node.text_content() for node in by_role(dialog, "send-warning"))


@pytest.mark.parametrize("answer, expected", [(None, True), ("disputed", True), ("confirmed", False)])
def test_the_send_modal_warns_about_unsettled_closing_times(world, answer, expected):
    now = datetime.datetime.now()
    app_ = world.reservation(
        assignments=[
            models.CarAssignment(car=world.car, driver=world.driver, completed_at=now, close_confirmation="confirmed"),
            models.CarAssignment(car=world.car, driver=world.driver, completed_at=now, close_confirmation=answer),
        ]
    )

    assert ("เวลาปิดงาน" in warnings_for(world, app_)) is expected
    # เตือนอย่างเดียว ไม่บล็อก
    world.post(world.dispatcher, app_, "send")
    assert history(app_) == ["reimbursement_sent"]


def test_the_send_modal_warns_when_no_active_finance_officer_would_be_told(world):
    app_ = world.reservation()
    assert "ยังไม่มีเจ้าหน้าที่การเงิน" not in warnings_for(world, app_)

    models.OrganizationUserRole.objects(user=world.finance).update(set__status="disactive")

    assert "ยังไม่มีเจ้าหน้าที่การเงิน จะไม่มีใครได้รับแจ้ง" in warnings_for(world, app_)


@pytest.mark.parametrize("path, who", [("all", "dispatcher"), ("reimbursements", "finance")])
def test_the_lists_load_permissions_once_however_many_rows_they_have(world, monkeypatch, path, who):
    from mongomock.collection import Collection

    lookups = []
    find = Collection.find
    monkeypatch.setattr(
        Collection, "find", lambda self, *a, **k: lookups.append(self.name) or find(self, *a, **k)
    )

    def member_lookups():
        lookups.clear()
        open_page(world, getattr(world, who), path)
        return lookups.count("organization_user_roles")

    world.sent()
    world.reservation()
    few = member_lookups()
    for _ in range(8):
        world.sent()
        world.reservation()

    assert few > 0
    assert member_lookups() == few


# --- หน้ารายละเอียด ------------------------------------------------------------


MANAGER_CONTROLS = {"send-disabled", "open-send", "open-cancel-send"}
FINANCE_CONTROLS = {"open-claim", "open-complete", "reopen"}


def detail(world, user, app_):
    return open_page(world, user, str(app_.id))


def controls_on(doc):
    return {role for role in MANAGER_CONTROLS | FINANCE_CONTROLS if by_role(doc, role)}


def test_detail_page_offers_each_role_its_own_reimbursement_buttons(world):
    active, unsent, waiting, done = (
        world.reservation(status="active"), world.reservation(), world.sent(), world.sent(),
    )
    complete(done, world.finance)
    expected = {
        "dispatcher": [{"send-disabled"}, {"open-send"}, {"open-cancel-send"}, set()],
        "finance": [set(), set(), {"open-claim"}, {"open-claim"}],
        "admin": [{"send-disabled"}, {"open-send"}, {"open-cancel-send", "open-claim"}, {"open-claim"}],
        "requester": [set()] * 4,
        "driver": [set()] * 4,
    }

    for who, controls in expected.items():
        shown = [controls_on(detail(world, getattr(world, who), app_)) for app_ in (active, unsent, waiting, done)]
        assert shown == controls, who


def test_a_request_still_waiting_for_approval_has_no_send_button(world):
    app_ = world.reservation(status="pending", assignments=[])

    assert controls_on(detail(world, world.dispatcher, app_)) == set()


def test_the_dispatcher_sends_and_cancels_from_the_detail_page(world):
    app_ = world.reservation()
    client = world.client(world.dispatcher)
    models.OrganizationUserRole.objects(user=world.finance).update(set__roles=["staff"])

    doc = detail(world, world.dispatcher, app_)
    assert "ยังไม่มีเจ้าหน้าที่การเงิน" in by_role(doc, "send-warning")[0].text_content()
    response = submit_modal(client, doc, f"send-{app_.id}")
    assert f"{BASE}/{app_.id}?" in response.headers["Location"]

    submit_modal(client, detail(world, world.dispatcher, app_), f"cancel-send-{app_.id}", reason="ผิดใบ")
    assert history(app_) == ["reimbursement_sent", "reimbursement_cancelled"]


def test_only_dispatchers_finance_and_admins_see_the_reimbursement_state_and_history(world, create_user):
    app_ = world.sent()
    reimbursement.cancel_send(app_, world.dispatcher, "เหตุผลภายใน")
    reimbursement.send(app_, world.dispatcher)
    complete(app_, world.finance)
    flow.push_log(app_, "reimbursement_saved", world.finance)
    flow.log_document_issued(app_, world.finance, "ใบขอใช้รถ (PDF)")
    finance = utils.car_reservation_finance
    for label in (*finance.DOCUMENT_LABELS.values(), *finance.RETIRED_DOCUMENTS.values()):
        flow.log_document_issued(app_, world.finance, f"{label} (PDF)")

    for user in (world.dispatcher, world.finance, world.admin, create_user("Root", "Person", roles=["admin"])):
        doc = detail(world, user, app_)
        assert [node.get("data-state") for node in by_role(doc, "reimbursement-status")] == ["done"]
        log = by_role(doc, "audit-log")[0].text_content()
        assert "ยกเลิกการส่งเบิก" in log and "เหตุผลภายใน" in log and "เบิกแล้ว" in log
        assert "ใบเบิกค่าใช้จ่ายในการเดินทาง" in log and "ใบเบิกค่าเบี้ยเลี้ยงเดินทาง" in log

    for user in (world.requester, world.driver, world.member("Boss", "head"), world.member("Chief", "president")):
        doc = detail(world, user, app_)
        assert by_role(doc, "reimbursement-status") == []
        assert "เบิก" not in by_role(doc, "audit-log")[0].text_content()
        assert "เหตุผลภายใน" not in doc.text_content()
        # ประวัติออกใบขอยังแสดงเหมือนเดิม (ใบเบิกซ่อน เพราะออกได้หลังส่งเบิกเท่านั้น)
        assert "ใบขอใช้รถ (PDF)" in by_role(doc, "audit-log")[0].text_content()
