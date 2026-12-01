"""ผู้ขอเห็นรถและพนักงานขับรถที่จัดให้เมื่อเหลือไม่เกิน 3 วันทำการก่อนวันออกเดินทาง

ผู้จัดรถ ผู้อนุมัติของกอง admin และ พขร. ของงานเห็นทันที ส่วนผู้ขอ (และสมาชิกอื่น) เห็นเมื่อถึงวันเปิดเผย
"""

import datetime
from unittest.mock import MagicMock, patch

import pytest
from lxml import html as lxml_html

from kampan import models, utils
from kampan.utils import car_reservation_flow as flow
from kampan.web import redis_rq

BASE = "/car_reservation"
# 2031-01-10 เป็นวันศุกร์
FRIDAY = datetime.datetime(2031, 1, 10, 8, 30)


@pytest.fixture(autouse=True)
def mock_redis_queue():
    mock_q = MagicMock()
    with patch.object(redis_rq.redis_queue, "queue", mock_q, create=True):
        yield mock_q


@pytest.fixture
def world(app, create_org, create_user, assign_user_to_org, login_as, create_car):
    org = create_org("Reveal Org")
    org.enabled_modules = ["car_reservation"]
    org.enabled_roles = [key for key, _ in models.organizations.ORGANIZATION_ROLES]
    org.save()

    class Setup:
        pass

    s = Setup()
    s.app = app
    s.org = org
    s.staff = create_user("Staff", "Reveal")
    assign_user_to_org(s.staff, org, roles=["staff"])
    s.head = create_user("Head", "Reveal")
    assign_user_to_org(s.head, org, roles=["head"])
    s.dispatcher = create_user("Dispatcher", "Reveal")
    assign_user_to_org(s.dispatcher, org, roles=["dispatcher"])
    s.director = create_user("Director", "Reveal")
    assign_user_to_org(s.director, org, roles=["physical_director"])
    s.driver = create_user("Driver", "Reveal")
    assign_user_to_org(s.driver, org, roles=["driver"])
    s.car = create_car(org, "กก 1234", vehicle_type="ตู้")

    def client_for(user):
        return login_as(app.test_client(), user)

    s.client_for = client_for

    def reservation(departure=FRIDAY, **overrides):
        fields = dict(
            organization=org,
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
            extra_travelers="นายผู้ร่วม เดินทาง",
            audit_logs=[
                models.car_reservations.ReservationAuditLog(
                    action="approved",
                    actor=s.dispatcher,
                    step_key="dispatcher",
                    comment="จัดรถ กก 1234 พนักงานขับรถ Driver Reveal",
                    changes=[
                        models.car_reservations.FieldChange(
                            field="car_1", label="รถ", old="-", new="กก 1234"
                        ),
                        models.car_reservations.FieldChange(
                            field="driver_1", label="พนักงานขับรถ", old="-", new="Driver Reveal"
                        ),
                    ],
                )
            ],
        )
        fields.update(overrides)
        return models.CarReservation(**fields).save()

    s.reservation = reservation
    return s


def soon():
    """วันออกเดินทางพรุ่งนี้: อยู่ในช่วง 3 วันทำการแน่นอน"""
    return datetime.datetime.combine(
        datetime.date.today() + datetime.timedelta(days=1), datetime.time(8, 30)
    )


# ---------- วันเปิดเผย ----------


def test_reveal_date_is_the_first_day_with_at_most_three_business_days_left(world):
    reservation = world.reservation()

    assert flow.assignment_reveal_date(reservation) == datetime.date(2031, 1, 7)


def test_reveal_date_skips_weekends(world):
    monday = datetime.datetime(2031, 1, 13, 8, 30)

    assert flow.assignment_reveal_date(world.reservation(departure=monday)) == datetime.date(2031, 1, 8)


# ---------- ใครเห็น ----------


def test_requester_does_not_see_the_assignment_before_the_reveal_date(world):
    reservation = world.reservation()

    assert not flow.can_see_assignment(reservation, world.staff, today=datetime.date(2031, 1, 6))
    assert flow.can_see_assignment(reservation, world.staff, today=datetime.date(2031, 1, 7))


@pytest.mark.parametrize("who", ["dispatcher", "director", "driver"])
def test_fleet_staff_and_the_assigned_driver_see_it_right_away(world, who):
    reservation = world.reservation()

    assert flow.can_see_assignment(reservation, getattr(world, who), today=datetime.date(2031, 1, 1))


def test_division_head_waits_like_the_requester(world):
    assert not flow.can_see_assignment(world.reservation(), world.head, today=datetime.date(2031, 1, 1))


def test_completed_trips_are_always_visible(world):
    reservation = world.reservation(status="completed")

    assert flow.can_see_assignment(reservation, world.staff, today=datetime.date(2031, 1, 1))


# ---------- หน้ารายละเอียด ----------


def detail(world, user, reservation):
    response = world.client_for(user).get(
        f"{BASE}/requests/{reservation.id}?organization_id={world.org.id}"
    )
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.mark.usefixtures("progress_revealed")
def test_detail_hides_car_driver_and_travelers_from_the_requester_before_the_reveal_date(world):
    page = detail(world, world.staff, world.reservation())
    doc = lxml_html.fromstring(page)

    assert not doc.xpath('//*[@data-role="assigned-car"]')
    assert "กก 1234" not in page and "Driver Reveal" not in page
    assert "นายผู้ร่วม เดินทาง" not in page
    notice = doc.xpath('//*[@data-role="assignment-hidden"]')
    assert notice and "7 ม.ค. 2574" in notice[0].text_content()


@pytest.mark.usefixtures("progress_revealed")
def test_detail_audit_log_keeps_the_dispatch_entry_without_its_details_for_the_requester(world):
    doc = lxml_html.fromstring(detail(world, world.staff, world.reservation()))

    entries = doc.xpath('//*[@data-role="audit-log"]/li')
    assert len(entries) == 1
    assert not doc.xpath('//*[@data-role="audit-details"]')


def test_detail_shows_the_assignment_to_the_dispatcher_before_the_reveal_date(world):
    page = detail(world, world.dispatcher, world.reservation())

    assert "กก 1234" in page and "Driver Reveal" in page
    assert 'data-role="assignment-hidden"' not in page


def test_detail_hides_the_overtime_badge_from_the_requester_before_the_reveal_date(world):
    reservation = world.reservation(
        assignments=[models.CarAssignment(car=world.car, driver=world.driver, is_overtime=True)]
    )

    assert 'data-role="overtime-badge"' not in detail(world, world.staff, reservation)
    assert 'data-role="overtime-badge"' in detail(world, world.dispatcher, reservation)


def test_detail_shows_the_assignment_to_the_requester_within_three_business_days(world):
    page = detail(world, world.staff, world.reservation(departure=soon()))

    assert "กก 1234" in page and "Driver Reveal" in page


def test_detail_has_no_hidden_notice_before_dispatch(world):
    page = detail(world, world.staff, world.reservation(status="pending", current_step=1, assignments=[], audit_logs=[]))

    assert 'data-role="assignment-hidden"' not in page


# ---------- ใบพิมพ์ ----------


def test_paper_context_can_leave_the_assignment_blank(world):
    context = utils.car_reservation_paper.build_context(world.reservation(), hide_assignment=True)

    assert context["car_plate"] == ""
    assert context["driver_name"] == ""
    assert context["extra_travelers"] == ""


def paper_calls(world, user, reservation, monkeypatch):
    calls = []

    def fake_render(reservation, assignment=None, hide_assignment=False):
        calls.append(hide_assignment)
        return b"%PDF-1.4"

    monkeypatch.setattr(utils.car_reservation_paper, "render_pdf", fake_render)
    response = world.client_for(user).get(
        f"{BASE}/requests/{reservation.id}/paper?organization_id={world.org.id}"
    )
    assert response.status_code == 200
    return calls


def test_requester_paper_of_a_completed_request_has_the_assignment_even_before_the_reveal_date(
    world, monkeypatch
):
    # ใบขอออกได้เฉพาะคำขอที่ completed และคำขอที่ completed ไม่ซ่อนรถ/พขร. จากผู้ขออีกแล้ว
    reservation = world.reservation(status="completed")
    assert paper_calls(world, world.staff, reservation, monkeypatch) == [False]


def test_dispatcher_paper_has_the_assignment(world, monkeypatch):
    reservation = world.reservation(status="completed")
    assert paper_calls(world, world.dispatcher, reservation, monkeypatch) == [False]


# ---------- ปฏิทิน ----------


def calendar_titles(world, user):
    response = world.client_for(user).get(
        f"{BASE}/calendar/events?organization_id={world.org.id}"
    )
    return [event["title"] for event in response.get_json()]


def test_calendar_title_hides_the_plate_from_members_before_the_reveal_date(world):
    world.reservation()

    assert not any("กก 1234" in title for title in calendar_titles(world, world.staff))
    assert any("กก 1234" in title for title in calendar_titles(world, world.dispatcher))


def test_calendar_modal_hides_the_assignment_from_the_requester(world):
    reservation = world.reservation()
    response = world.client_for(world.staff).get(
        f"{BASE}/calendar/{reservation.id}/modal?organization_id={world.org.id}"
    )
    page = response.get_data(as_text=True)

    assert "กก 1234" not in page and "Driver Reveal" not in page


# ---------- อีเมล ----------


def email_jobs(mock_q, event):
    return [
        call.kwargs["args"]
        for call in mock_q.enqueue.call_args_list
        if call.args[0] is utils.car_reservation_email.send_car_reservation_email
        and call.kwargs["args"][1] == event
    ]


@pytest.mark.usefixtures("progress_revealed")
def test_active_email_to_the_requester_leaves_out_the_car_and_driver_before_the_reveal_date(
    world, mock_redis_queue
):
    reservation = world.reservation(contact_email="contact@example.com")

    with world.app.test_request_context():
        utils.car_reservation_email.notify(reservation, "active", actor=world.dispatcher)

    jobs = {tuple(job[2]): job[4] for job in email_jobs(mock_redis_queue, "active")}
    requester_vars = jobs[("staff@test.com", "contact@example.com")]
    assert requester_vars["car_plate"] == "" and requester_vars["driver_name"] == ""
    assert requester_vars["assignment_reveal_date"]
    driver_vars = jobs[("driver@test.com",)]
    assert driver_vars["car_plate"] == "กก 1234"


def test_active_email_is_one_job_within_three_business_days(world, mock_redis_queue):
    reservation = world.reservation(departure=soon())

    with world.app.test_request_context():
        utils.car_reservation_email.notify(reservation, "active", actor=world.dispatcher)

    jobs = email_jobs(mock_redis_queue, "active")
    assert len(jobs) == 1
    assert jobs[0][4]["car_plate"] == "กก 1234"


@pytest.mark.parametrize("status", ["cancelled", "denied"])
def test_finished_request_email_does_not_promise_a_reveal_date(world, mock_redis_queue, status):
    # คำขอที่ยกเลิก/ไม่อนุมัติแล้วจะไม่มีวันเปิดเผย: อีเมลไม่บอกว่า "จัดให้แล้ว แสดงในระบบตั้งแต่วันที่ ..."
    reservation = world.reservation(status=status)

    with world.app.test_request_context():
        utils.car_reservation_email.notify(reservation, status, actor=world.dispatcher)

    jobs = email_jobs(mock_redis_queue, status)
    assert len(jobs) == 1
    assert jobs[0][4]["assignment_reveal_date"] == ""
