"""สถิติของระบบจองรถ: dashboard ภาระงานพนักงานขับรถ (ผู้จัดรถและผู้บริหาร) และสรุปงานของ พขร. เอง"""

import datetime
import json
import re

import pytest
from lxml import html as lxml_html

from kampan import models

DRIVERS_URL = "/car_reservation/stats/drivers"
SUMMARY_URL = "/car_reservation/tasks/summary"

HOUR = datetime.timedelta(hours=1)
DAY = datetime.timedelta(days=1)


@pytest.fixture
def world(app, create_org, create_user, assign_user_to_org, login_as, create_car):
    org = create_org("Stats Org")
    org.enabled_modules = ["car_reservation"]
    org.enabled_roles = [key for key, _ in models.organizations.ORGANIZATION_ROLES]
    org.save()

    class Setup:
        pass

    s = Setup()
    s.org = org
    s.requester = create_user("Requester", "Stats")
    assign_user_to_org(s.requester, org, roles=["staff"])
    s.driver = create_user("Alpha", "Driver")
    assign_user_to_org(s.driver, org, roles=["driver"])
    s.other_driver = create_user("Bravo", "Driver")
    assign_user_to_org(s.other_driver, org, roles=["driver"])
    s.org_admin = create_user("OrgAdmin", "Stats")
    assign_user_to_org(s.org_admin, org, roles=["admin"])
    s.managers = {}
    for key in (
        "dispatcher",
        "vehicle_unit_head",
        "strategy_head",
        "physical_director",
    ):
        s.managers[key] = create_user(f"M{key.title().replace('_', '')}", "Stats")
        assign_user_to_org(s.managers[key], org, roles=[key])
    s.car = create_car(org, "กก 1234", vehicle_type="เก๋ง")

    s.client_for = lambda user: login_as(app.test_client(), user)
    s.url = lambda path, **query: (
        f"{path}?organization_id={org.id}"
        + "".join(f"&{key}={value}" for key, value in query.items())
    )

    def job(driver, departure, hours, status="completed", mileage=None, car=None, **extra):
        """งานของ driver ออกเดินทาง departure กลับหลัง hours ชม. (mileage = (กม. ออก, กม. กลับ))

        is_overtime/started_at/completed_at เป็นของชุด (assignment) ที่เหลือเป็นของคำขอ
        """
        assignment_fields = {
            key: extra.pop(key)
            for key in ("is_overtime", "started_at", "completed_at")
            if key in extra
        }
        extra = {"request_type": "domestic", **extra}
        reservation = models.CarReservation(
            organization=org,
            creator=s.requester,
            province_scope="in_province",
            location="กรุงเทพฯ",
            request_reason="ประชุม",
            departure_datetime=departure,
            return_datetime=departure + hours * HOUR,
            status=status,
            route_snapshot=["supervisor", "dispatcher"],
            current_step=2,
            **extra,
        )
        assignment = models.CarAssignment(car=car or s.car, driver=driver, **assignment_fields)
        if mileage:
            assignment.last_mileage_before, assignment.last_mileage = mileage
        reservation.assignments = [assignment]
        return reservation.save()

    s.job = job
    return s


def span(days_back=40, end=None):
    """query ช่วงวันที่ [วันนี้ - days_back, end (ไม่ระบุ = วันนี้)] สำหรับงานที่สร้างย้อนหลังจากเวลาที่รันเทสต์

    ใช้แทนช่วงเริ่มต้น (เดือนนี้) ที่ขึ้นกับว่าวันนี้อยู่วันไหนของเดือน
    """
    today = datetime.date.today()
    return {
        "start_date": (today - datetime.timedelta(days=days_back)).isoformat(),
        "end_date": (end or today).isoformat(),
    }


def rows_of(response):
    """{ชื่อ พขร.: {ชื่อฟิลด์: ค่าข้อความ}} จากแถว data-role=driver-row ของตาราง"""
    html = response.get_data(as_text=True)
    rows = {}
    for row in re.findall(r'<tr[^>]*data-role="driver-row".*?</tr>', html, re.S):
        name = re.search(r'data-field="name">\s*(.*?)\s*<', row, re.S).group(1)
        rows[name] = dict(re.findall(r'data-field="(\w+)">\s*([^<\s]*)\s*<', row))
    return rows


def give_alpha_jobs_in_three_periods(world):
    now = datetime.datetime.now()
    # สัปดาห์นี้: ในเวลา 3 ชม. (ตามเวลากลับของใบขอ) วิ่ง 60 กม.
    world.job(world.driver, now - 2 * DAY, 3, mileage=(100, 160))
    # เดือนนี้: OT 4 ชม. (ตามเวลาเริ่ม/ปิดงานจริง) วิ่ง 40 กม.
    world.job(
        world.driver,
        now - 10 * DAY,
        1,
        mileage=(160, 200),
        is_overtime=True,
        started_at=now - 10 * DAY,
        completed_at=now - 10 * DAY + 4 * HOUR,
    )
    # ปีนี้: ในเวลา 2 ชม. วิ่ง 500 กม.
    world.job(world.driver, now - 60 * DAY, 2, mileage=(200, 700))
    # งานข้างหน้า 1 งาน (active) ไม่นับเป็นงานที่ทำแล้ว
    world.job(world.driver, now + 3 * DAY, 2, status="active")


@pytest.mark.parametrize(
    "days_back, expected",
    [
        (3, {"in_hours": "1", "ot": "0", "hours": "3.0", "km": "60"}),
        (20, {"in_hours": "1", "ot": "1", "hours": "7.0", "km": "100"}),
        (90, {"in_hours": "2", "ot": "1", "hours": "9.0", "km": "600"}),
    ],
)
def test_dispatcher_sees_each_drivers_workload_for_the_chosen_date_range(
    world, days_back, expected
):
    give_alpha_jobs_in_three_periods(world)

    response = world.client_for(world.managers["dispatcher"]).get(
        world.url(DRIVERS_URL, **span(days_back))
    )

    assert response.status_code == 200
    rows = rows_of(response)
    # งานข้างหน้า 2 ชม. นับเป็นชั่วโมงที่จองไว้ ไม่ปนกับชั่วโมงรวมที่ทำแล้ว และไม่ขึ้นกับช่วงที่เลือก
    # (คอลัมน์วันหยุด/ค้างคืนของ Alpha ขึ้นกับวันและเวลาที่รันเทสต์ จึงตรวจแยกในเทสต์ที่ใช้วันตายตัว)
    alpha = {key: rows["Alpha Driver"][key] for key in (*expected, "upcoming", "upcoming_hours")}
    assert alpha == {**expected, "upcoming": "1", "upcoming_hours": "2.0"}
    assert rows["Bravo Driver"] == {
        "in_hours": "0",
        "ot": "0",
        "hours": "0.0",
        "ot_hours": "0.0",
        "km": "0",
        "off_day": "0",
        "overnight": "0",
        "upcoming": "0",
        "upcoming_hours": "0.0",
    }


def test_driver_filter_narrows_the_table_to_one_driver(world):
    give_alpha_jobs_in_three_periods(world)

    response = world.client_for(world.managers["dispatcher"]).get(
        world.url(DRIVERS_URL, driver=world.other_driver.id)
    )

    assert list(rows_of(response)) == ["Bravo Driver"]


def filter_form_of(world, **query):
    response = world.client_for(world.managers["dispatcher"]).get(
        world.url(DRIVERS_URL, **query)
    )
    assert response.status_code == 200
    doc = lxml_html.fromstring(response.get_data(as_text=True))
    (form,) = doc.xpath("//form[@data-role='driver-filter']")
    return form


def test_driver_filter_is_a_wtforms_get_form_that_keeps_the_selected_driver_and_range(
    world,
):
    form = filter_form_of(
        world, driver=world.other_driver.id, start_date="2026-03-05", end_date="2026-03-20"
    )

    assert form.get("method") == "get"
    # ช่อง พขร. เป็น dropdown แบบค้นหาได้ (hidden input เก็บค่า) เลือกแล้วส่งฟอร์มทันที
    assert len(form.xpath(".//*[@data-dropdown-select]")) == 4  # พขร. + ประเภทรถ + ประเภทงาน + สถานะตอนนี้
    (dropdown,) = form.xpath(".//*[@data-dropdown-select][.//input[@name='driver']]")
    assert dropdown.get("data-submit-on-change") is not None
    assert dropdown.xpath(".//input[contains(@class,'dd-search-input')]")  # มีช่องค้นหา
    assert form.xpath(".//legend[contains(., 'พนักงานขับรถ')]")
    options = {
        b.get("data-value"): b.get("aria-selected") == "true"
        for b in dropdown.xpath(".//button[@role='option']")
    }
    assert options[""] is False
    assert options[str(world.other_driver.id)] is True
    assert len(options) == 3  # ทุกคน + พขร. 2 คน
    hidden = {i.get("name"): (i.get("id"), i.get("value")) for i in form.xpath(".//input[@type='hidden']")}
    assert hidden == {
        "organization_id": ("organization_id", str(world.org.id)),
        "start_date": ("start_date", "2026-03-05"),
        "end_date": ("end_date", "2026-03-20"),
        "driver": ("driver", str(world.other_driver.id)),
        "vehicle_type": ("vehicle_type", ""),
        "request_type": ("request_type", ""),
        "availability": ("availability", ""),
    }
    assert not form.xpath(".//select")  # ไม่ใช้ <select> ของเบราว์เซอร์แล้ว


@pytest.mark.parametrize(
    "role", ["dispatcher", "vehicle_unit_head", "strategy_head", "physical_director"]
)
def test_dispatcher_and_executives_may_open_the_driver_dashboard(world, role):
    response = world.client_for(world.managers[role]).get(world.url(DRIVERS_URL))

    assert response.status_code == 200


@pytest.mark.parametrize("who", ["driver", "requester"])
def test_drivers_and_requesters_are_refused_the_driver_dashboard(world, who):
    give_alpha_jobs_in_three_periods(world)

    response = world.client_for(getattr(world, who)).get(world.url(DRIVERS_URL))

    assert response.status_code in (302, 403)
    assert "Alpha Driver" not in response.get_data(as_text=True)


def test_sidebar_offers_the_dashboard_to_the_dispatcher_but_not_to_a_requester(world):
    dashboard_href = f"{DRIVERS_URL}?organization_id={world.org.id}"
    page = world.url("/car_reservation/requests/")

    for_dispatcher = world.client_for(world.managers["dispatcher"]).get(page)
    for_requester = world.client_for(world.requester).get(page)

    assert dashboard_href in for_dispatcher.get_data(as_text=True)
    assert DRIVERS_URL not in for_requester.get_data(as_text=True)


def test_dispatch_page_links_to_the_driver_dashboard(world):
    pending = world.job(world.driver, datetime.datetime.now() + 20 * DAY, 4, status="pending")
    pending.current_step = 1
    pending.save()

    html = (
        world.client_for(world.managers["dispatcher"])
        .get(f"/car_reservation/requests/{pending.id}?organization_id={world.org.id}")
        .get_data(as_text=True)
    )

    link = re.search(r'<a href="([^"]*)"[^>]*data-role="workload-dashboard-link"', html)
    assert link.group(1) == f"{DRIVERS_URL}?organization_id={world.org.id}"


def month_start():
    today = datetime.date.today()
    return datetime.datetime(today.year, today.month, 1)


def test_driver_summary_shows_only_their_own_counts_for_the_current_month(world):
    start = month_start()
    # Alpha เดือนนี้: ในเวลา 2 ชม. 30 กม. + OT 3 ชม. 20 กม. = 5.0 ชม. 50 กม.
    world.job(world.driver, start, 2, mileage=(1000, 1030))
    world.job(
        world.driver, start, 1, mileage=(1030, 1050), is_overtime=True,
        started_at=start, completed_at=start + 3 * HOUR,
    )
    # ไม่นับ: เดือนก่อน
    world.job(world.driver, start - DAY, 6, mileage=(0, 400))
    # ของคนขับคนอื่น (ต้องไม่โผล่)
    world.job(world.other_driver, start, 7, mileage=(2000, 2777))

    response = world.client_for(world.driver).get(world.url(SUMMARY_URL))

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    figures = dict(re.findall(r'data-stat="(\w+)">\s*([^<\s]*)\s*<', html))
    assert figures == {"in_hours": "1", "ot": "1", "hours": "5.0", "km": "50"}
    assert "777" not in html


@pytest.mark.parametrize("who", ["requester", "org_admin"])
def test_non_drivers_are_refused_the_driver_summary(world, who):
    response = world.client_for(getattr(world, who)).get(world.url(SUMMARY_URL))

    assert response.status_code in (302, 403)


def test_task_list_links_to_the_driver_summary(world):
    html = world.client_for(world.driver).get(world.url("/car_reservation/tasks/")).get_data(as_text=True)

    assert f"{SUMMARY_URL}?organization_id={world.org.id}" in html


def driver_page(world, user, driver, **query):
    return world.client_for(user).get(world.url(f"{DRIVERS_URL}/{driver.id}", **query))


def test_each_row_links_to_that_drivers_own_dashboard(world):
    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    html = response.get_data(as_text=True)
    assert f"{DRIVERS_URL}/{world.driver.id}?" in html
    assert f"{DRIVERS_URL}/{world.other_driver.id}?" in html


def test_driver_dashboard_shows_the_same_numbers_as_the_table_and_lists_the_jobs(world):
    give_alpha_jobs_in_three_periods(world)

    html = driver_page(
        world, world.managers["dispatcher"], world.driver, **span(20)
    ).get_data(as_text=True)

    fields = dict(re.findall(r'data-field="([\w-]+)">\s*([^<\s]*)\s*<', html))
    assert fields["jobs"] == "2"  # เดือนนี้: ในเวลา 1 + OT 1
    assert fields["hours"] == "7.0"
    assert fields["upcoming"] == "1"
    assert html.count('data-role="done-job"') == 2
    assert html.count('data-role="upcoming-job"') == 1


def test_driver_dashboard_shows_feedback_of_their_jobs_and_links_admins_to_the_form(
    world, create_feedback_template, create_feedback_response, make_question, make_answer
):
    now = datetime.datetime.now()
    rated = world.job(world.driver, now - 2 * DAY, 3, mileage=(100, 160))
    question = make_question("score")
    template = create_feedback_template(world.org, [world.car], questions=[question])
    for score in (4, 5):
        create_feedback_response(
            template, world.car, car_reservation=rated, answers=[make_answer(question, score=score)]
        )

    as_dispatcher = driver_page(world, world.managers["dispatcher"], world.driver, **span()).get_data(as_text=True)
    as_admin = driver_page(world, world.org_admin, world.driver, **span()).get_data(as_text=True)

    assert re.search(r'data-field="average-score">\s*4\.50\s*<', as_dispatcher)
    assert "2 ผลตอบรับ" in as_dispatcher
    # หน้าผลแบบประเมินเปิดได้เฉพาะ admin จึงไม่ส่งลิงก์ให้ผู้จัดรถ
    assert 'data-role="open-feedback"' not in as_dispatcher
    assert f"/car_reservation/feedback/{template.id}/view?" in as_admin
    assert f"car_reservation_id={rated.id}" in as_admin


def test_feedback_joins_the_drivers_dashboard_on_the_reservation_and_car_pair(
    world, create_car, create_feedback_template, create_feedback_response, make_question, make_answer
):
    """คำขอ 2 คัน: ผลประเมินของรถ B ไม่ไปโผล่ที่งานของ พขร. ชุดรถ A"""
    now = datetime.datetime.now()
    second_car = create_car(world.org, "ขข 9999")
    trip = world.job(world.driver, now - 2 * DAY, 3, mileage=(100, 160))
    trip.assignments.append(
        models.CarAssignment(
            car=second_car, driver=world.other_driver, last_mileage_before=10, last_mileage=95
        )
    )
    trip.save()
    question = make_question("score")
    template = create_feedback_template(world.org, [world.car, second_car], questions=[question])
    for car, score in ((world.car, 5), (second_car, 1), (second_car, 1)):
        create_feedback_response(
            template, car, car_reservation=trip, answers=[make_answer(question, score=score)]
        )

    alpha = driver_page(world, world.org_admin, world.driver, **span()).get_data(as_text=True)
    bravo = driver_page(world, world.org_admin, world.other_driver, **span()).get_data(as_text=True)

    assert "1 ผลตอบรับ" in alpha and "2 ผลตอบรับ" not in alpha
    assert re.search(r'data-field="average-score">\s*5\.00\s*<', alpha)
    assert f"car_id={world.car.id}" in alpha and f"car_id={second_car.id}" not in alpha
    assert "2 ผลตอบรับ" in bravo
    assert re.search(r'data-field="average-score">\s*1\.00\s*<', bravo)
    assert f"car_id={second_car.id}" in bravo
    # แถวงานแสดงรถและระยะทางของชุดตัวเอง
    assert "ขข 9999" in bravo and "กก 1234" not in bravo
    assert "<td class=\"text-right tabular-nums\">85</td>" in bravo


def test_feedback_by_job_keys_responses_by_reservation_and_car(
    world, create_car, create_feedback_template, create_feedback_response, make_question, make_answer
):
    from kampan.utils import car_reservation_flow as flow
    from kampan.web.views.car_reservation import stats

    now = datetime.datetime.now()
    second_car = create_car(world.org, "ขข 9999")
    trip = world.job(world.driver, now - DAY, 2)
    trip.assignments.append(models.CarAssignment(car=second_car, driver=world.other_driver))
    trip.save()
    question = make_question("score")
    template = create_feedback_template(world.org, [world.car, second_car], questions=[question])
    create_feedback_response(
        template, second_car, car_reservation=trip, answers=[make_answer(question, score=3)]
    )
    done, _ = flow.driver_jobs(world.org, world.driver, now=now, since=now - 7 * DAY)

    per_job, overall = stats.feedback_by_job(world.org, done)

    assert per_job == {}  # รถ A ของคำขอนี้ยังไม่มีผลประเมิน แม้รถ B จะมี
    assert overall is None


def test_driver_dashboard_is_404_for_someone_who_is_not_a_driver(world):
    response = driver_page(world, world.managers["dispatcher"], world.requester)

    assert response.status_code == 404


@pytest.mark.parametrize("who", ["driver", "requester"])
def test_drivers_and_requesters_are_refused_a_drivers_dashboard(world, who):
    give_alpha_jobs_in_three_periods(world)

    response = driver_page(world, getattr(world, who), world.driver)

    assert response.status_code in (302, 403)
    assert 'data-role="done-job"' not in response.get_data(as_text=True)


# ---------------------------------------------------------------------------
# ภาระงานเพิ่มเติม (OT ชั่วโมง / วันหยุด / ค้างคืน) และกราฟเทียบค่าเฉลี่ยทีม
# ---------------------------------------------------------------------------

from kampan.utils import car_reservation_flow as flow  # noqa: E402
from kampan.web.views.car_reservation import stats as stats_view  # noqa: E402


def next_weekday(weekday, days_back=10):
    """วันที่ล่าสุดที่เป็นวันนั้นของสัปดาห์ (0=จันทร์) ย้อนไปอย่างน้อย 1 วัน เวลา 10:00"""
    day = datetime.datetime.combine(datetime.date.today(), datetime.time(10))
    day -= DAY
    while day.weekday() != weekday:
        day -= DAY
    return day


def workload_of(world, driver, days=30):
    now = datetime.datetime.now()
    return next(
        row
        for row in flow.driver_workload(
            world.org, now=now, window_start=now, window_end=now, days=days
        )
        if row.driver.id == driver.id
    )


def test_driver_workload_sums_ot_hours_only_from_overtime_jobs(world):
    start = next_weekday(1)  # วันอังคาร
    world.job(world.driver, start, 2)
    world.job(
        world.driver, start, 1, is_overtime=True,
        started_at=start, completed_at=start + 4 * HOUR,
    )
    world.job(world.driver, start, 1, is_overtime=True)  # ไม่มีเวลาจริง ใช้เวลาตามใบขอ 1 ชม.

    row = workload_of(world, world.driver)

    assert row.ot_jobs == 2
    assert row.ot_hours == 5.0
    assert row.hours == 7.0
    assert row.trips == 3


def test_driver_workload_counts_weekend_and_org_holiday_jobs(world, create_org):
    saturday = next_weekday(5)
    tuesday = next_weekday(1)
    wednesday = next_weekday(2)
    world.job(world.driver, saturday, 2)
    world.job(world.driver, tuesday, 2)
    world.job(world.driver, wednesday, 2)  # วันธรรมดา แต่เป็นวันหยุดของ org
    models.CarHoliday(organization=world.org, date=wednesday.date(), name="วันหยุดพิเศษ").save()
    # วันหยุดของ org อื่นไม่นับ
    other = create_org("Other Org")
    models.CarHoliday(organization=other, date=tuesday.date(), name="อื่น").save()

    row = workload_of(world, world.driver)

    assert row.off_day_jobs == 2
    assert row.in_hours_jobs == 3


def test_driver_workload_counts_overnight_jobs_by_the_return_date(world):
    start = next_weekday(1)
    world.job(world.driver, start, 3)  # 10:00 -> 13:00 วันเดียว
    world.job(world.driver, start, 20)  # ใบขอกลับวันถัดไป
    # ปิดงานจริงวันถัดไป แม้ใบขอระบุกลับวันเดียวกัน
    world.job(
        world.driver, start, 2, started_at=start, completed_at=start + 1 * DAY,
    )

    row = workload_of(world, world.driver)

    assert row.overnight_jobs == 2


def test_driver_workload_fetches_holidays_once_for_all_jobs(world, monkeypatch):
    for offset in range(5):
        world.job(world.driver, next_weekday(1) - offset * 7 * DAY, 2)
    calls = []
    real_objects = models.CarHoliday.__dict__["objects"]

    class Counting:
        def __get__(self, instance, owner):
            calls.append(1)
            return real_objects.__get__(instance, owner)

    monkeypatch.setattr(models.CarHoliday, "objects", Counting())

    workload_of(world, world.driver, days=365)

    assert len(calls) == 1


def make_rows(**per_driver):
    """DriverWorkload ปลอมจาก {ชื่อ: {ฟิลด์: ค่า}} (ไม่ใช้ DB)"""
    class Stub:
        def __init__(self, name):
            self.id = name

        def get_name(self):
            return self.id

    return [
        flow.DriverWorkload(driver=Stub(name), **fields) for name, fields in per_driver.items()
    ]


def test_fairness_computes_team_averages_and_the_top_driver_per_headline_metric():
    rows = make_rows(
        A={"in_hours_jobs": 3, "hours": 10.0, "ot_hours": 0.0, "km": 100},
        B={"in_hours_jobs": 1, "ot_jobs": 1, "hours": 6.0, "ot_hours": 4.0, "km": 300},
        C={"in_hours_jobs": 2, "hours": 2.0, "ot_hours": 0.0, "km": 200},
    )

    result = stats_view.fairness(rows)

    assert result.averages == {"hours": 6.0, "ot_hours": pytest.approx(4 / 3), "km": 200.0, "trips": pytest.approx(7 / 3)}
    assert result.tops["hours"].driver.id == "A"
    assert result.tops["ot_hours"].driver.id == "B"
    assert result.tops["km"].driver.id == "B"


def test_fairness_has_no_top_driver_when_every_value_is_zero_and_ties_go_to_the_first():
    assert stats_view.fairness(make_rows(A={}, B={})).tops == {
        "hours": None,
        "ot_hours": None,
        "km": None,
    }
    tied = make_rows(A={"km": 50}, B={"km": 50})
    assert stats_view.fairness(tied).tops["km"].driver.id == "A"


def series_of(result):
    """{id พขร.: {ชุด: (value, percent)}} ของ bars"""
    return {
        bar.row.driver.id: {key: (point.value, point.percent) for key, point in bar.series.items()}
        for bar in result.bars
    }


def test_fairness_gives_every_driver_four_series_with_percent_against_the_team_average():
    rows = make_rows(
        A={"in_hours_jobs": 1, "hours": 2.0, "km": 100},
        B={"in_hours_jobs": 2, "hours": 6.0, "km": 100},
        C={"in_hours_jobs": 3, "ot_jobs": 1, "hours": 10.0, "ot_hours": 4.0, "km": 100},
    )

    result = stats_view.fairness(rows)

    assert [key for key, *_ in stats_view.METRICS] == ["hours", "ot_hours", "km", "trips"]
    assert all(list(bar.series) == ["hours", "ot_hours", "km", "trips"] for bar in result.bars)
    series = series_of(result)
    # เฉลี่ยทีม: hours 6, ot_hours 4/3, km 100, trips (1+2+4)/3
    assert series["A"] == {
        "hours": (2.0, -67), "ot_hours": (0.0, -100), "km": (100, 0), "trips": (1, -57),
    }
    assert series["B"]["hours"] == (6.0, 0) and series["B"]["trips"] == (2, -14)
    assert series["C"] == {
        "hours": (10.0, 67), "ot_hours": (4.0, 200), "km": (100, 0), "trips": (4, 71),
    }


def test_fairness_scales_every_bar_by_one_global_largest_percent_across_all_series():
    rows = make_rows(
        A={"in_hours_jobs": 1, "hours": 2.0, "km": 0},
        B={"in_hours_jobs": 1, "hours": 6.0, "km": 100},
        C={"in_hours_jobs": 1, "ot_jobs": 1, "hours": 10.0, "ot_hours": 4.0, "km": 200},
    )

    result = stats_view.fairness(rows)

    by_name = {bar.row.driver.id: bar.series for bar in result.bars}
    # ค่าสูงสุดของทั้งกราฟคือ OT ของ C = +200% => ความกว้าง 100; ชุดอื่นสเกลตามเทียบกับ 200 ไม่ใช่ของตัวเอง
    assert by_name["C"]["ot_hours"].percent == 200 and by_name["C"]["ot_hours"].width == 100
    assert by_name["C"]["hours"].percent == 67 and by_name["C"]["hours"].width == pytest.approx(33.5)
    assert by_name["A"]["km"].percent == -100 and by_name["A"]["km"].width == 50
    assert by_name["B"]["hours"].width == 0


def test_fairness_orders_rows_by_the_summed_percent_and_recommends_the_lowest_when_there_is_a_gap():
    rows = make_rows(
        A={"in_hours_jobs": 1, "hours": 2.0, "km": 50},
        B={"in_hours_jobs": 2, "hours": 6.0, "km": 100},
        C={"in_hours_jobs": 3, "hours": 10.0, "km": 150},
    )

    result = stats_view.fairness(rows)

    assert [bar.row.driver.id for bar in result.bars] == ["C", "B", "A"]
    assert [bar.percent_sum for bar in result.bars] == sorted((bar.percent_sum for bar in result.bars), reverse=True)
    assert [bar.recommended for bar in result.bars] == [False, False, True]


def test_fairness_ties_keep_the_original_order_and_the_first_lowest_is_recommended():
    # A=B ทั้งคู่ต่ำสุด, C=D ทั้งคู่สูงสุด: เรียง C D A B (คงลำดับเดิมในกลุ่มที่เท่ากัน) แนะนำ A (แรกสุดตามลำดับเดิม)
    rows = make_rows(
        A={"in_hours_jobs": 1, "hours": 1.0},
        B={"in_hours_jobs": 1, "hours": 1.0},
        C={"in_hours_jobs": 3, "hours": 3.0},
        D={"in_hours_jobs": 3, "hours": 3.0},
    )

    result = stats_view.fairness(rows)

    assert [bar.row.driver.id for bar in result.bars] == ["C", "D", "A", "B"]
    assert {bar.row.driver.id for bar in result.bars if bar.recommended} == {"A"}


def test_fairness_recommends_nobody_when_every_row_has_the_same_sum():
    result = stats_view.fairness(make_rows(A={"km": 10}, B={"km": 10}))

    assert [bar.recommended for bar in result.bars] == [False, False]
    assert [bar.row.driver.id for bar in result.bars] == ["A", "B"]
    # A ต่ำที่ km แต่สูงที่ชั่วโมง (+33 และ -33) ผลรวมเท่ากัน (0) ก็ไม่แนะนำใคร แม้ตัวเลขดิบต่างกัน
    mixed = stats_view.fairness(make_rows(A={"km": 10, "hours": 2.0}, B={"km": 20, "hours": 1.0}))
    assert [bar.percent_sum for bar in mixed.bars] == [0, 0]
    assert [bar.recommended for bar in mixed.bars] == [False, False]


def test_fairness_with_a_single_driver_has_zero_percent_nothing_recommended_and_full_balance():
    result = stats_view.fairness(make_rows(A={"in_hours_jobs": 2, "hours": 5.0, "km": 40}))

    assert series_of(result) == {
        "A": {"hours": (5.0, 0), "ot_hours": (0.0, 0), "km": (40, 0), "trips": (2, 0)}
    }
    assert [bar.recommended for bar in result.bars] == [False]
    assert result.balance == 100


def test_fairness_with_a_zero_average_has_zero_percent_and_full_balance():
    result = stats_view.fairness(make_rows(A={}, B={}))

    assert all(point.percent == 0 and point.width == 0 for bar in result.bars for point in bar.series.values())
    assert [bar.recommended for bar in result.bars] == [False, False]
    assert result.balance == 100
    assert result.balance_label == "สมดุลดี"


def test_fairness_team_lists_every_driver_in_the_original_order_for_the_script():
    rows = make_rows(A={"hours": 2.0}, B={"hours": 6.0, "km": 10}, C={"hours": 10.0})

    result = stats_view.fairness(rows)

    assert [entry["id"] for entry in result.team] == ["A", "B", "C"]
    assert result.team[0]["percents"] == {"hours": -67, "ot_hours": 0, "km": -100, "trips": 0}
    assert result.team[1]["percents"]["km"] == 200


@pytest.mark.parametrize(
    "values, balance, label, badge",
    [
        ([10, 10, 10], 100, "สมดุลดี", "badge-success"),
        ([10, 12, 8], 84, "สมดุลดี", "badge-success"),  # stdev ประชากร 1.63 / mean 10
        ([10, 14, 6], 67, "เริ่มเหลื่อม", "badge-warning"),
        ([0, 0, 30], 0, "เหลื่อมมาก", "badge-error"),  # stdev 14.1 / mean 10 > 1 ตัดที่ 0
        ([20, 0], 0, "เหลื่อมมาก", "badge-error"),
        ([7], 100, "สมดุลดี", "badge-success"),  # คนเดียวไม่มีอะไรให้เทียบ
    ],
)
def test_fairness_balance_index_and_label_bands(values, balance, label, badge):
    rows = make_rows(**{f"D{i}": {"hours": float(value)} for i, value in enumerate(values)})

    result = stats_view.fairness(rows)

    assert (result.balance, result.balance_label, result.balance_badge) == (balance, label, badge)


def test_fairness_with_no_drivers_is_empty_and_balanced():
    result = stats_view.fairness([])

    assert result.bars == []
    assert result.balance == 100
    assert result.tops == {"hours": None, "ot_hours": None, "km": None}


def fairness_names(response):
    html = response.get_data(as_text=True)
    return [
        " ".join(name.text_content().split())
        for name in lxml_html.fromstring(html).xpath("//*[@data-role='fairness-row']//*[@data-field='name']")
    ]


def give_unequal_jobs(world):
    """Alpha: 5 ชม. 1 เที่ยว 10 กม. / Bravo: 2 ชม. 2 เที่ยว OT 2 ชม. 300 กม."""
    start = next_weekday(1)
    world.job(world.driver, start, 5, mileage=(0, 10))
    world.job(
        world.other_driver, start, 1, mileage=(0, 100), is_overtime=True,
        started_at=start, completed_at=start + 2 * HOUR,
    )
    world.job(world.other_driver, start - DAY, 0, mileage=(100, 300))


def test_page_shows_four_headline_cards_the_chart_rows_and_the_extra_columns(world):
    give_unequal_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(
        world.url(DRIVERS_URL, **span())
    )

    html = response.get_data(as_text=True)
    doc = lxml_html.fromstring(html)
    assert response.status_code == 200
    cards = {
        card.get("data-card"): " ".join(card.text_content().split())
        for card in doc.xpath("//*[@data-role='headline-stats']/div[@data-card]")
    }
    assert list(cards) == ["top-hours", "top-ot", "top-km", "balance"]
    assert "Alpha Driver" in cards["top-hours"] and "1 เที่ยว · 5.0 ชม." in cards["top-hours"]
    assert "Bravo Driver" in cards["top-ot"] and "2.0 ชม. (1 งาน)" in cards["top-ot"]
    assert "Bravo Driver" in cards["top-km"] and "300 กม." in cards["top-km"]
    assert "เฉลี่ยทีม 155 กม." in cards["top-km"]
    assert "%" in cards["balance"]
    assert set(fairness_names(response)) == {"Alpha Driver", "Bravo Driver"}
    assert len(doc.xpath("//*[@data-role='fairness-row']")) == 2
    assert "ต่ำกว่าเฉลี่ย" in html and doc.xpath("//*[@data-role='recommended']")
    rows = rows_of(response)
    assert rows["Bravo Driver"]["ot_hours"] == "2.0"
    assert rows["Alpha Driver"]["off_day"] == "0"
    assert rows["Alpha Driver"]["overnight"] == "0"


def test_headline_cards_show_a_dash_when_nobody_has_worked(world):
    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    names = [" ".join(n.text_content().split()) for n in doc.xpath("//*[@data-card]//*[@data-field='top-name']")]
    assert names == ["-", "-", "-"]
    assert not lxml_html.fromstring(response.get_data(as_text=True)).xpath("//*[@data-role='recommended']")
    lows = [" ".join(n.text_content().split()) for n in doc.xpath("//*[@data-card]//*[@data-field='low-name']")]
    assert lows == ["-", "-", "-"]  # ทุกคนเท่ากัน = ไม่มีคนน้อยสุดที่แตกต่าง


def test_fairness_bottoms_are_the_opposite_of_tops_with_a_count_of_tied_drivers():
    rows = make_rows(
        A={"hours": 10.0, "ot_hours": 4.0, "km": 100},
        B={"hours": 2.0, "ot_hours": 0.0, "km": 100},
        C={"hours": 6.0, "ot_hours": 0.0, "km": 100},
    )

    result = stats_view.fairness(rows)

    assert result.bottoms["hours"].row.driver.id == "B" and result.bottoms["hours"].others == 0
    # OT: B และ C เท่ากันที่ 0 ได้คนแรก พร้อมบอกว่าเท่ากันอีก 1 คน
    assert result.bottoms["ot_hours"].row.driver.id == "B" and result.bottoms["ot_hours"].others == 1
    assert result.bottoms["km"] is None  # ทุกคนเท่ากัน
    assert result.hours_gap == 8.0


def test_fairness_bottoms_need_at_least_two_drivers_and_a_real_gap():
    assert stats_view.fairness(make_rows(A={"hours": 5.0})).bottoms["hours"] is None
    assert stats_view.fairness(make_rows()).hours_gap == 0.0
    assert stats_view.fairness(make_rows(A={}, B={})).bottoms == {
        "hours": None, "ot_hours": None, "km": None,
    }


def test_page_shows_the_lowest_cards_opposite_the_headline_cards(world):
    give_unequal_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **span()))

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    cards = {
        card.get("data-card"): " ".join(card.text_content().split())
        for card in doc.xpath("//*[@data-role='lowest-stats']/div[@data-card]")
    }
    assert list(cards) == ["low-hours", "low-ot", "low-km", "hours-gap"]
    # Bravo ขับ 2 ชม. น้อยกว่า Alpha 5 ชม.; OT: Alpha ไม่มี OT เลย; ระยะทาง: Alpha 10 กม. ต่ำกว่า Bravo 300
    assert "Bravo Driver" in cards["low-hours"] and "2.0 ชม." in cards["low-hours"]
    assert "Alpha Driver" in cards["low-ot"] and "0.0 ชม." in cards["low-ot"]
    assert "Alpha Driver" in cards["low-km"] and "10 กม." in cards["low-km"]
    assert "3.0 ชม." in cards["hours-gap"]


def chart_rows(response):
    """[{id, name, recommended, series: {key: (percent, ข้อความ value, ความกว้างแท่ง)}}] ตามลำดับที่หน้าแสดง"""
    doc = lxml_html.fromstring(response.get_data(as_text=True))
    rows = []
    for li in doc.xpath("//*[@data-role='fairness-row']"):
        series = {}
        for line in li.xpath(".//*[@data-series]"):
            bar = line.xpath(".//*[@data-bar]")
            width = re.search(r"width: ([\d.]+)%", bar[0].get("style")).group(1) if bar else None
            series[line.get("data-series")] = (
                int(line.get("data-percent")),
                " ".join(line.xpath(".//*[@data-field='value']")[0].text_content().split()),
                float(width) * 2 if width else 0.0,
                bar[0].get("data-bar") if bar else None,
            )
        rows.append(
            {
                "id": li.get("data-driver-id"),
                "name": " ".join(li.xpath(".//*[@data-field='name']")[0].text_content().split()),
                "recommended": bool(li.xpath(".//*[@data-role='recommended']")),
                "series": series,
            }
        )
    return rows


def test_chart_renders_four_series_per_row_with_value_percent_and_one_global_scale(world):
    give_unequal_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **span()))

    rows = chart_rows(response)
    # Alpha: 5 ชม. 0 OT 10 กม. 1 เที่ยว / Bravo: 2 ชม. 2 OT 300 กม. 2 เที่ยว => เฉลี่ย 3.5 / 1 / 155 / 1.5
    # ผลรวม % ของ Bravo (+43 +100 +94 +33 ไม่ถูก: Bravo ชม.น้อยกว่า) คำนวณจากตัวเลขจริงด้านล่าง
    by_name = {row["name"]: row["series"] for row in rows}
    assert list(by_name["Alpha Driver"]) == ["hours", "ot_hours", "km", "trips"]
    assert by_name["Alpha Driver"]["hours"] == (43, "5.0 ชม.", 43.0, "over")
    assert by_name["Alpha Driver"]["ot_hours"] == (-100, "0.0 ชม.", 100.0, "under")
    assert by_name["Alpha Driver"]["km"] == (-94, "10 กม.", 94.0, "under")
    assert by_name["Alpha Driver"]["trips"] == (-33, "1 เที่ยว", 33.0, "under")
    assert by_name["Bravo Driver"]["hours"] == (-43, "2.0 ชม.", 43.0, "under")
    assert by_name["Bravo Driver"]["ot_hours"] == (100, "2.0 ชม.", 100.0, "over")
    assert by_name["Bravo Driver"]["km"] == (94, "300 กม.", 94.0, "over")
    assert by_name["Bravo Driver"]["trips"] == (33, "2 เที่ยว", 33.0, "over")
    html = response.get_data(as_text=True)
    assert "เฉลี่ยทีม (0%)" in html and "ต่ำกว่าเฉลี่ย" in html and "สูงกว่าเฉลี่ย" in html


def test_chart_orders_rows_by_the_mean_percent_and_recommends_the_lowest(world):
    give_unequal_jobs(world)

    rows = chart_rows(world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **span())))

    # ผลรวม % Alpha = 43-100-94-33 = -184, Bravo = +184 => Bravo (ภาระมากสุด) ขึ้นก่อน คนแนะนำคือ Alpha
    assert [row["name"] for row in rows] == ["Bravo Driver", "Alpha Driver"]
    assert [row["recommended"] for row in rows] == [False, True]


def test_chart_recommends_nobody_when_the_team_is_level(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    for driver in (world.driver, world.other_driver):
        world.job(driver, DT(2026, 3, 10, 9), 2, mileage=(0, 50))

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    rows = chart_rows(response)
    assert len(rows) == 2 and not any(row["recommended"] for row in rows)


def test_series_toggles_are_four_equal_buttons_all_pressed_by_default(world):
    doc = lxml_html.fromstring(
        world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL)).get_data(as_text=True)
    )

    (group,) = doc.xpath("//*[@data-role='series-toggles']")
    buttons = group.xpath("./button")
    assert [b.get("data-series") for b in buttons] == ["hours", "ot_hours", "km", "trips"]
    assert [" ".join(b.text_content().split()) for b in buttons] == [
        "ชั่วโมงขับ", "ชั่วโมง OT", "ระยะทาง", "จำนวนเที่ยว",
    ]
    assert all(b.get("aria-pressed") == "true" and b.get("type") == "button" for b in buttons)
    assert all({"btn", "btn-sm", "btn-neutral"} <= set(b.get("class").split()) for b in buttons)
    # ทุกปุ่มมีจุดสีของตัวเอง สีไม่ซ้ำกันและไม่ใช้สีที่เคยแปลว่าเกิน/ต่ำกว่าเฉลี่ย
    swatches = [b.xpath("./span")[0].get("class").split() for b in buttons]
    colors = [next(c for c in classes if c.startswith("bg-")) for classes in swatches]
    assert colors == ["bg-primary", "bg-secondary", "bg-accent", "bg-info"]


def test_each_series_bar_uses_its_series_colour(world):
    give_unequal_jobs(world)

    doc = lxml_html.fromstring(
        world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **span())).get_data(as_text=True)
    )

    expected = {"hours": "bg-primary", "ot_hours": "bg-secondary", "km": "bg-accent", "trips": "bg-info"}
    for key, color in expected.items():
        bars = doc.xpath(f"//*[@data-role='fairness-row']//*[@data-series='{key}']//*[@data-bar]")
        assert bars and all(color in bar.get("class").split() for bar in bars)


def test_an_old_metric_param_is_ignored_and_the_page_still_renders(world):
    give_unequal_jobs(world)
    dispatcher = world.client_for(world.managers["dispatcher"])

    plain = dispatcher.get(world.url(DRIVERS_URL, **span()))
    old = dispatcher.get(world.url(DRIVERS_URL, metric="km", **span()))

    assert old.status_code == 200
    assert fairness_names(old) == fairness_names(plain)
    html = old.get_data(as_text=True)
    assert "metric-tabs" not in html and 'name="metric"' not in html and "metric=" not in html


def test_chart_embeds_the_whole_team_percents_for_the_script(world):
    give_unequal_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(
        world.url(DRIVERS_URL, driver=world.driver.id, **span())
    )

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    (rows,) = doc.xpath("//*[@data-role='fairness-rows']")
    team = json.loads(rows.get("data-team"))
    assert sorted(entry["id"] for entry in team) == sorted([str(world.driver.id), str(world.other_driver.id)])
    alpha = next(entry for entry in team if entry["id"] == str(world.driver.id))
    assert alpha["percents"] == {"hours": 43, "ot_hours": -100, "km": -94, "trips": -33}


def test_filtering_to_one_driver_still_compares_against_the_team_average(world):
    give_unequal_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(
        world.url(DRIVERS_URL, driver=world.driver.id, **span())
    )

    rows = chart_rows(response)
    assert [row["name"] for row in rows] == ["Alpha Driver"]
    # km: Alpha 10, Bravo 300 => เฉลี่ยทีม 155 (ไม่ใช่ 10 ของคนที่กรอง) Alpha = -94%; สเกลก็ของทั้งทีม (OT -100 = เต็ม)
    assert rows[0]["series"]["km"][0] == -94
    assert rows[0]["series"]["km"][2] == 94.0
    assert rows[0]["series"]["ot_hours"][2] == 100.0
    assert rows[0]["recommended"] is True  # Alpha ต่ำสุดของทั้งทีม


# ---------------------------------------------------------------------------
# ตัวกรองช่วงวันที่ (แทนแท็บ 1 สัปดาห์ / 1 เดือน / 1 ปี) ใช้เวลาตายตัวผ่าน stats_view._now
# ---------------------------------------------------------------------------

from urllib.parse import parse_qs, urlparse  # noqa: E402

D = datetime.date
DT = datetime.datetime


@pytest.mark.parametrize(
    "today, offset, expected",
    [
        (D(2026, 3, 15), 0, (D(2026, 3, 1), D(2026, 3, 31))),
        (D(2026, 3, 15), -1, (D(2026, 2, 1), D(2026, 2, 28))),
        (D(2028, 3, 1), -1, (D(2028, 2, 1), D(2028, 2, 29))),  # ปีอธิกสุรทิน
        (D(2026, 1, 10), -1, (D(2025, 12, 1), D(2025, 12, 31))),  # มกราคม -> ธันวาคมปีก่อน
        (D(2026, 12, 31), 0, (D(2026, 12, 1), D(2026, 12, 31))),
        (D(2026, 12, 31), 1, (D(2027, 1, 1), D(2027, 1, 31))),
        (D(2026, 4, 30), 0, (D(2026, 4, 1), D(2026, 4, 30))),
    ],
)
def test_month_range_gives_the_first_and_last_day_of_the_offset_month(today, offset, expected):
    assert stats_view.month_range(today, offset) == expected


@pytest.mark.parametrize(
    "start, end, expected",
    [
        ("2026-03-05", "2026-03-20", (D(2026, 3, 5), D(2026, 3, 20))),
        (D(2026, 3, 5), D(2026, 3, 20), (D(2026, 3, 5), D(2026, 3, 20))),
        ("2026-03-05", "2026-03-05", (D(2026, 3, 5), D(2026, 3, 5))),  # วันเดียวได้
        ("2025-03-01", "2026-03-01", (D(2025, 3, 1), D(2026, 3, 1))),  # 366 วันพอดี
    ],
)
def test_chosen_range_accepts_a_valid_range_as_dates_or_iso_text(start, end, expected):
    assert stats_view.chosen_range(D(2026, 6, 15), start, end) == expected


@pytest.mark.parametrize(
    "start, end",
    [
        (None, None),
        ("2026-03-05", None),
        (None, "2026-03-20"),
        ("", ""),
        ("2026-03-05", "yesterday"),
        ("05/03/2026", "20/03/2026"),
        ("2026-02-30", "2026-03-20"),
        ("2026-03-20", "2026-03-05"),  # สิ้นสุดก่อนเริ่ม
        ("2025-03-01", "2026-03-02"),  # 367 วัน
        ("2020-01-01", "2026-01-01"),
    ],
)
def test_chosen_range_falls_back_to_this_month_when_missing_invalid_reversed_or_too_long(start, end):
    assert stats_view.chosen_range(D(2026, 6, 15), start, end) == (D(2026, 6, 1), D(2026, 6, 30))


def test_range_bounds_cover_the_first_day_from_midnight_to_the_last_microsecond_of_the_last():
    assert stats_view.range_bounds(D(2026, 3, 1), D(2026, 3, 31)) == (
        DT(2026, 3, 1, 0, 0, 0),
        DT(2026, 3, 31, 23, 59, 59, 999999),
    )


@pytest.mark.parametrize(
    "start, previous, following",
    [
        (D(2026, 3, 1), (D(2026, 2, 1), D(2026, 2, 28)), (D(2026, 4, 1), D(2026, 4, 30))),
        (D(2026, 3, 17), (D(2026, 2, 1), D(2026, 2, 28)), (D(2026, 4, 1), D(2026, 4, 30))),  # ไม่ใช่ทั้งเดือน
        (D(2026, 1, 20), (D(2025, 12, 1), D(2025, 12, 31)), (D(2026, 2, 1), D(2026, 2, 28))),  # ม.ค. -> ธ.ค. ปีก่อน
        (D(2026, 12, 5), (D(2026, 11, 1), D(2026, 11, 30)), (D(2027, 1, 1), D(2027, 1, 31))),  # ธ.ค. -> ม.ค. ปีหน้า
        (D(2028, 3, 31), (D(2028, 2, 1), D(2028, 2, 29)), (D(2028, 4, 1), D(2028, 4, 30))),  # ก.พ. อธิกสุรทิน
        (D(2028, 1, 31), (D(2027, 12, 1), D(2027, 12, 31)), (D(2028, 2, 1), D(2028, 2, 29))),
    ],
)
def test_month_steps_go_to_the_whole_month_before_and_after_the_month_of_the_start_date(
    start, previous, following
):
    steps = stats_view.month_steps(start)

    assert [step.label for step in steps] == ["เดือนที่แล้ว", "เดือนหน้า"]
    assert [(step.start, step.end) for step in steps] == [previous, following]
    assert not hasattr(steps[0], "active")


def test_month_steps_of_a_custom_range_start_from_the_month_of_its_start_date():
    today = D(2026, 6, 15)
    start, end = stats_view.chosen_range(today, "2026-02-20", "2026-04-10")

    assert [(s.start, s.end) for s in stats_view.month_steps(start)] == [
        (D(2026, 1, 1), D(2026, 1, 31)),
        (D(2026, 3, 1), D(2026, 3, 31)),
    ]
    # ช่วงที่ใช้ไม่ได้ถูกแทนด้วยเดือนนี้ ปุ่มก็ก้าวจากเดือนนี้
    start, _ = stats_view.chosen_range(today, "2026-04-10", "2026-02-20")
    assert [(s.start, s.end) for s in stats_view.month_steps(start)] == [
        (D(2026, 5, 1), D(2026, 5, 31)),
        (D(2026, 7, 1), D(2026, 7, 31)),
    ]


@pytest.fixture
def fixed_now(monkeypatch):
    """ตั้งเวลา "ตอนนี้" ของ view; คืนฟังก์ชันตั้งเวลา"""

    def set_now(value):
        monkeypatch.setattr(stats_view, "_now", lambda: value)
        return value

    return set_now


def step_links(html):
    """{ป้ายปุ่ม: query ของลิงก์} ของปุ่ม เดือนที่แล้ว / เดือนหน้า"""
    doc = lxml_html.fromstring(html)
    return {
        a.text_content().strip(): parse_qs(urlparse(a.get("href")).query)
        for a in doc.xpath("//*[@data-role='month-steps']/a")
    }


def range_of(response):
    doc = lxml_html.fromstring(response.get_data(as_text=True))
    return (
        doc.xpath("//form[@data-role='driver-filter']//input[@name='start_date']/@value"),
        doc.xpath("//form[@data-role='driver-filter']//input[@name='end_date']/@value"),
    )


def test_with_no_range_the_filter_and_the_numbers_are_for_this_month(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    world.job(world.driver, DT(2026, 3, 1, 0, 0), 2)  # เดือนนี้ วินาทีแรก
    world.job(world.driver, DT(2026, 3, 14, 9), 1)
    world.job(world.driver, DT(2026, 2, 28, 23, 59), 5)  # เดือนก่อน

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    assert range_of(response) == (["2026-03-01"], ["2026-03-31"])
    assert rows_of(response)["Alpha Driver"]["in_hours"] == "2"
    assert rows_of(response)["Alpha Driver"]["hours"] == "3.0"


def test_month_step_links_carry_the_months_in_iso_format_and_the_other_params(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))

    html = (
        world.client_for(world.managers["dispatcher"])
        .get(world.url(DRIVERS_URL, driver=world.driver.id))
        .get_data(as_text=True)
    )

    # ไม่ระบุช่วง = เดือนนี้ (มี.ค.) ปุ่มจึงไป ก.พ. / เม.ย.
    assert step_links(html) == {
        "เดือนที่แล้ว": {
            "start_date": ["2026-02-01"],
            "end_date": ["2026-02-28"],
            "organization_id": [str(world.org.id)],
            "driver": [str(world.driver.id)],
        },
        "เดือนหน้า": {
            "start_date": ["2026-04-01"],
            "end_date": ["2026-04-30"],
            "organization_id": [str(world.org.id)],
            "driver": [str(world.driver.id)],
        },
    }


@pytest.mark.parametrize(
    "now, query, previous, following",
    [
        (DT(2026, 1, 10, 12), {}, ("2025-12-01", "2025-12-31"), ("2026-02-01", "2026-02-28")),
        (DT(2026, 6, 10, 12), {"start_date": "2026-01-01", "end_date": "2026-01-31"},
         ("2025-12-01", "2025-12-31"), ("2026-02-01", "2026-02-28")),
        (DT(2026, 6, 10, 12), {"start_date": "2026-12-01", "end_date": "2026-12-31"},
         ("2026-11-01", "2026-11-30"), ("2027-01-01", "2027-01-31")),
        (DT(2026, 6, 10, 12), {"start_date": "2026-02-20", "end_date": "2026-04-10"},  # ช่วงที่ไม่ใช่ทั้งเดือน
         ("2026-01-01", "2026-01-31"), ("2026-03-01", "2026-03-31")),
        (DT(2026, 6, 10, 12), {"start_date": "2026-04-10", "end_date": "2026-02-20"},  # ผิด -> เดือนนี้ (มิ.ย.)
         ("2026-05-01", "2026-05-31"), ("2026-07-01", "2026-07-31")),
    ],
)
def test_month_steps_move_relative_to_the_chosen_range_across_year_ends(
    world, fixed_now, now, query, previous, following
):
    fixed_now(now)
    dispatcher = world.client_for(world.managers["dispatcher"])

    for html in (
        dispatcher.get(world.url(DRIVERS_URL, **query)).get_data(as_text=True),
        driver_page(world, world.managers["dispatcher"], world.driver, **query).get_data(as_text=True),
    ):
        links = step_links(html)
        assert (links["เดือนที่แล้ว"]["start_date"], links["เดือนที่แล้ว"]["end_date"]) == (
            [previous[0]], [previous[1]]
        )
        assert (links["เดือนหน้า"]["start_date"], links["เดือนหน้า"]["end_date"]) == (
            [following[0]], [following[1]]
        )


def test_month_steps_are_plain_navigation_buttons_never_highlighted(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    dispatcher = world.client_for(world.managers["dispatcher"])

    for query in ({}, {"start_date": "2026-02-01", "end_date": "2026-02-28"}):
        html = dispatcher.get(world.url(DRIVERS_URL, **query)).get_data(as_text=True)
        doc = lxml_html.fromstring(html)
        buttons = doc.xpath("//*[@data-role='month-steps']/a")
        assert [" ".join(b.text_content().split()) for b in buttons] == ["เดือนที่แล้ว", "เดือนหน้า"]
        for button in buttons:
            classes = button.get("class").split()
            assert {"btn", "btn-sm", "join-item"} <= set(classes)
            assert "btn-primary" not in classes and "btn-active" not in classes
            assert button.get("aria-current") is None
        assert buttons[0].xpath(".//i[contains(@class,'ph-caret-left')]")
        assert buttons[1].xpath(".//i[contains(@class,'ph-caret-right')]")
        assert 'data-role="range-shortcuts"' not in html and "เดือนนี้" not in html


def test_reset_clears_the_range_and_the_driver_filter(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    dispatcher = world.client_for(world.managers["dispatcher"])

    html = dispatcher.get(
        world.url(
            DRIVERS_URL,
            start_date="2026-01-01",
            end_date="2026-01-31",
            driver=world.driver.id,
        )
    ).get_data(as_text=True)

    (href,) = lxml_html.fromstring(html).xpath("//a[@data-role='reset-filter']/@href")
    assert parse_qs(urlparse(href).query) == {"organization_id": [str(world.org.id)]}
    # ตามลิงก์รีเซ็ตแล้วกลับเป็นเดือนนี้ และเห็น พขร. ทุกคน
    response = dispatcher.get(href)
    assert range_of(response) == (["2026-03-01"], ["2026-03-31"])
    assert len(rows_of(response)) > 1


def test_reset_on_a_drivers_own_page_returns_to_this_month_for_the_same_driver(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))

    html = driver_page(
        world, world.managers["dispatcher"], world.driver, start_date="2026-01-01", end_date="2026-01-31"
    ).get_data(as_text=True)

    (href,) = lxml_html.fromstring(html).xpath("//a[@data-role='reset-filter']/@href")
    assert urlparse(href).path.endswith(f"/drivers/{world.driver.id}")
    assert parse_qs(urlparse(href).query) == {"organization_id": [str(world.org.id)]}


@pytest.mark.parametrize(
    "query",
    [
        {"start_date": "2026-03-20", "end_date": "2026-03-05"},
        {"start_date": "2024-01-01", "end_date": "2026-03-05"},
        {"start_date": "2026-03-05"},
        {"end_date": "2026-03-05"},
        {"start_date": "x", "end_date": "y"},
    ],
)
def test_an_invalid_reversed_or_too_long_range_falls_back_to_this_month(world, fixed_now, query):
    fixed_now(DT(2026, 3, 15, 12))
    world.job(world.driver, DT(2026, 3, 10, 9), 2)
    world.job(world.driver, DT(2025, 1, 10, 9), 4)  # อยู่ในช่วงที่ยาวเกินถ้าไม่ fallback

    dispatcher = world.client_for(world.managers["dispatcher"])
    response = dispatcher.get(world.url(DRIVERS_URL, **query))
    driver_response = driver_page(world, world.managers["dispatcher"], world.driver, **query)

    assert response.status_code == 200 and driver_response.status_code == 200
    assert range_of(response) == (["2026-03-01"], ["2026-03-31"])
    assert range_of(driver_response) == (["2026-03-01"], ["2026-03-31"])
    assert rows_of(response)["Alpha Driver"]["hours"] == "2.0"


def test_the_range_includes_the_whole_first_and_last_day_and_nothing_outside(world, fixed_now):
    fixed_now(DT(2026, 4, 10, 12))  # หลังสิ้นสุดช่วง: นับได้ครบทุกงานที่ออกแล้ว
    for departure in (
        DT(2026, 2, 28, 23, 59),  # ก่อนวันแรก ไม่นับ
        DT(2026, 3, 1, 0, 0),  # วันแรก 00:00 นับ
        DT(2026, 3, 15, 23, 59),  # วันสุดท้าย 23:59 นับ
        DT(2026, 3, 16, 0, 0),  # วันถัดไป ไม่นับ
    ):
        world.job(world.driver, departure, 1)

    response = world.client_for(world.managers["dispatcher"]).get(
        world.url(DRIVERS_URL, start_date="2026-03-01", end_date="2026-03-15")
    )

    assert rows_of(response)["Alpha Driver"]["in_hours"] == "2"
    page = driver_page(
        world, world.managers["dispatcher"], world.driver, start_date="2026-03-01", end_date="2026-03-15"
    ).get_data(as_text=True)
    departures = re.findall(r'data-role="done-job".*?tabular-nums">([^<]*)<', page, re.S)
    assert departures == ["15/03/2026 23:59", "01/03/2026 00:00"]


def test_jobs_that_have_not_departed_yet_are_not_counted_even_inside_the_range(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    world.job(world.driver, DT(2026, 3, 15, 11), 1)  # ออกแล้ว
    world.job(world.driver, DT(2026, 3, 15, 13), 2, status="active")  # ยังไม่ออก (ภายในวันนี้)
    world.job(world.driver, DT(2026, 3, 20, 9), 3, status="active")  # ภายในช่วงแต่ยังไม่ถึง
    world.job(world.driver, DT(2026, 3, 25, 9), 4, status="completed")  # ข้อมูลผิดปกติ: ปิดแล้วทั้งที่ยังไม่ถึง

    response = world.client_for(world.managers["dispatcher"]).get(
        world.url(DRIVERS_URL, start_date="2026-03-01", end_date="2026-03-31")
    )

    alpha = rows_of(response)["Alpha Driver"]
    assert (alpha["in_hours"], alpha["hours"]) == ("1", "1.0")
    # ที่ยังไม่ออกเป็น "งานที่จะมาถึง" (active เท่านั้น)
    assert (alpha["upcoming"], alpha["upcoming_hours"]) == ("2", "5.0")


def test_upcoming_columns_are_counted_from_now_whatever_the_range(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    world.job(world.driver, DT(2026, 3, 20, 9), 3, status="active")
    world.job(world.driver, DT(2026, 5, 1, 9), 2, status="active")  # ไกลกว่าช่วงใด ๆ ที่เลือก
    world.job(world.driver, DT(2026, 2, 10, 9), 1)

    dispatcher = world.client_for(world.managers["dispatcher"])
    in_february = dispatcher.get(world.url(DRIVERS_URL, start_date="2026-02-01", end_date="2026-02-28"))
    default = dispatcher.get(world.url(DRIVERS_URL))

    february = rows_of(in_february)["Alpha Driver"]
    assert (february["in_hours"], february["upcoming"], february["upcoming_hours"]) == ("1", "2", "5.0")
    now_month = rows_of(default)["Alpha Driver"]
    assert (now_month["in_hours"], now_month["upcoming"], now_month["upcoming_hours"]) == ("0", "2", "5.0")
    doc = lxml_html.fromstring(in_february.get_data(as_text=True))
    (note,) = doc.xpath("//*[@data-role='upcoming-note']")
    assert "ไม่ขึ้นกับช่วงวันที่" in note.text_content()


def test_headline_cards_and_fairness_use_the_rows_of_the_chosen_range(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    world.job(world.driver, DT(2026, 2, 10, 9), 6, mileage=(0, 10))  # ก.พ.: Alpha ขับมาก
    world.job(world.other_driver, DT(2026, 3, 10, 9), 4, mileage=(0, 400))  # มี.ค.: Bravo เท่านั้น
    dispatcher = world.client_for(world.managers["dispatcher"])

    in_march = dispatcher.get(world.url(DRIVERS_URL))
    in_february = dispatcher.get(world.url(DRIVERS_URL, start_date="2026-02-01", end_date="2026-02-28"))

    def top_hours_card(response):
        doc = lxml_html.fromstring(response.get_data(as_text=True))
        return " ".join(doc.xpath("//*[@data-card='top-hours']")[0].text_content().split())

    assert "Bravo Driver" in top_hours_card(in_march) and "4.0 ชม." in top_hours_card(in_march)
    assert "Alpha Driver" in top_hours_card(in_february) and "6.0 ชม." in top_hours_card(in_february)
    assert "เฉลี่ยทีม 2.0 ชม." in top_hours_card(in_march)  # 4 ชม. หารสอง พขร. (ไม่ปน ก.พ.)
    assert "Bravo Driver" in fairness_names(in_march)[0]
    assert "Alpha Driver" in fairness_names(in_february)[0]
    assert re.search(r'data-field="total-hours">4\.0<', in_march.get_data(as_text=True))
    assert re.search(r'data-field="total-hours">6\.0<', in_february.get_data(as_text=True))


def test_driver_dashboard_shows_the_same_numbers_as_the_table_for_the_same_range(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    world.job(world.driver, DT(2026, 3, 2, 9), 3, mileage=(100, 160))
    world.job(
        world.driver, DT(2026, 3, 9, 9), 1, mileage=(160, 200), is_overtime=True,
        started_at=DT(2026, 3, 9, 9), completed_at=DT(2026, 3, 9, 13),
    )
    world.job(world.driver, DT(2026, 2, 20, 9), 8, mileage=(200, 900))  # นอกช่วง
    world.job(world.driver, DT(2026, 3, 22, 9), 2, status="active")  # จะมาถึง
    query = {"start_date": "2026-03-01", "end_date": "2026-03-31"}

    table = rows_of(
        world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **query))
    )["Alpha Driver"]
    page = driver_page(world, world.managers["dispatcher"], world.driver, **query).get_data(as_text=True)

    fields = dict(re.findall(r'data-field="([\w-]+)">\s*([^<\s]*)\s*<', page))
    assert fields["jobs"] == str(int(table["in_hours"]) + int(table["ot"])) == "2"
    assert fields["hours"] == table["hours"] == "7.0"
    assert fields["upcoming"] == table["upcoming"] == "1"
    assert page.count('data-role="done-job"') == 2
    assert page.count('data-role="upcoming-job"') == 1
    assert "ไม่ขึ้นกับช่วงวันที่" in page


def test_driver_dashboard_has_the_same_filter_with_this_month_as_default(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))

    html = driver_page(world, world.managers["dispatcher"], world.driver).get_data(as_text=True)

    doc = lxml_html.fromstring(html)
    (form,) = doc.xpath("//form[@data-role='driver-filter']")
    assert form.get("method") == "get"
    assert range_of_form(form) == (["2026-03-01"], ["2026-03-31"])
    assert form.xpath(".//input[@name='organization_id']/@value") == [str(world.org.id)]
    assert not form.xpath(".//select")  # พขร. ถูกเลือกไว้แล้วจาก URL
    assert step_links(html) == {
        "เดือนที่แล้ว": {
            "start_date": ["2026-02-01"],
            "end_date": ["2026-02-28"],
            "organization_id": [str(world.org.id)],
        },
        "เดือนหน้า": {
            "start_date": ["2026-04-01"],
            "end_date": ["2026-04-30"],
            "organization_id": [str(world.org.id)],
        },
    }
    (previous,) = doc.xpath("//*[@data-role='month-steps']/a[@data-step='prev']/@href")
    assert urlparse(previous).path == f"{DRIVERS_URL}/{world.driver.id}"


def range_of_form(form):
    return (
        form.xpath(".//input[@name='start_date']/@value"),
        form.xpath(".//input[@name='end_date']/@value"),
    )


def test_row_and_back_links_carry_the_chosen_range_instead_of_a_period(world, fixed_now):
    fixed_now(DT(2026, 3, 15, 12))
    query = {"start_date": "2026-02-01", "end_date": "2026-02-28"}

    listing = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **query))
    page = driver_page(world, world.managers["dispatcher"], world.driver, **query)

    doc = lxml_html.fromstring(listing.get_data(as_text=True))
    links = doc.xpath("//a[@data-role='open-driver']/@href")
    assert len(links) == 2
    for link in links:
        parsed = parse_qs(urlparse(link).query)
        assert (parsed["start_date"], parsed["end_date"]) == (["2026-02-01"], ["2026-02-28"])
        assert "period" not in parsed
    back = lxml_html.fromstring(page.get_data(as_text=True)).xpath("//a[@data-role='back-to-drivers']/@href")
    parsed = parse_qs(urlparse(back[0]).query)
    assert (parsed["start_date"], parsed["end_date"]) == (["2026-02-01"], ["2026-02-28"])
    assert "period" not in parsed
    assert "period=" not in listing.get_data(as_text=True)


def test_driver_workload_and_jobs_never_count_past_now_even_with_a_later_until(world):
    now = DT(2026, 3, 15, 12)
    world.job(world.driver, DT(2026, 3, 15, 11), 1)
    world.job(world.driver, DT(2026, 3, 16, 9), 1)  # ปิดแล้วทั้งที่ยังไม่ถึง: ห้ามนับ
    since, until = stats_view.range_bounds(D(2026, 3, 1), D(2026, 3, 31))

    def alpha_row(**kwargs):
        return next(
            row
            for row in flow.driver_workload(
                world.org, now=now, window_start=now, window_end=now, **kwargs
            )
            if row.driver.id == world.driver.id
        )

    assert alpha_row(since=since, until=until).in_hours_jobs == 1
    assert alpha_row(since=since).in_hours_jobs == 1  # ไม่ระบุ until = ถึง now เหมือนเดิม
    # until ก่อน now ตัดงานที่ออกหลังนั้น
    assert alpha_row(since=since, until=DT(2026, 3, 15, 10)).in_hours_jobs == 0
    done, _ = flow.driver_jobs(world.org, world.driver, now=now, since=since, until=until)
    assert [job.departure_datetime for job in done] == [DT(2026, 3, 15, 11)]
    done, _ = flow.driver_jobs(
        world.org, world.driver, now=now, since=since, until=DT(2026, 3, 15, 10)
    )
    assert done == []


# ---------------------------------------------------------------------------
# ตัวกรองเพิ่มเติม: ประเภทรถ / ประเภทงาน (กรองข้อมูล) และสถานะตอนนี้ (กรองการแสดงผล)
# ---------------------------------------------------------------------------

NOW = DT(2026, 3, 15, 12)
EXTRA_PARAMS = ("vehicle_type", "request_type", "availability")


@pytest.fixture
def van(world, create_car):
    return create_car(world.org, "ตู้ 1", vehicle_type="ตู้")


def workload_at(world, driver, **filters):
    since, until = stats_view.range_bounds(D(2026, 3, 1), D(2026, 3, 31))
    return next(
        row
        for row in flow.driver_workload(
            world.org, now=NOW, window_start=NOW, window_end=NOW, since=since, until=until, **filters
        )
        if row.driver.id == driver.id
    )


def test_chosen_option_keeps_known_values_and_treats_anything_else_as_all():
    for choices, value in (
        (stats_view.VEHICLE_TYPE_CHOICES, "ตู้"),
        (stats_view.JOB_TYPE_CHOICES, "airport"),
        (stats_view.AVAILABILITY_CHOICES, "busy"),
    ):
        assert stats_view.chosen_option(value, choices) == value
        for bad in (None, "", "bogus", "ALL", value + " "):
            assert stats_view.chosen_option(bad, choices) == ""


def test_the_filter_choices_start_with_all_and_follow_the_models():
    assert stats_view.VEHICLE_TYPE_CHOICES == [("", "ทุกประเภทรถ"), *models.vehicles.VEHICLE_TYPES]
    assert [key for key, _ in stats_view.VEHICLE_TYPE_CHOICES[1:]] == ["บัส", "ตู้", "เก๋ง", "มินิบัส"]
    assert dict(stats_view.JOB_TYPE_CHOICES) == {
        "": "ทุกประเภทงาน", "domestic": "ในประเทศ", "airport": "รับ-ส่งสนามบิน",
        "welfare": "สวัสดิการ", "abroad": "ต่างประเทศ",
    }
    assert [key for key, _ in stats_view.JOB_TYPE_CHOICES[1:]] == [
        key for key, _ in models.car_reservations.RESERVATION_TYPES
    ]
    assert stats_view.AVAILABILITY_CHOICES == [("", "ทั้งหมด"), ("free", "ว่างตอนนี้"), ("busy", "ติดงานอยู่ตอนนี้")]


def test_availability_filter_narrows_to_free_or_busy_drivers_only_for_display():
    rows = make_rows(A={"busy": True}, B={}, C={"busy": True})

    def names(value):
        return [row.driver.id for row in stats_view.availability_filter(rows, value)]

    assert names("") == ["A", "B", "C"]
    assert names("free") == ["B"]
    assert names("busy") == ["A", "C"]


def test_driver_workload_counts_only_jobs_of_the_chosen_vehicle_type(world, van):
    world.job(world.driver, DT(2026, 3, 2, 9), 2, mileage=(0, 20))  # เก๋ง
    world.job(world.driver, DT(2026, 3, 3, 9), 3, mileage=(0, 30), car=van)
    world.job(world.driver, DT(2026, 3, 20, 9), 4, status="active")  # จะมาถึง: เก๋ง
    world.job(world.driver, DT(2026, 3, 21, 9), 5, status="active", car=van)  # จะมาถึง: ตู้

    everything = workload_at(world, world.driver)
    in_van = workload_at(world, world.driver, vehicle_type="ตู้")
    in_sedan = workload_at(world, world.driver, vehicle_type="เก๋ง")
    in_bus = workload_at(world, world.driver, vehicle_type="บัส")

    assert (everything.in_hours_jobs, everything.hours, everything.km) == (2, 5.0, 50)
    assert (everything.upcoming, everything.upcoming_hours) == (2, 9.0)
    assert (in_van.in_hours_jobs, in_van.hours, in_van.km) == (1, 3.0, 30)
    assert (in_van.upcoming, in_van.upcoming_hours) == (1, 5.0)
    assert (in_sedan.in_hours_jobs, in_sedan.hours, in_sedan.km) == (1, 2.0, 20)
    assert (in_sedan.upcoming, in_sedan.upcoming_hours) == (1, 4.0)
    assert (in_bus.in_hours_jobs, in_bus.hours, in_bus.upcoming) == (0, 0.0, 0)


def test_driver_workload_counts_only_jobs_of_the_chosen_request_type(world):
    world.job(world.driver, DT(2026, 3, 2, 9), 2)
    world.job(world.driver, DT(2026, 3, 3, 9), 3, request_type="airport")
    world.job(world.driver, DT(2026, 3, 20, 9), 4, status="active", request_type="airport")
    world.job(world.driver, DT(2026, 3, 21, 9), 6, status="active")

    airport = workload_at(world, world.driver, request_type="airport")
    domestic = workload_at(world, world.driver, request_type="domestic")
    welfare = workload_at(world, world.driver, request_type="welfare")
    both = workload_at(world, world.driver, request_type="airport", vehicle_type="เก๋ง")

    assert (airport.in_hours_jobs, airport.hours, airport.upcoming, airport.upcoming_hours) == (1, 3.0, 1, 4.0)
    assert (domestic.in_hours_jobs, domestic.hours, domestic.upcoming, domestic.upcoming_hours) == (1, 2.0, 1, 6.0)
    assert (welfare.in_hours_jobs, welfare.upcoming) == (0, 0)
    assert (both.in_hours_jobs, both.hours) == (1, 3.0)  # ทั้งสองเงื่อนไขพร้อมกัน


def test_vehicle_type_counts_only_the_matching_assignment_of_a_two_car_request(world, van):
    request = world.job(world.driver, DT(2026, 3, 2, 9), 2, mileage=(0, 20))  # เก๋งของ Alpha
    request.assignments.append(models.CarAssignment(car=van, driver=world.other_driver))
    request.save()

    def counts(**filters):
        return (
            workload_at(world, world.driver, **filters).in_hours_jobs,
            workload_at(world, world.other_driver, **filters).in_hours_jobs,
        )

    assert counts() == (1, 1)
    assert counts(vehicle_type="เก๋ง") == (1, 0)
    assert counts(vehicle_type="ตู้") == (0, 1)
    assert counts(vehicle_type="บัส") == (0, 0)


def test_the_vehicle_type_filter_does_not_change_busy(world, van):
    world.job(world.driver, NOW - HOUR, 3, status="active", car=van)  # กำลังเดินทางด้วยรถตู้

    sedan_view = workload_at(world, world.driver, vehicle_type="เก๋ง")

    assert sedan_view.in_hours_jobs == 0 and sedan_view.busy is True


def test_filtering_driver_workload_resolves_the_matching_cars_with_one_query(world, van, monkeypatch):
    """การ dereference รถของแต่ละใบขอมีอยู่เดิมและไม่เกี่ยวกับตัวกรอง จึงนับเฉพาะ query หารถตามประเภท"""
    for day in (2, 3, 4):
        world.job(world.driver, DT(2026, 3, day, 9), 1, car=van if day % 2 else None)
    type_lookups = []
    real_objects = models.Car.__dict__["objects"]

    class Counting:
        def __get__(self, instance, owner):
            manager = real_objects.__get__(instance, owner)

            class Lookup:
                def __call__(self, *args, **query):
                    if "vehicle_type" in query:
                        type_lookups.append(query)
                    return manager(*args, **query)

                def __getattr__(self, name):  # in_bulk ฯลฯ ที่ mongoengine ใช้ตอน dereference
                    return getattr(manager, name)

            return Lookup()

    monkeypatch.setattr(models.Car, "objects", Counting())

    def lookups(**filters):
        type_lookups.clear()
        workload_at(world, world.driver, **filters)
        return len(type_lookups)

    assert lookups() == 0
    assert lookups(request_type="airport") == 0  # ประเภทงานกรองที่ query ใบขอ ไม่ต้องหารถ
    assert lookups(vehicle_type="ตู้") == 1
    assert lookups(vehicle_type="เก๋ง", request_type="domestic") == 1
    for day in (5, 6, 7, 8):
        world.job(world.driver, DT(2026, 3, day, 9), 1, car=van)
    assert lookups(vehicle_type="ตู้") == 1  # งานมากขึ้นก็ยังหนึ่ง query (ไม่ query ต่องาน)
    assert type_lookups[0] == {"organization": world.org, "vehicle_type": "ตู้"}


def extra_dropdown(doc, name):
    (dropdown,) = doc.xpath(f"//form[@data-role='driver-filter']//*[@data-dropdown-select][.//input[@name='{name}']]")
    return dropdown


def test_extra_filters_render_as_plain_dropdowns_that_submit_on_change(world):
    doc = lxml_html.fromstring(
        world.client_for(world.managers["dispatcher"])
        .get(world.url(DRIVERS_URL, vehicle_type="ตู้", request_type="airport", availability="busy"))
        .get_data(as_text=True)
    )

    expected = {
        "vehicle_type": ("ประเภทรถ", "ตู้", ["", "บัส", "ตู้", "เก๋ง", "มินิบัส"]),
        "request_type": ("ประเภทงาน", "airport", ["", "domestic", "airport", "welfare", "abroad"]),
        "availability": ("สถานะตอนนี้", "busy", ["", "free", "busy"]),
    }
    for name, (label, chosen, values) in expected.items():
        dropdown = extra_dropdown(doc, name)
        assert dropdown.get("data-submit-on-change") is not None
        assert not dropdown.xpath(".//input[contains(@class,'dd-search-input')]")  # ไม่ใช่แบบค้นหา
        assert doc.xpath(f"//legend[contains(., '{label}')]")
        options = {b.get("data-value"): b.get("aria-selected") == "true" for b in dropdown.xpath(".//button[@role='option']")}
        assert list(options) == values
        assert [v for v, selected in options.items() if selected] == [chosen]
        # ขนาดเท่ากับช่อง พขร. และอยู่ใน fieldset+legend เหมือนกัน
        assert "select-sm" in dropdown.xpath(".//button[@data-dd-button]/@class")[0].split()
        assert dropdown.xpath("ancestor::fieldset[1]/legend")


def test_unknown_extra_filter_values_mean_all_and_old_urls_are_unchanged(world, van):
    world.job(world.driver, DT(2026, 3, 2, 9), 2)
    world.job(world.driver, DT(2026, 3, 3, 9), 3, car=van)
    dispatcher = world.client_for(world.managers["dispatcher"])

    plain = dispatcher.get(world.url(DRIVERS_URL, start_date="2026-03-01", end_date="2026-03-31"))
    bogus = dispatcher.get(
        world.url(DRIVERS_URL, start_date="2026-03-01", end_date="2026-03-31",
                  vehicle_type="รถไฟ", request_type="space", availability="maybe")
    )

    assert bogus.status_code == 200
    assert rows_of(bogus) == rows_of(plain)
    assert rows_of(plain)["Alpha Driver"]["hours"] == "5.0"
    doc = lxml_html.fromstring(bogus.get_data(as_text=True))
    for name in EXTRA_PARAMS:
        assert doc.xpath(f"//input[@name='{name}']/@value") == [""]


def test_vehicle_and_job_type_filters_change_the_rows_cards_and_team_averages(world, van, fixed_now):
    fixed_now(NOW)
    world.job(world.driver, DT(2026, 3, 2, 9), 2, mileage=(0, 20))  # เก๋ง
    world.job(world.driver, DT(2026, 3, 3, 9), 6, mileage=(0, 60), car=van)
    world.job(world.other_driver, DT(2026, 3, 4, 9), 4, mileage=(0, 40), car=van, request_type="airport")
    dispatcher = world.client_for(world.managers["dispatcher"])

    def card(response, name):
        doc = lxml_html.fromstring(response.get_data(as_text=True))
        return " ".join(doc.xpath(f"//*[@data-card='{name}']")[0].text_content().split())

    everything = dispatcher.get(world.url(DRIVERS_URL))
    only_vans = dispatcher.get(world.url(DRIVERS_URL, vehicle_type="ตู้"))
    only_airport = dispatcher.get(world.url(DRIVERS_URL, request_type="airport"))

    assert rows_of(everything)["Alpha Driver"]["hours"] == "8.0"
    assert rows_of(only_vans)["Alpha Driver"]["hours"] == "6.0"
    assert rows_of(only_vans)["Bravo Driver"]["hours"] == "4.0"
    assert "เฉลี่ยทีม 6.0 ชม." in card(everything, "top-hours")
    assert "เฉลี่ยทีม 5.0 ชม." in card(only_vans, "top-hours")  # (6+4)/2
    assert rows_of(only_airport)["Alpha Driver"]["hours"] == "0.0"
    assert rows_of(only_airport)["Bravo Driver"]["hours"] == "4.0"
    assert "เฉลี่ยทีม 2.0 ชม." in card(only_airport, "top-hours")
    # ไม่มีงานตรงเงื่อนไขเลย = ทุกอย่างเป็นศูนย์ ไม่ error
    nothing = dispatcher.get(world.url(DRIVERS_URL, vehicle_type="บัส"))
    assert nothing.status_code == 200
    assert {r["hours"] for r in rows_of(nothing).values()} == {"0.0"}


def busy_alpha(world):
    """Alpha กำลังเดินทางอยู่ ณ NOW (busy) ส่วน Bravo ว่าง; Alpha 6 ชม. Bravo 2 ชม."""
    world.job(world.driver, NOW - HOUR, 3, status="active", mileage=(0, 30))
    world.job(world.driver, DT(2026, 3, 2, 9), 5, mileage=(0, 50))
    world.job(world.other_driver, DT(2026, 3, 3, 9), 2, mileage=(0, 10))


def test_availability_only_narrows_what_is_shown_not_the_team_numbers(world, fixed_now):
    fixed_now(NOW)
    busy_alpha(world)
    dispatcher = world.client_for(world.managers["dispatcher"])

    everyone = dispatcher.get(world.url(DRIVERS_URL))
    busy = dispatcher.get(world.url(DRIVERS_URL, availability="busy"))
    free = dispatcher.get(world.url(DRIVERS_URL, availability="free"))

    assert set(rows_of(everyone)) == {"Alpha Driver", "Bravo Driver"}
    assert set(rows_of(busy)) == {"Alpha Driver"}
    assert set(rows_of(free)) == {"Bravo Driver"}
    assert [row["name"] for row in chart_rows(busy)] == ["Alpha Driver"]
    assert [row["name"] for row in chart_rows(free)] == ["Bravo Driver"]
    # เปอร์เซ็นต์ สเกล และคำแนะนำยังเป็นของทั้งทีม เหมือนตอนไม่กรอง
    team = {row["name"]: row for row in chart_rows(everyone)}
    assert chart_rows(busy)[0]["series"] == team["Alpha Driver"]["series"]
    assert chart_rows(free)[0]["series"] == team["Bravo Driver"]["series"]
    assert chart_rows(free)[0]["recommended"] is True  # Bravo ต่ำสุดของทั้งทีม (ไม่ใช่เพราะเหลือคนเดียว)
    assert chart_rows(busy)[0]["recommended"] is False

    def cards(response):
        doc = lxml_html.fromstring(response.get_data(as_text=True))
        return [" ".join(c.text_content().split()) for c in doc.xpath("//*[@data-role='headline-stats' or @data-role='lowest-stats']/div[@data-card]")]

    assert cards(busy) == cards(everyone) == cards(free)


def test_a_filter_that_matches_nobody_shows_the_empty_state_in_the_table_and_the_chart(world, fixed_now):
    fixed_now(NOW)
    world.job(world.driver, DT(2026, 3, 2, 9), 2)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, availability="busy"))

    html = response.get_data(as_text=True)
    doc = lxml_html.fromstring(html)
    assert response.status_code == 200
    assert not doc.xpath("//*[@data-role='driver-row']") and not doc.xpath("//*[@data-role='fairness-row']")
    assert html.count("ไม่พบพนักงานขับรถ") >= 2  # การ์ดกราฟ + การ์ดตาราง


def test_month_steps_carry_the_extra_filters_and_the_driver_and_reset_clears_them_all(world, fixed_now):
    fixed_now(NOW)
    query = {
        "driver": world.driver.id, "vehicle_type": "ตู้", "request_type": "airport", "availability": "free",
        "start_date": "2026-02-01", "end_date": "2026-02-28",
    }
    html = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **query)).get_data(as_text=True)

    links = step_links(html)
    for label, (start, end) in {"เดือนที่แล้ว": ("2026-01-01", "2026-01-31"), "เดือนหน้า": ("2026-03-01", "2026-03-31")}.items():
        assert links[label] == {
            "start_date": [start], "end_date": [end], "organization_id": [str(world.org.id)],
            "driver": [str(world.driver.id)], "vehicle_type": ["ตู้"], "request_type": ["airport"],
            "availability": ["free"],
        }
    (reset,) = lxml_html.fromstring(html).xpath("//a[@data-role='reset-filter']/@href")
    assert parse_qs(urlparse(reset).query) == {"organization_id": [str(world.org.id)]}
    # ปุ่มก้าวเดือนเมื่อไม่ได้กรอง ไม่มีพารามิเตอร์ส่วนเกิน
    plain = step_links(world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL)).get_data(as_text=True))
    assert set(plain["เดือนหน้า"]) == {"start_date", "end_date", "organization_id"}


def test_row_links_to_a_drivers_page_carry_only_the_date_range(world, fixed_now):
    fixed_now(NOW)

    doc = lxml_html.fromstring(
        world.client_for(world.managers["dispatcher"])
        .get(world.url(DRIVERS_URL, vehicle_type="ตู้", request_type="airport", availability="free"))
        .get_data(as_text=True)
    )

    for link in doc.xpath("//a[@data-role='open-driver']/@href"):
        assert set(parse_qs(urlparse(link).query)) == {"organization_id", "start_date", "end_date"}


def test_the_drivers_own_page_does_not_show_the_extra_filters(world, fixed_now):
    fixed_now(NOW)

    doc = lxml_html.fromstring(
        driver_page(world, world.managers["dispatcher"], world.driver, vehicle_type="ตู้").get_data(as_text=True)
    )

    (form,) = doc.xpath("//form[@data-role='driver-filter']")
    assert not form.xpath(".//*[@data-dropdown-select]")
    for name in EXTRA_PARAMS:
        assert not form.xpath(f".//input[@name='{name}']")
    assert form.xpath(".//a[@data-role='reset-filter']") and form.xpath(".//*[@data-role='month-steps']")
