"""ผู้ขอไม่เห็นความคืบหน้า (สถานะ) ของคำขอที่ยังดำเนินการอยู่ จนกว่าจะเหลือไม่เกิน 3 วันทำการก่อนวันออกเดินทาง

ผู้จัดรถ ผู้อนุมัติของกอง admin พขร. ของงาน และหัวหน้าฝ่ายของผู้ขอ (อนุมัติขั้นแรก) เห็นทันที
คำขอที่ปฏิเสธ/ยกเลิก/เสร็จแล้วเห็นเสมอ
"""

import datetime
from unittest.mock import MagicMock, patch

import mongomock
import pytest
from lxml import html as lxml_html

from kampan import models, utils
from kampan.utils import car_reservation_flow as flow
from kampan.web import redis_rq

# 2031-01-10 เป็นวันศุกร์ วันเปิดเผยคือ 2031-01-07
FRIDAY = datetime.datetime(2031, 1, 10, 8, 30)
EARLY = datetime.date(2031, 1, 6)
REVEAL_DAY = datetime.date(2031, 1, 7)


@pytest.fixture(autouse=True)
def mock_redis_queue():
    mock_q = MagicMock()
    with patch.object(redis_rq.redis_queue, "queue", mock_q, create=True):
        yield mock_q


@pytest.fixture
def world(app, create_org, create_user, assign_user_to_org, create_car, login_as):
    org = create_org("Progress Org")
    org.enabled_modules = ["car_reservation"]
    org.enabled_roles = [key for key, _ in models.organizations.ORGANIZATION_ROLES]
    org.save()

    class Setup:
        pass

    s = Setup()
    s.app = app
    s.org = org
    s.division = models.Division(name="ฝ่ายบริการ", organization=org).save()
    s.other_division = models.Division(name="ฝ่ายอื่น", organization=org).save()

    def assign_in_division(user, roles, division):
        member = assign_user_to_org(user, org, roles=roles)
        member.division = division
        member.save()
        return member

    s.staff = create_user("Staff", "Progress")
    assign_in_division(s.staff, ["staff"], s.division)
    s.head = create_user("Head", "Progress")
    assign_in_division(s.head, ["head"], s.division)
    s.other_head = create_user("OtherHead", "Progress")
    assign_in_division(s.other_head, ["head"], s.other_division)
    s.dispatcher = create_user("Dispatcher", "Progress")
    assign_user_to_org(s.dispatcher, org, roles=["dispatcher"])
    s.director = create_user("Director", "Progress")
    assign_user_to_org(s.director, org, roles=["physical_director"])
    s.driver = create_user("Driver", "Progress")
    assign_user_to_org(s.driver, org, roles=["driver"])
    s.car = create_car(org, "กก 1234", vehicle_type="ตู้")

    def reservation(departure=FRIDAY, **overrides):
        fields = dict(
            organization=org,
            division=s.division,
            creator=s.staff,
            request_type="domestic",
            province_scope="in_province",
            location="กรุงเทพฯ",
            request_reason="ประชุมวิชาการ",
            departure_datetime=departure,
            return_datetime=departure + datetime.timedelta(hours=8),
            status="active",
            route_snapshot=["supervisor", "dispatcher", "vehicle_unit_head"],
            current_step=3,
            assignments=[models.CarAssignment(car=s.car, driver=s.driver)],
        )
        fields.update(overrides)
        return models.CarReservation(**fields).save()

    s.reservation = reservation

    def page(user, **query):
        query = "&".join([f"organization_id={org.id}"] + [f"{k}={v}" for k, v in query.items()])
        response = login_as(app.test_client(), user).get(f"/car_reservation/requests/?{query}")
        assert response.status_code == 200, response.get_data(as_text=True)
        return lxml_html.fromstring(response.get_data(as_text=True))

    s.page = page

    def detail(user, reservation):
        url = f"/car_reservation/requests/{reservation.id}?organization_id={org.id}"
        response = login_as(app.test_client(), user).get(url)
        assert response.status_code == 200, response.get_data(as_text=True)
        return lxml_html.fromstring(response.get_data(as_text=True))

    s.detail = detail

    def get(user, path):
        sep = "&" if "?" in path else "?"
        return login_as(app.test_client(), user).get(f"/car_reservation{path}{sep}organization_id={org.id}")

    s.get = get
    return s


@pytest.mark.parametrize("status", ["pending", "active", "cancel_requested"])
def test_requester_does_not_see_the_progress_of_a_running_request_before_the_reveal_date(world, status):
    reservation = world.reservation(status=status)

    assert not flow.can_see_progress(reservation, world.staff, today=EARLY)


@pytest.mark.parametrize("status", ["pending", "active", "cancel_requested"])
def test_requester_sees_the_progress_on_the_reveal_date(world, status):
    reservation = world.reservation(status=status)

    assert flow.can_see_progress(reservation, world.staff, today=REVEAL_DAY)


@pytest.mark.parametrize("status", ["denied", "cancelled", "completed"])
def test_requester_always_sees_a_finished_request(world, status):
    reservation = world.reservation(status=status)

    assert flow.can_see_progress(reservation, world.staff, today=EARLY)


@pytest.mark.parametrize("who", ["dispatcher", "director", "driver", "head"])
def test_approvers_the_assigned_driver_and_the_division_head_see_it_right_away(world, who):
    reservation = world.reservation()

    assert flow.can_see_progress(reservation, getattr(world, who), today=EARLY)


def test_a_head_of_another_division_waits_like_the_requester(world):
    reservation = world.reservation()

    assert not flow.can_see_progress(reservation, world.other_head, today=EARLY)


def test_an_anonymous_user_never_sees_the_progress(world):
    assert not flow.can_see_progress(world.reservation(), None, today=REVEAL_DAY)


HIDDEN_TIP = "จะเห็นผลเมื่อเหลือ 3 วันทำการก่อนวันเดินทาง"


def tomorrow():
    return datetime.datetime.combine(
        datetime.date.today() + datetime.timedelta(days=1), datetime.time(8, 30)
    )


def table_row(doc, reason):
    return doc.xpath(f"//table//tr[.//a[normalize-space()='{reason}']]")[0]


def card(doc, reason):
    return doc.xpath(f"//*[@data-role='request-card'][.//a[normalize-space()='{reason}']]")[0]


@pytest.mark.parametrize("container", [table_row, card])
def test_my_requests_shows_a_dash_with_a_tooltip_instead_of_the_status_of_a_hidden_request(world, container):
    world.reservation(request_reason="เรื่องที่ซ่อน")

    block = container(world.page(world.staff), "เรื่องที่ซ่อน")

    placeholder = block.xpath(".//*[@data-role='progress-hidden']")[0]
    assert placeholder.text_content().strip() == "-"
    assert placeholder.get("data-tip") == HIDDEN_TIP
    assert placeholder.get("aria-label") == HIDDEN_TIP
    assert "tooltip" in placeholder.get("class").split()
    assert block.xpath(".//*[@data-status]") == []


def test_my_requests_renders_no_status_badge_anywhere_for_a_hidden_request(world):
    world.reservation(request_reason="เรื่องที่ซ่อน")

    assert world.page(world.staff).xpath("//*[@data-status]") == []


def test_my_requests_still_links_a_hidden_request_to_its_detail_page(world):
    reservation = world.reservation(request_reason="เรื่องที่ซ่อน")

    row = table_row(world.page(world.staff), "เรื่องที่ซ่อน")

    assert len(row.xpath(".//a[@data-role='view-request']")) == 1
    detail = f"/car_reservation/requests/{reservation.id}"
    assert detail in row.xpath(".//a[@data-role='view-request']/@href")[0]
    assert detail in row.xpath(".//a[normalize-space()='เรื่องที่ซ่อน']/@href")[0]


@pytest.mark.parametrize("container", [table_row, card])
def test_my_requests_shows_the_badge_when_departure_is_within_three_business_days(world, container):
    world.reservation(request_reason="ใกล้วันเดินทาง", departure=tomorrow())

    block = container(world.page(world.staff), "ใกล้วันเดินทาง")

    assert block.xpath(".//*[@data-status]/@data-status") == ["active"]
    assert block.xpath(".//*[@data-role='progress-hidden']") == []


@pytest.mark.parametrize("container", [table_row, card])
def test_my_requests_shows_the_badge_of_a_denied_request_even_if_departure_is_far(world, container):
    world.reservation(request_reason="ถูกปฏิเสธ", status="denied")

    block = container(world.page(world.staff), "ถูกปฏิเสธ")

    assert block.xpath(".//*[@data-status]/@data-status") == ["denied"]


def test_filtering_by_a_hidden_status_does_not_reveal_a_hidden_request(world):
    world.reservation(request_reason="ซ่อนอยู่", status="active")
    world.reservation(request_reason="เห็นได้", status="active", departure=tomorrow())

    doc = world.page(world.staff, status="active")

    titles = [t.strip() for t in doc.xpath("//table//tr/td[1]/a/text()")]
    assert titles == ["เห็นได้"]


def approval_card(doc):
    return doc.xpath("//h2[normalize-space()='สถานะการอนุมัติ']/..")[0]


def audit_entries(doc):
    return [" ".join(li.text_content().split()) for li in doc.xpath("//ul[@data-role='audit-log']/li")]


def test_detail_shows_a_dash_with_a_tooltip_in_the_summary_instead_of_the_status(world):
    reservation = world.reservation(status="pending", current_step=0)

    doc = world.detail(world.staff, reservation)

    placeholder = doc.xpath("//*[@data-role='request-summary']//*[@data-role='progress-hidden']")[0]
    assert placeholder.text_content().strip() == "-"
    assert placeholder.get("data-tip") == HIDDEN_TIP
    assert placeholder.get("aria-label") == HIDDEN_TIP
    assert "tooltip" in placeholder.get("class").split()
    assert doc.xpath("//*[@data-status]") == []


def test_detail_hides_the_pending_step_text_from_a_hidden_request(world):
    reservation = world.reservation(status="pending", current_step=0)

    summary = world.detail(world.staff, reservation).xpath("//*[@data-role='request-summary']")[0]

    assert "รอ" not in summary.text_content()


def test_detail_hides_the_cancel_waiting_text_from_a_hidden_request(world):
    reservation = world.reservation(status="cancel_requested")

    summary = world.detail(world.staff, reservation).xpath("//*[@data-role='request-summary']")[0]

    assert "ขอยกเลิก" not in summary.text_content()


def test_detail_replaces_the_approval_steps_with_the_hidden_placeholder(world):
    reservation = world.reservation()

    card = approval_card(world.detail(world.staff, reservation))

    assert card.xpath(".//li[contains(@class, 'step')]") == []
    placeholder = card.xpath(".//*[@data-role='progress-hidden']")[0]
    assert placeholder.get("data-tip") == HIDDEN_TIP


def test_detail_lists_only_the_viewers_own_actions_in_the_history(world):
    reservation = world.reservation(
        audit_logs=[
            models.car_reservations.ReservationAuditLog(action="submitted", actor=world.staff),
            models.car_reservations.ReservationAuditLog(action="approved", actor=world.head, step_key="supervisor"),
            models.car_reservations.ReservationAuditLog(action="approved", actor=world.dispatcher, step_key="dispatcher"),
            models.car_reservations.ReservationAuditLog(action="edited", actor=world.staff),
        ]
    )

    entries = audit_entries(world.detail(world.staff, reservation))

    assert len(entries) == 2
    assert entries[0].endswith("ยื่นคำขอ โดย Staff Progress")
    assert entries[1].endswith("แก้ไขคำขอ โดย Staff Progress")


def test_detail_does_not_show_the_car_assignment_notice_to_a_viewer_who_cannot_see_progress(world):
    reservation = world.reservation()

    doc = world.detail(world.staff, reservation)

    assert doc.xpath("//*[@data-role='assignment-hidden']") == []
    assert "ผู้จัดรถจัดรถให้แล้ว" not in doc.text_content()


def test_detail_keeps_the_cancel_and_edit_buttons_of_a_hidden_request(world):
    reservation = world.reservation(status="pending", current_step=0, route_snapshot=["supervisor", "dispatcher"])

    doc = world.detail(world.staff, reservation)

    assert len(doc.xpath("//*[@data-role='edit-request']")) == 1
    assert len(doc.xpath("//*[@data-role='open-cancel']")) == 1


def test_detail_shows_everything_to_a_dispatcher(world):
    reservation = world.reservation(
        status="pending",
        current_step=1,
        audit_logs=[
            models.car_reservations.ReservationAuditLog(action="submitted", actor=world.staff),
            models.car_reservations.ReservationAuditLog(action="approved", actor=world.head, step_key="supervisor"),
        ],
    )

    doc = world.detail(world.dispatcher, reservation)

    assert doc.xpath("//*[@data-status]/@data-status") == ["pending"]
    assert doc.xpath("//*[@data-role='progress-hidden']") == []
    assert len(approval_card(doc).xpath(".//li[contains(@class, 'step')]")) == 3
    assert len(audit_entries(doc)) == 2


def test_detail_shows_everything_to_the_requester_when_departure_is_tomorrow(world):
    reservation = world.reservation(
        departure=tomorrow(),
        audit_logs=[
            models.car_reservations.ReservationAuditLog(action="submitted", actor=world.staff),
            models.car_reservations.ReservationAuditLog(action="approved", actor=world.head, step_key="supervisor"),
        ],
    )

    doc = world.detail(world.staff, reservation)

    assert doc.xpath("//*[@data-status]/@data-status") == ["active"]
    assert doc.xpath("//*[@data-role='progress-hidden']") == []
    assert len(audit_entries(doc)) == 2


def event_classes(world, user):
    return {event["id"]: event["classNames"] for event in world.get(user, "/calendar/events").get_json()}


@pytest.mark.parametrize("status, tone", [("pending", "event-warning"), ("active", "event-success")])
def test_calendar_gives_a_hidden_event_one_neutral_class_whatever_its_status(world, status, tone):
    reservation = world.reservation(status=status)

    assert event_classes(world, world.staff)[str(reservation.id)] == ["event-hidden"]
    assert event_classes(world, world.dispatcher)[str(reservation.id)] == [tone]


def test_calendar_keeps_the_tone_of_a_finished_event_for_the_requester(world):
    reservation = world.reservation(status="completed")
    world.reservation(status="denied")

    classes = event_classes(world, world.staff)

    assert classes == {str(reservation.id): ["event-neutral"]}


def test_calendar_keeps_the_tone_of_an_event_within_three_business_days(world):
    reservation = world.reservation(departure=tomorrow())

    assert event_classes(world, world.staff)[str(reservation.id)] == ["event-success"]


def test_calendar_modal_shows_the_hidden_placeholder_instead_of_the_status_and_steps(world):
    reservation = world.reservation()

    response = world.get(world.staff, f"/calendar/{reservation.id}/modal")
    doc = lxml_html.fromstring(response.get_data(as_text=True))

    assert doc.xpath("//*[@data-status]") == []
    assert doc.xpath("//li[contains(@class, 'step')]") == []
    assert [p.get("data-tip") for p in doc.xpath("//*[@data-role='progress-hidden']")] == [HIDDEN_TIP, HIDDEN_TIP]


def test_calendar_modal_shows_the_status_and_steps_to_a_dispatcher(world):
    reservation = world.reservation()

    response = world.get(world.dispatcher, f"/calendar/{reservation.id}/modal")
    doc = lxml_html.fromstring(response.get_data(as_text=True))

    assert doc.xpath("//*[@data-status]/@data-status") == ["active"]
    assert doc.xpath("//*[@data-role='progress-hidden']") == []
    assert len(doc.xpath("//li[contains(@class, 'step')]")) == 3


def test_profile_counts_hidden_requests_in_one_separate_tile_not_in_their_status(world):
    world.reservation(request_reason="ซ่อน")
    world.reservation(request_reason="ปฏิเสธ", status="denied")
    world.reservation(request_reason="เห็นได้", departure=tomorrow())

    doc = lxml_html.fromstring(world.get(world.staff, "/profile").get_data(as_text=True))

    counts = {tile.get("data-status"): tile.text_content().strip() for tile in doc.xpath("//*[@data-role='request-summary']//*[@data-status]")}
    assert counts["active"] == "1"
    assert counts["denied"] == "1"
    assert counts["pending"] == "0"
    assert counts["hidden"] == "1"
    tile = doc.xpath("//*[@data-status='hidden']/..")[0]
    assert "รอผล" in tile.text_content()
    assert tile.xpath(".//*[@data-tip]/@data-tip") == [HIDDEN_TIP]


def test_calendar_shows_the_tone_to_the_head_of_the_requesters_division_only(world):
    reservation = world.reservation()

    assert event_classes(world, world.head)[str(reservation.id)] == ["event-success"]
    assert event_classes(world, world.other_head)[str(reservation.id)] == ["event-hidden"]


# ---------- จำนวน query ไม่โตตามจำนวนคำขอ ----------


@pytest.fixture
def finds(monkeypatch):
    """ชื่อ collection ของทุก find (รวม find_one และการ dereference) ที่เกิดขึ้น"""
    calls = []
    original = mongomock.collection.Collection.find

    def find(self, *args, **kwargs):
        calls.append(self.name)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(mongomock.collection.Collection, "find", find)
    return calls


def finds_for(world, finds, user, path, reservations, **fields):
    for _ in range(reservations):
        world.reservation(**fields)
    finds.clear()
    assert world.get(user, path).status_code == 200
    return len(finds)


@pytest.mark.parametrize("who", ["staff", "head", "other_head"])
@pytest.mark.parametrize("path", ["/calendar/events", "/profile"])
def test_hidden_progress_checks_do_not_query_per_request(world, finds, who, path):
    user = getattr(world, who)
    one = finds_for(world, finds, user, path, reservations=1)

    assert finds_for(world, finds, user, path, reservations=3) == one


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"departure": tomorrow()},
        {"status": "pending", "current_step": 1, "assignments": []},
    ],
    ids=["hidden", "revealed", "pending-undispatched"],
)
def test_my_requests_page_does_not_query_per_request(world, finds, fields):
    one = finds_for(world, finds, world.staff, "/requests/", reservations=1, **fields)

    assert finds_for(world, finds, world.staff, "/requests/", reservations=3, **fields) == one


def test_my_requests_feedback_links_do_not_query_per_request(world, finds):
    models.CarFeedbackTemplate(name="แบบประเมิน", organization=world.org, cars=[world.car]).save()
    one = finds_for(world, finds, world.staff, "/requests/", reservations=1, status="completed")

    assert finds_for(world, finds, world.staff, "/requests/", reservations=3, status="completed") == one
    links = world.page(world.staff).xpath("//*[@data-role='feedback-link']/@href")
    assert len(links) == 8 and all(f"/cars/{world.car.id}/" in link for link in links)


def test_my_requests_status_filter_drops_hidden_requests_before_paging(world):
    from kampan.web.views.car_reservation import requests as requests_view

    for _ in range(requests_view.REQUESTS_PER_PAGE):
        world.reservation(status="pending", current_step=1, assignments=[])
    world.reservation(status="pending", current_step=1, assignments=[], departure=tomorrow(), request_reason="เห็นได้")

    doc = world.page(world.staff, status="pending")

    assert [c.xpath("string(.//a)").strip() for c in doc.xpath("//*[@data-role='request-card']")] == ["เห็นได้"]
    assert "ทั้งหมด 1 รายการ" in doc.xpath("string(//*[@data-role='list-count'])")
    assert not doc.xpath("//*[@data-role='pagination']")


def test_my_requests_issue_menu_labels_each_car_with_its_plate_once_revealed(world, create_car):
    second = create_car(world.org, "ขข 5678", vehicle_type="ตู้")
    world.reservation(
        departure=tomorrow(),
        assignments=[
            models.CarAssignment(car=world.car, driver=world.driver),
            models.CarAssignment(car=second, driver=world.driver),
        ],
    )

    labels = [a.text_content().strip() for a in world.page(world.staff).xpath("//ul[contains(@id, 'issue-table-')]//*[@data-role='issue-paper']")]

    assert labels == ["ใบขอใช้รถ คันที่ 1 (กก 1234)", "ใบขอใช้รถ คันที่ 2 (ขข 5678)"]


# ---------- แจ้งเตือน ----------


def email_jobs(mock_q, event):
    return [
        call.kwargs["args"]
        for call in mock_q.enqueue.call_args_list
        if call.args[0] is utils.car_reservation_email.send_car_reservation_email
        and call.kwargs["args"][1] == event
    ]


def notices_of(user, org):
    return [n.event for n in utils.notifications.inbox(user, org)]


def notify(world, reservation, event):
    with world.app.test_request_context():
        utils.car_reservation_email.notify(reservation, event, actor=world.dispatcher)


def test_final_approval_of_a_hidden_request_reaches_the_driver_but_not_the_requester_or_the_contact(
    world, mock_redis_queue
):
    reservation = world.reservation(contact_email="contact@example.com")

    notify(world, reservation, "active")

    assert [job[2] for job in email_jobs(mock_redis_queue, "active")] == [["driver@test.com"]]
    assert notices_of(world.driver, world.org) == ["active"]
    assert notices_of(world.staff, world.org) == []


def test_reduced_vehicle_count_of_a_hidden_request_sends_nothing(world, mock_redis_queue):
    reservation = world.reservation(contact_email="contact@example.com")

    notify(world, reservation, "vehicle_count_reduced")

    assert email_jobs(mock_redis_queue, "vehicle_count_reduced") == []
    assert notices_of(world.staff, world.org) == []


def test_final_approval_reaches_the_requester_and_the_contact_when_departure_is_tomorrow(
    world, mock_redis_queue
):
    reservation = world.reservation(departure=tomorrow(), contact_email="contact@example.com")

    notify(world, reservation, "active")

    assert [job[2] for job in email_jobs(mock_redis_queue, "active")] == [
        ["staff@test.com", "driver@test.com", "contact@example.com"]
    ]
    assert notices_of(world.staff, world.org) == ["active"]


def test_denial_of_a_hidden_request_still_reaches_the_requester_and_the_contact(world, mock_redis_queue):
    reservation = world.reservation(status="denied", contact_email="contact@example.com")

    notify(world, reservation, "denied")

    assert [job[2] for job in email_jobs(mock_redis_queue, "denied")] == [
        ["staff@test.com", "contact@example.com"]
    ]
    assert notices_of(world.staff, world.org) == ["denied"]
