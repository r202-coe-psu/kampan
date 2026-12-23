"""ผู้อนุมัติแต่ละขั้นเลือกคนของขั้นถัดไป: ใบไปถึงคนนั้นคนเดียว (#108)"""

import pandas
import pytest
from lxml import html as lxml_html

from kampan import models
from kampan.utils import car_reservation_email, organizations
from kampan.utils import car_reservation_flow as flow
from scripts.migrate_car_reservation_approvers import migrate
from tests.test_car_reservation import (  # noqa: F401 (fixtures)
    BASE,
    approve_url,
    detail_url,
    dispatch_data,
    email_jobs,
    inbox_shows,
    mock_redis_queue,
    request_at_dispatcher,
    step_data,
    urgent_data,
    urgent_url,
    world,
)

INBOX = f"{BASE}/inbox"


def membership(world, user):
    return models.OrganizationUserRole.objects(organization=world.org, user=user).first()


def drop_role(world, user):
    member = membership(world, user)
    member.roles = ["staff"]
    member.save()


@pytest.fixture
def second(world, create_user, assign_user_to_org):
    """เพิ่มคนที่สอง (รักษาการ) ให้ตำแหน่งหนึ่ง"""

    def add(role, name="Second", acting=True):
        user = create_user(name, "Holder")
        member = assign_user_to_org(user, world.org, roles=[role])
        member.acting_roles = [role] if acting else []
        member.save()
        return user

    return add


@pytest.fixture
def admin(world, create_user, assign_user_to_org):
    user = create_user("Org", "Admin")
    assign_user_to_org(user, world.org, roles=["admin"])
    return user


def approve(world, user, reservation, **data):
    return world.client_for(user).post(approve_url(world, reservation), data={"comment": "", **data})


def refused(response):
    """abort(403): แอปพาออกไปหน้าอื่นแทนการกลับหน้าคำขอ (ดู errorhandler ใน acl)"""
    return response.status_code == 302 and "/car_reservation/requests/" not in response.location


def deny_url(world, reservation):
    return f"{BASE}/{reservation.id}/deny?organization_id={world.org.id}"


def change(world, user, reservation, approver, step=None):
    return world.client_for(user).post(
        f"{BASE}/{reservation.id}/approver?organization_id={world.org.id}",
        data={
            "approver": str(approver.id),
            "step": str(reservation.current_step if step is None else step),
        },
    )


def page(world, user, url):
    response = world.client_for(user).get(url)
    assert response.status_code == 200
    return lxml_html.fromstring(response.get_data(as_text=True))


def pickers(doc, name):
    """ช่องเลือกแบบค้นหาได้ (dropdown_select) ของ field ชื่อ name"""
    return doc.xpath(f"//*[@data-dropdown-select][.//input[@type='hidden' and @name='{name}']]")


def options(doc, name):
    return [
        (o.get("data-value"), " ".join(o.text_content().split()), o.get("aria-selected") == "true")
        for o in pickers(doc, name)[0].xpath(".//*[@role='option']")
    ]


def at_vehicle_head(world, chosen):
    """ใบที่ผู้จัดรถอนุมัติแล้วและเลือก chosen เป็นหัวหน้าหน่วยยานพาหนะ"""
    reservation = request_at_dispatcher(world)
    response = approve(
        world,
        world.dispatcher,
        reservation,
        **{**dispatch_data(world.car, world.driver), "next_approver": str(chosen.id)},
    )
    assert response.status_code == 302, response.get_data(as_text=True)
    reservation.reload()
    return reservation


# --- การเลือก ---


def test_only_the_chosen_holder_sees_and_decides_the_request(world, second):
    a, b = world.holders["vehicle_unit_head"], second("vehicle_unit_head")
    reservation = at_vehicle_head(world, a)

    assert inbox_shows(world, a, reservation)
    assert not inbox_shows(world, b, reservation)
    assert refused(approve(world, b, reservation))
    denied = world.client_for(b).post(deny_url(world, reservation), data={"comment": "ไม่"})
    assert refused(denied)
    assert world.client_for(b).get(detail_url(world, reservation)).status_code == 200
    assert approve(world, a, reservation).status_code == 302
    reservation.reload()
    assert reservation.current_step == 3


def test_choices_are_every_active_holder_with_the_acting_ones_marked(world, second, create_user):
    a = world.holders["vehicle_unit_head"]
    acting = second("vehicle_unit_head")
    left = second("vehicle_unit_head", "Left")
    member = membership(world, left)
    member.status = "disactive"
    member.save()
    reservation = request_at_dispatcher(world)

    doc = page(world, world.dispatcher, detail_url(world, reservation))

    assert options(doc, "next_approver") == [
        (str(a.id), a.get_name(), False),
        (str(acting.id), f"{acting.get_name()} (รักษาการ)", False),
    ]
    # ข้อความ "เลือก..." แสดงในช่องเท่านั้น ไม่ใช่ตัวเลือกในรายการ
    [picker] = pickers(doc, "next_approver")
    assert picker.xpath(".//*[@data-dd-label]")[0].text == "เลือกหัวหน้าหน่วยยานพาหนะ"
    assert picker.xpath(".//input[@type='hidden']/@value") == [""]


def test_the_approver_picker_is_searchable_and_must_be_filled(world, second):
    second("vehicle_unit_head")
    reservation = request_at_dispatcher(world)

    [picker] = pickers(page(world, world.dispatcher, detail_url(world, reservation)), "next_approver")

    assert len(picker.xpath(".//input[contains(@class, 'dd-search-input')]")) == 1
    # ช่องค้นหาไม่มี name จึงไม่ถูกส่งไปกับฟอร์ม
    assert picker.xpath(".//input/@name") == ["next_approver"]
    assert picker.get("data-block-empty") is not None


def test_a_single_holder_is_preselected_and_used_when_nothing_is_sent(world):
    reservation = request_at_dispatcher(world)
    only = world.holders["vehicle_unit_head"]

    doc = page(world, world.dispatcher, detail_url(world, reservation))
    assert options(doc, "next_approver") == [(str(only.id), only.get_name(), True)]

    approve(world, world.dispatcher, reservation, **dispatch_data(world.car, world.driver))
    reservation.reload()
    assert reservation.assigned_approvers["vehicle_unit_head"] == only


@pytest.mark.parametrize("sent", ["nothing", "wrong role", "other org", "unknown id", "garbage"])
def test_an_invalid_choice_keeps_the_modal_open_and_changes_nothing(
    world, second, sent, create_org, create_user, assign_user_to_org
):
    second("dispatcher")
    outsider = create_user("Other", "Org")
    assign_user_to_org(outsider, create_org("Another Org"), roles=["dispatcher"])
    value = {
        "nothing": "",
        "wrong role": str(world.stranger.id),
        "other org": str(outsider.id),
        "unknown id": "6b2b6a7f2c3df9387be92c97",
        "garbage": "x",
    }[sent]
    reservation = world.submit_request()

    response = approve(world, world.supervisor, reservation, comment="ฝากด้วย", next_approver=value)

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    doc = lxml_html.fromstring(html)
    assert doc.xpath("//*[@data-role='approve-error' and not(@hidden)]")
    assert "if (!modal.open) modal.showModal();" in html
    assert doc.xpath("//dialog[@id='approve-modal']//input[@name='comment']")[0].get("value") == "ฝากด้วย"
    reservation.reload()
    assert (reservation.current_step, reservation.step_approvals) == (0, [])
    assert not reservation.assigned_approvers


def test_nobody_holding_the_next_role_blocks_approval_but_not_denial(world):
    drop_role(world, world.dispatcher)
    reservation = world.submit_request()

    for url in (detail_url(world, reservation), f"{INBOX}?organization_id={world.org.id}"):
        doc = page(world, world.supervisor, url)
        assert "ยังไม่มีผู้ดำรงตำแหน่งผู้จัดรถ" in doc.xpath("//*[@data-role='no-approver']")[0].text_content()
        [button] = doc.xpath("(//form[contains(@action, '/approve')])[1]//button[@type='submit']")
        assert button.get("disabled") is not None

    response = approve(world, world.supervisor, reservation)
    assert "ยังไม่มีผู้ดำรงตำแหน่งผู้จัดรถ" in response.get_data(as_text=True)
    reservation.reload()
    assert reservation.current_step == 0
    world.client_for(world.supervisor).post(deny_url(world, reservation), data={"comment": "ไม่"})
    reservation.reload()
    assert reservation.status == "denied"


def test_the_inbox_modal_offers_the_next_approver_too(world, second):
    second("strategy_head")
    a = world.holders["vehicle_unit_head"]
    reservation = at_vehicle_head(world, a)
    inbox = f"{INBOX}?organization_id={world.org.id}"

    doc = page(world, a, inbox)
    ids = doc.xpath("//input[@name='next_approver']/@id")
    assert len(options(doc, "next_approver")) == 2
    assert len(ids) == len(set(ids)) == 2  # ตารางกับการ์ดมือถือ

    response = approve(
        world,
        a,
        reservation,
        next=doc.xpath("//input[@name='next']/@value")[0],
        next_approver=str(world.holders["strategy_head"].id),
    )
    assert response.status_code == 302
    assert "/inbox" in response.location


def test_the_inbox_looks_up_the_next_approvers_once_per_step(world, monkeypatch):
    a = world.holders["vehicle_unit_head"]
    monkeypatch.setattr(flow, "_car_is_taken", lambda *args, **kwargs: None)
    for _ in range(3):
        at_vehicle_head(world, a)
    looked_up = []
    original = flow.eligible_approvers

    def spy(organization, step_key, *args):
        looked_up.append(step_key)
        return original(organization, step_key, *args)

    monkeypatch.setattr(flow, "eligible_approvers", spy)

    doc = page(world, a, f"{INBOX}?organization_id={world.org.id}")

    assert len(pickers(doc, "next_approver")) == 6  # สามใบ ตารางกับการ์ดมือถือ
    assert looked_up == ["strategy_head"]


def test_every_step_of_an_abroad_request_goes_to_the_chosen_person(world, second):
    chosen = {}
    for key in list(world.holders)[1:]:
        chosen[key] = world.holders[key] if key == "dispatcher" else second(key, f"Acting{key}")
    reservation = world.submit_request("abroad")
    actors = {"supervisor": world.supervisor, **chosen}
    route = reservation.route_snapshot

    for key, next_key in zip(route, [*route[1:], None]):
        if next_key:
            data = {**step_data(world, key), "next_approver": str(chosen[next_key].id)}
        else:
            doc = page(world, actors[key], detail_url(world, reservation))
            assert not pickers(doc, "next_approver")
            data = step_data(world, key)
        assert approve(world, actors[key], reservation, **data).status_code == 302

    reservation.reload()
    assert reservation.status == "active"
    assert [a.decided_by for a in reservation.step_approvals] == [actors[key] for key in route]


def test_the_urgent_form_asks_for_the_physical_director(world, second):
    a, b = world.holders["physical_director"], second("physical_director")
    client = world.client_for(world.dispatcher)

    missing = client.post(urgent_url(world), data=urgent_data(world))
    assert missing.status_code == 200
    assert "กรุณาเลือกผู้อำนวยการกองกายภาพ" in missing.get_data(as_text=True)
    assert models.CarReservation.objects.count() == 0

    assert client.post(
        urgent_url(world), data=urgent_data(world, next_approver=str(b.id))
    ).status_code == 302
    reservation = models.CarReservation.objects.first()
    assert inbox_shows(world, b, reservation)
    assert not inbox_shows(world, a, reservation)


def test_the_urgent_form_says_when_there_is_no_physical_director(world):
    drop_role(world, world.holders["physical_director"])

    doc = page(world, world.dispatcher, urgent_url(world))

    [notice] = doc.xpath("//*[@data-role='no-approver']")
    assert "ยังไม่มีผู้ดำรงตำแหน่งผู้อำนวยการกองกายภาพ" in notice.text_content()
    assert not pickers(doc, "next_approver")
    [button] = doc.xpath("//*[@data-role='form-actions']//button[@type='submit']")
    assert button.get("disabled") is not None


def test_a_clash_after_saving_takes_back_the_chosen_approver(world, monkeypatch):
    reservation = request_at_dispatcher(world)
    results = iter([None, reservation])
    monkeypatch.setattr(flow, "_car_is_taken", lambda *args, **kwargs: next(results))
    reservation.reload()

    with pytest.raises(flow.CarConflictError):
        flow.approve(reservation, world.dispatcher, car=world.car, driver=world.driver)

    stored = models.CarReservation.objects.get(id=reservation.id)
    assert stored.current_step == 1
    assert dict(stored.assigned_approvers) == {"dispatcher": world.dispatcher}


@pytest.mark.usefixtures("progress_revealed")
def test_the_page_names_the_chosen_person_and_who_chose_them(world, second):
    b = second("vehicle_unit_head")
    reservation = at_vehicle_head(world, b)

    doc = page(world, world.supervisor, detail_url(world, reservation))

    assert doc.xpath("//*[@data-role='step-approver']")[0].text == f"{b.get_name()} (รักษาการ)"
    history = " ".join(doc.xpath("//*[@data-role='audit-log']")[0].text_content().split())
    assert f"ส่งต่อให้หัวหน้าหน่วยยานพาหนะ: {b.get_name()} (รักษาการ)" in history


# --- การเปลี่ยนคน ---


def test_the_chooser_moves_the_request_to_someone_else(world, second):
    a, b = world.holders["vehicle_unit_head"], second("vehicle_unit_head")
    reservation = at_vehicle_head(world, a)
    doc = page(world, world.dispatcher, detail_url(world, reservation))
    assert [value for value, _, selected in options(doc, "approver") if selected] == [str(a.id)]

    assert change(world, world.dispatcher, reservation, b).status_code == 302

    assert inbox_shows(world, b, reservation)
    assert not inbox_shows(world, a, reservation)
    reservation.reload()
    log = reservation.audit_logs[-1]
    assert (log.action, log.actor) == ("approver_changed", world.dispatcher)
    assert (log.changes[0].old, log.changes[0].new) == (a.get_name(), f"{b.get_name()} (รักษาการ)")


def test_nobody_else_can_change_it_while_the_chooser_still_holds_the_role(world, second, admin):
    a, b = world.holders["vehicle_unit_head"], second("vehicle_unit_head")
    reservation = at_vehicle_head(world, a)
    other_dispatcher = second("dispatcher")

    before = dict(reservation.assigned_approvers)
    for user in (admin, other_dispatcher, a, b, world.supervisor, world.requester):
        assert refused(change(world, user, reservation, b))
        doc = page(world, user, detail_url(world, reservation))
        assert not doc.xpath("//*[@data-role='open-change-approver']")
    reservation.reload()
    assert dict(reservation.assigned_approvers) == before


def test_the_org_admin_changes_it_once_the_chooser_lost_the_role(world, second, admin):
    a, b = world.holders["vehicle_unit_head"], second("vehicle_unit_head")
    reservation = at_vehicle_head(world, a)
    drop_role(world, world.dispatcher)

    assert refused(change(world, world.dispatcher, reservation, b))
    assert change(world, admin, reservation, b).status_code == 302
    assert inbox_shows(world, b, reservation)


def test_a_person_without_the_role_cannot_be_put_in(world):
    a = world.holders["vehicle_unit_head"]
    reservation = at_vehicle_head(world, a)

    change(world, world.dispatcher, reservation, world.stranger)

    reservation.reload()
    assert reservation.assigned_approvers["vehicle_unit_head"] == a


def test_a_change_meant_for_an_earlier_step_is_ignored(world, second):
    a, b = world.holders["vehicle_unit_head"], second("vehicle_unit_head")
    reservation = at_vehicle_head(world, a)

    change(world, world.dispatcher, reservation, b, step=1)

    reservation.reload()
    assert reservation.assigned_approvers["vehicle_unit_head"] == a


def test_there_is_no_change_button_when_nobody_else_holds_the_role(world):
    reservation = at_vehicle_head(world, world.holders["vehicle_unit_head"])

    doc = page(world, world.dispatcher, detail_url(world, reservation))

    assert not doc.xpath("//*[@data-role='open-change-approver']")


def test_the_change_modal_says_when_the_position_is_vacant(world):
    a = world.holders["vehicle_unit_head"]
    reservation = at_vehicle_head(world, a)
    drop_role(world, a)

    doc = page(world, world.dispatcher, detail_url(world, reservation))

    [modal] = doc.xpath("//dialog[@id='approver-modal']")
    assert "ยังไม่มีผู้ดำรงตำแหน่งหัวหน้าหน่วยยานพาหนะ" in modal.text_content()
    assert not modal.xpath(".//*[@data-dropdown-select]")
    assert modal.xpath(".//button[@type='submit']")[0].get("disabled") is not None


def test_guessing_the_step_does_not_reveal_it_to_the_requester(world, second):
    b = second("vehicle_unit_head")
    reservation = at_vehicle_head(world, world.holders["vehicle_unit_head"])

    answers = {
        change(world, world.requester, reservation, b, step=step).location for step in range(4)
    }

    assert len(answers) == 1


def test_changing_the_approver_keeps_a_log_written_at_the_same_moment(world, second):
    reservation = at_vehicle_head(world, world.holders["vehicle_unit_head"])
    stale = models.CarReservation.objects.get(id=reservation.id)
    flow.set_overtime(reservation, world.dispatcher, reservation.assignments[0], True)

    flow.change_approver(stale, world.dispatcher, second("vehicle_unit_head"))

    reservation.reload()
    actions = [log.action for log in reservation.audit_logs]
    assert actions[-2:] == ["overtime_changed", "approver_changed"]


def test_losing_the_role_stops_the_chosen_person_at_once(world):
    a = world.holders["vehicle_unit_head"]
    reservation = at_vehicle_head(world, a)
    drop_role(world, a)

    assert not inbox_shows(world, a, reservation)
    assert refused(approve(world, a, reservation))


@pytest.mark.parametrize("decision", ["approve", "deny"])
def test_deciding_from_a_stale_copy_after_being_replaced_is_refused(world, second, decision):
    a, b = world.holders["vehicle_unit_head"], second("vehicle_unit_head")
    reservation = at_vehicle_head(world, a)
    stale = models.CarReservation.objects.get(id=reservation.id)
    flow.change_approver(reservation, world.dispatcher, b)

    with pytest.raises(flow.ConcurrentChangeError):
        if decision == "approve":
            flow.approve(stale, a)
        else:
            flow.deny(stale, a, "ไม่")

    reservation.reload()
    assert (reservation.status, reservation.current_step) == ("pending", 2)


def test_cancelling_from_a_stale_copy_keeps_the_change_in_the_history(world, second):
    reservation = at_vehicle_head(world, world.holders["vehicle_unit_head"])
    stale = models.CarReservation.objects.get(id=reservation.id)
    flow.change_approver(reservation, world.dispatcher, second("vehicle_unit_head"))

    flow.cancel(stale, world.requester, "เลื่อน")

    reservation.reload()
    assert reservation.status == "cancel_requested"
    actions = [log.action for log in reservation.audit_logs]
    assert actions[-2:] == ["approver_changed", "cancel_requested"]


@pytest.mark.parametrize("meanwhile", ["changed", "approved", "cancelled"])
def test_changing_from_a_stale_copy_is_refused(world, second, meanwhile):
    a = world.holders["vehicle_unit_head"]
    b, c = second("vehicle_unit_head"), second("vehicle_unit_head", "Third")
    reservation = at_vehicle_head(world, a)
    stale = models.CarReservation.objects.get(id=reservation.id)
    if meanwhile == "changed":
        flow.change_approver(reservation, world.dispatcher, b)
    elif meanwhile == "approved":
        flow.approve(reservation, a)
    else:
        flow.cancel(reservation, world.requester)
    before = models.CarReservation.objects.get(id=reservation.id).to_mongo()

    with pytest.raises(flow.ConcurrentChangeError):
        flow.change_approver(stale, world.dispatcher, c)

    assert models.CarReservation.objects.get(id=reservation.id).to_mongo() == before


# --- แจ้งเตือนในระบบ (อีเมลยังถึงทุกคนใน role) ---


def unread(user, reservation, event):
    return models.Notification.objects(
        user=user, ref=reservation, event=event, read_at=None
    ).count()


def test_only_the_chosen_holder_gets_the_in_app_notice(world, second, mock_redis_queue):
    a, b = world.holders["vehicle_unit_head"], second("vehicle_unit_head")

    reservation = at_vehicle_head(world, b)

    assert unread(b, reservation, "approved") == 1
    assert models.Notification.objects(user=a).count() == 0
    recipients = email_jobs(mock_redis_queue, "approved")[-1][2]
    assert sorted(recipients) == sorted([a.email, b.email])


def test_nobody_gets_the_in_app_notice_when_no_one_is_assigned(world):
    reservation = request_at_dispatcher(world)
    reservation.reload()
    reservation.assigned_approvers = {}

    recipients = car_reservation_email.in_app_people_for(reservation, "approved")

    assert recipients == []
    assert world.dispatcher in car_reservation_email.people_for(reservation, "approved")


def test_a_swapped_in_approver_is_told_in_app_without_an_email(world, second, mock_redis_queue):
    a, b = world.holders["vehicle_unit_head"], second("vehicle_unit_head")
    reservation = at_vehicle_head(world, a)
    models.Notification.objects.delete()
    mock_redis_queue.enqueue.reset_mock()

    change(world, world.dispatcher, reservation, b)

    [notice] = models.Notification.objects
    assert (notice.user, notice.event, notice.read_at) == (b, "approver_changed", None)
    mock_redis_queue.enqueue.assert_not_called()


def test_a_refused_change_tells_nobody(world):
    reservation = at_vehicle_head(world, world.holders["vehicle_unit_head"])
    models.Notification.objects.delete()

    change(world, world.dispatcher, reservation, world.stranger)

    assert models.Notification.objects.count() == 0


# --- คนที่ถูกเลือกหลุดจากตำแหน่งระหว่างที่คำขอยังรอเขา ---


def member_url(world, user, action):
    return f"/organizations/{world.org.id}/members/{membership(world, user).id}/{action}"


def save_roles(world, admin, user, roles):
    response = world.client_for(admin).post(
        member_url(world, user, "edit_roles"),
        data={
            "first_name": user.first_name,
            "last_name": user.last_name,
            "email": user.email,
            "roles": roles,
        },
    )
    assert response.status_code == 302, response.get_data(as_text=True)


def lost_notices(reservation):
    return [
        notice.user
        for notice in models.Notification.objects(ref=reservation, event="approver_lost", read_at=None)
    ]


@pytest.mark.parametrize("how", ["role taken away", "removed from the org"])
def test_the_chooser_is_told_when_the_chosen_person_leaves_the_position(world, admin, how):
    a = world.holders["vehicle_unit_head"]
    reservation = at_vehicle_head(world, a)

    if how == "role taken away":
        save_roles(world, admin, a, ["staff"])
    else:
        world.client_for(admin).post(member_url(world, a, "remove"))

    assert lost_notices(reservation) == [world.dispatcher]


def test_the_admin_is_told_when_the_chooser_left_too_even_if_they_made_the_change(world, admin):
    a = world.holders["vehicle_unit_head"]
    reservation = at_vehicle_head(world, a)
    drop_role(world, world.dispatcher)

    save_roles(world, admin, a, ["staff"])

    assert lost_notices(reservation) == [admin]


def test_the_admin_takes_over_when_the_chooser_leaves_after_being_told(world, admin):
    a = world.holders["vehicle_unit_head"]
    reservation = at_vehicle_head(world, a)
    save_roles(world, admin, a, ["staff"])

    save_roles(world, admin, world.dispatcher, ["staff"])

    assert lost_notices(reservation) == [world.dispatcher, admin]


@pytest.fixture
def waiting_for_the_head_to_choose_again(world, admin):
    """ผู้จัดรถที่ถูกเลือกหลุดตำแหน่งแล้ว หัวหน้าฝ่ายที่เลือกเขาได้แจ้งเตือนแล้วแต่ยังไม่ได้เลือกคนใหม่"""
    reservation = request_at_dispatcher(world)
    save_roles(world, admin, world.dispatcher, ["staff"])
    assert lost_notices(reservation) == [world.supervisor]
    return reservation


def upload_members(world, admin, user, division_name, monkeypatch):
    row = {
        "Email": user.email,
        "ชื่อ-นามสกุล (ภาษากฤษ)": user.get_name(),
        "ตำแหน่ง": "",
        "แผนก": division_name,
    }
    monkeypatch.setattr(organizations.pandas, "read_excel", lambda _: pandas.DataFrame([row]))
    with world.client_for(admin).application.test_request_context():
        organizations.process_member_upload_file(None, world.org, admin)


@pytest.mark.parametrize("how", ["moved", "removed", "division deleted", "excel upload"])
def test_the_admin_takes_over_when_the_head_who_chose_leaves_the_division(
    world, admin, how, waiting_for_the_head_to_choose_again, monkeypatch
):
    client, head = world.client_for(admin), membership(world, world.supervisor)
    other = models.Division(name="Elsewhere", organization=world.org, created_by=admin).save()
    base = f"/organizations/divisions/{world.division.id}"
    query = f"?organization_id={world.org.id}"

    if how == "moved":
        client.post(
            f"/organizations/divisions/{other.id}/add-member{query}", data={"members": [str(head.id)]}
        )
    elif how == "removed":
        client.post(f"{base}/division_user/{head.id}/remove{query}")
    elif how == "division deleted":
        client.post(f"{base}/delete{query}")
    else:
        upload_members(world, admin, world.supervisor, "Elsewhere", monkeypatch)

    head.reload()
    assert head.division != world.division
    assert lost_notices(waiting_for_the_head_to_choose_again) == [world.supervisor, admin]


def test_leaving_an_unrelated_division_tells_nobody(
    world, admin, waiting_for_the_head_to_choose_again
):
    head = membership(world, world.supervisor)
    elsewhere = models.Division(name="Elsewhere", organization=world.org, created_by=admin).save()
    head.division = elsewhere
    head.save()

    world.client_for(admin).post(
        f"/organizations/divisions/{elsewhere.id}/division_user/{head.id}/remove"
        f"?organization_id={world.org.id}"
    )

    head.reload()
    assert head.division is None
    assert lost_notices(waiting_for_the_head_to_choose_again) == [world.supervisor]


def test_nobody_is_told_when_no_request_is_waiting_for_that_person(world, admin):
    a = world.holders["vehicle_unit_head"]
    approved = at_vehicle_head(world, a)
    approve(world, a, approved)

    save_roles(world, admin, a, ["staff"])

    assert models.Notification.objects(event="approver_lost").count() == 0


def test_nobody_is_told_while_the_chosen_person_keeps_the_position(world, admin):
    a = world.holders["vehicle_unit_head"]
    at_vehicle_head(world, a)

    save_roles(world, admin, a, ["vehicle_unit_head", "staff"])
    save_roles(world, admin, world.dispatcher, ["staff"])

    assert models.Notification.objects(event="approver_lost").count() == 0


def test_editing_the_person_again_does_not_tell_the_chooser_twice(world, admin):
    a = world.holders["vehicle_unit_head"]
    reservation = at_vehicle_head(world, a)

    save_roles(world, admin, a, ["staff"])
    save_roles(world, admin, a, ["staff", "endorser"])

    assert lost_notices(reservation) == [world.dispatcher]


def test_removing_a_member_without_a_user_account_still_works(world, admin):
    a = world.holders["vehicle_unit_head"]
    at_vehicle_head(world, a)
    drop_role(world, a)
    invited = membership(world, world.stranger)
    invited.user = None
    invited.roles = ["vehicle_unit_head"]
    invited.save()

    world.client_for(admin).post(f"/organizations/{world.org.id}/members/{invited.id}/remove")

    invited.reload()
    assert invited.status == "disactive"
    assert models.Notification.objects(event="approver_lost").count() == 0


# --- migrate ---


def old_request(world):
    """ใบที่ผ่านผู้บังคับบัญชาก่อนมีการเลือกผู้อนุมัติ"""
    reservation = request_at_dispatcher(world)
    models.CarReservation.objects(id=reservation.id).update_one(unset__assigned_approvers=True)
    reservation.reload()
    assert not inbox_shows(world, world.dispatcher, reservation)
    return reservation


def test_migrate_fills_in_the_only_holder_and_can_run_again(world):
    reservation = old_request(world)
    waiting_for_supervisor = world.submit_request()

    assert migrate(dry_run=True, log=lambda _: None) == (1, 0, 0)
    assert not inbox_shows(world, world.dispatcher, reservation)
    assert migrate(log=lambda _: None) == (1, 0, 0)
    assert inbox_shows(world, world.dispatcher, reservation)
    assert migrate(log=lambda _: None) == (0, 0, 0)
    waiting_for_supervisor.reload()
    assert not waiting_for_supervisor.assigned_approvers


def test_migrate_names_who_must_choose_when_there_are_several(world, second):
    reservation = old_request(world)
    other = second("dispatcher")
    lines = []

    assert migrate(log=lines.append) == (0, 1, 0)

    assert str(reservation.id) in lines[0] and world.supervisor.get_name() in lines[0]
    assert change(world, world.supervisor, reservation, other).status_code == 302
    assert inbox_shows(world, other, reservation)


def test_migrate_reports_a_vacant_position(world):
    old_request(world)
    drop_role(world, world.dispatcher)

    assert migrate(log=lambda _: None) == (0, 0, 1)


@pytest.fixture
def urgent_returned_by_a_clash(world, monkeypatch):
    """ใบเร่งด่วนที่รถชนหลังบันทึก: ถอยมารอผู้จัดรถที่ขั้นแรก และยังไม่มีคนถูกเลือก (ใบก่อน #108)"""
    with monkeypatch.context() as patched:
        results = iter([None, world.submit_request()])
        patched.setattr(flow, "_car_is_taken", lambda *args, **kwargs: next(results))
        world.client_for(world.dispatcher).post(urgent_url(world), data=urgent_data(world))
    reservation = models.CarReservation.objects.get(is_urgent=True)
    assert (reservation.status, reservation.current_step) == ("pending", 0)
    models.CarReservation.objects(id=reservation.id).update_one(unset__assigned_approvers=True)
    return reservation


def test_migrate_gives_a_returned_urgent_request_back_to_its_dispatcher(
    world, second, urgent_returned_by_a_clash
):
    second("dispatcher")
    assert not inbox_shows(world, world.dispatcher, urgent_returned_by_a_clash)

    assert migrate(log=lambda _: None) == (1, 0, 0)

    assert inbox_shows(world, world.dispatcher, urgent_returned_by_a_clash)
