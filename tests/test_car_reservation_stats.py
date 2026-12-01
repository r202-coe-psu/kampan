"""สถิติของระบบจองรถ: dashboard ภาระงานพนักงานขับรถ (ผู้จัดรถและผู้บริหาร) และสรุปงานของ พขร. เอง"""

import datetime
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
        # ไม่มีงานเลย = คิวน้อยสุด (rank 1) ว่าง และภาระรวม 0
        "rank": "1",
        "status": "ว่าง",
        "workload": "0.0",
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


def give_unequal_jobs(world):
    """Alpha: 5 ชม. 1 เที่ยว 10 กม. / Bravo: 2 ชม. 2 เที่ยว OT 2 ชม. 300 กม."""
    start = next_weekday(1)
    world.job(world.driver, start, 5, mileage=(0, 10))
    world.job(
        world.other_driver, start, 1, mileage=(0, 100), is_overtime=True,
        started_at=start, completed_at=start + 2 * HOUR,
    )
    world.job(world.other_driver, start - DAY, 0, mileage=(100, 300))


def give_unequal_jobs(world):
    """Alpha: 5 ชม. 1 เที่ยว 10 กม. / Bravo: 2 ชม. 2 เที่ยว OT 2 ชม. 300 กม."""
    start = next_weekday(1)
    world.job(world.driver, start, 5, mileage=(0, 10))
    world.job(
        world.other_driver, start, 1, mileage=(0, 100), is_overtime=True,
        started_at=start, completed_at=start + 2 * HOUR,
    )
    world.job(world.other_driver, start - DAY, 0, mileage=(100, 300))


def test_an_old_metric_param_is_ignored_and_the_page_still_renders(world):
    give_unequal_jobs(world)
    dispatcher = world.client_for(world.managers["dispatcher"])

    plain = dispatcher.get(world.url(DRIVERS_URL, **span()))
    old = dispatcher.get(world.url(DRIVERS_URL, metric="km", **span()))

    assert old.status_code == 200
    assert rows_of(old) == rows_of(plain)
    html = old.get_data(as_text=True)
    assert "metric-tabs" not in html and 'name="metric"' not in html and "metric=" not in html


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


def busy_alpha(world):
    """Alpha กำลังเดินทางอยู่ ณ NOW (busy) ส่วน Bravo ว่าง; Alpha 6 ชม. Bravo 2 ชม."""
    world.job(world.driver, NOW - HOUR, 3, status="active", mileage=(0, 30))
    world.job(world.driver, DT(2026, 3, 2, 9), 5, mileage=(0, 50))
    world.job(world.other_driver, DT(2026, 3, 3, 9), 2, mileage=(0, 10))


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


# ---------------------------------------------------------------------------
# การ์ดสรุป 3 ใบ + Unified Matrix (workload_matrix)
# ---------------------------------------------------------------------------


def test_workload_matrix_sums_the_team_totals():
    rows = make_rows(
        A={"in_hours_jobs": 2, "ot_jobs": 1, "hours": 10.0, "km": 100, "ot_hours": 3.0, "upcoming": 1, "upcoming_hours": 4.0},
        B={"in_hours_jobs": 1, "hours": 2.0, "km": 20},
        C={"upcoming": 2, "upcoming_hours": 6.0},
    )

    matrix = stats_view.workload_matrix(rows)

    assert (matrix.trips, matrix.hours, matrix.km, matrix.ot_hours) == (4, 12.0, 120, 3.0)
    assert matrix.booked_hours == 10.0
    assert matrix.avg_done_hours == 4.0
    assert matrix.drivers_with_upcoming == 2


def test_workload_matrix_orders_ascending_by_hours_plus_booked_hours_keeping_ties_in_original_order():
    rows = make_rows(
        A={"hours": 3.0, "upcoming_hours": 2.0},  # 5
        B={"hours": 2.0},  # 2
        C={"upcoming_hours": 5.0},  # 5 (เท่า A)
        D={"hours": 1.0, "upcoming_hours": 1.0},  # 2 (เท่า B)
    )

    matrix = stats_view.workload_matrix(rows)

    assert [item.row.driver.id for item in matrix.rows] == ["B", "D", "A", "C"]
    assert [item.rank for item in matrix.rows] == [1, 2, 3, 4]
    assert [item.workload for item in matrix.rows] == [2.0, 2.0, 5.0, 5.0]


def test_workload_matrix_recommends_rank_one_only_when_workloads_differ():
    gap = stats_view.workload_matrix(make_rows(A={"hours": 5.0}, B={"hours": 2.0}, C={"hours": 2.0}))
    level = stats_view.workload_matrix(make_rows(A={"hours": 2.0, "upcoming_hours": 1.0}, B={"hours": 3.0}))
    float_noise = stats_view.workload_matrix(make_rows(A={"hours": 0.1, "upcoming_hours": 0.2}, B={"hours": 0.3}))

    assert [(item.row.driver.id, item.recommended) for item in gap.rows] == [("B", True), ("C", False), ("A", False)]
    assert gap.recommended.row.driver.id == "B"
    assert level.recommended is None and not any(item.recommended for item in level.rows)
    assert [item.row.driver.id for item in level.rows] == ["A", "B"]  # เท่ากัน = คงลำดับเดิม
    assert float_noise.recommended is None  # 0.1 + 0.2 ถือว่าเท่ากับ 0.3


def test_workload_matrix_scales_bars_to_the_largest_workload_and_places_the_average_marker():
    rows = make_rows(
        A={"hours": 10.0},  # workload 10 (สูงสุด = เต็มราง)
        B={"hours": 2.0, "upcoming_hours": 3.0},  # 5
    )

    matrix = stats_view.workload_matrix(rows)

    by_name = {item.row.driver.id: item for item in matrix.rows}
    assert (by_name["A"].done_pct, by_name["A"].booked_pct) == (100, 0)
    assert (by_name["B"].done_pct, by_name["B"].booked_pct) == (20, 30)
    assert matrix.average_workload == 7.5 and matrix.marker_pct == 75
    assert by_name["A"].vs_average == "above" and by_name["B"].vs_average == "below"


def test_workload_matrix_with_only_booked_hours_has_an_all_orange_bar():
    matrix = stats_view.workload_matrix(make_rows(A={"upcoming": 1, "upcoming_hours": 4.0}))

    (only,) = matrix.rows
    assert (only.done_pct, only.booked_pct, only.vs_average) == (0, 100, "equal")


@pytest.mark.parametrize("rows", [make_rows(A={}, B={}), make_rows(A={})])
def test_workload_matrix_with_nothing_to_compare_has_zero_bars_and_no_recommendation(rows):
    matrix = stats_view.workload_matrix(rows)

    assert all(item.done_pct == item.booked_pct == 0 for item in matrix.rows)
    assert all(item.vs_average == "equal" and not item.recommended for item in matrix.rows)
    assert matrix.recommended is None and matrix.marker_pct == 0


def test_workload_matrix_of_one_driver_with_work_is_full_width_and_not_recommended():
    matrix = stats_view.workload_matrix(make_rows(A={"hours": 5.0}))

    (only,) = matrix.rows
    assert (only.rank, only.done_pct, only.recommended) == (1, 100, False)
    assert matrix.marker_pct == 100  # ค่าเฉลี่ยคือตัวเอง = ปลายราง


def test_workload_matrix_with_no_drivers_is_all_zero():
    matrix = stats_view.workload_matrix([])

    assert matrix.rows == [] and matrix.recommended is None
    assert (matrix.trips, matrix.hours, matrix.km, matrix.ot_hours, matrix.booked_hours) == (0, 0, 0, 0, 0)
    assert (matrix.avg_done_hours, matrix.drivers_with_upcoming, matrix.marker_pct) == (0.0, 0, 0)


def card_text(response, name):
    doc = lxml_html.fromstring(response.get_data(as_text=True))
    return " ".join(doc.xpath(f"//*[@data-card='{name}']")[0].text_content().split())


def card_fields(response, name):
    doc = lxml_html.fromstring(response.get_data(as_text=True))
    return {
        el.get("data-field"): " ".join(el.text_content().split())
        for el in doc.xpath(f"//*[@data-card='{name}']//*[@data-field]")
    }


def ordered_rows(response):
    """[(ชื่อ, {data-field: ข้อความ})] ตามลำดับแถวที่หน้าแสดง"""
    doc = lxml_html.fromstring(response.get_data(as_text=True))
    return [
        (
            " ".join(tr.xpath(".//*[@data-field='name']")[0].text_content().split()),
            {el.get("data-field"): " ".join(el.text_content().split()) for el in tr.xpath(".//*[@data-field]")},
        )
        for tr in doc.xpath("//tr[@data-role='driver-row']")
    ]


def give_team_jobs(world):
    """Alpha: ในเวลา 3 ชม. 30 กม. + OT 2 ชม. 20 กม. + จองไว้ 5 ชม. / Bravo: ในเวลา 1 ชม."""
    world.job(world.driver, DT(2026, 3, 2, 9), 3, mileage=(0, 30))
    world.job(
        world.driver, DT(2026, 3, 3, 9), 1, mileage=(30, 50), is_overtime=True,
        started_at=DT(2026, 3, 3, 9), completed_at=DT(2026, 3, 3, 11),
    )
    world.job(world.driver, DT(2026, 3, 20, 9), 5, status="active")
    world.job(world.other_driver, DT(2026, 3, 4, 9), 1)


def test_three_summary_cards_show_the_team_totals_queue_and_recommendation(world, fixed_now):
    fixed_now(NOW)
    give_team_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    assert [c.get("data-card") for c in doc.xpath("//*[@data-role='summary-cards']/div")] == [
        "overview", "queue", "recommended",
    ]
    assert card_fields(response, "overview") == {"trips": "3", "hours": "6.0", "km": "50", "avg-hours": "3.0"}
    assert "ภาพรวมการปฏิบัติงานทั้งทีม" in card_text(response, "overview")
    assert "เฉลี่ย 3.0 ชม./คน ในช่วงวันที่เลือก" in card_text(response, "overview")
    assert card_fields(response, "queue") == {"booked-hours": "5.0", "ot-hours": "2.0", "upcoming-drivers": "1"}
    assert "5.0 ชม. จองไว้" in card_text(response, "queue") and "2.0 ชม. OT" in card_text(response, "queue")
    assert "มีงานจองล่วงหน้ากระจายอยู่ใน 1 คนขับ" in card_text(response, "queue")
    # Bravo ภาระรวม 1.0 ชม. ต่ำสุด (Alpha 5+5+... มากกว่า)
    assert card_fields(response, "recommended") == {"recommended-name": "Bravo Driver", "recommended-workload": "1.0"}
    assert "แนะนำจ่ายงานคนถัดไป" in card_text(response, "recommended")
    assert "ภาระรวมจองต่ำสุด (1.0 ชม.)" in card_text(response, "recommended")
    # สีของการ์ดจากธีม
    classes = {c.get("data-card"): c.get("class").split() for c in doc.xpath("//*[@data-role='summary-cards']/div")}
    assert {"border-l-4", "border-l-primary"} <= set(classes["overview"])
    assert {"border-l-4", "border-l-secondary"} <= set(classes["queue"])
    assert {"bg-success/10", "border-success/40"} <= set(classes["recommended"])


def test_the_dispatch_button_is_only_for_the_dispatcher_and_links_to_the_inbox(world, fixed_now):
    fixed_now(NOW)
    give_team_jobs(world)

    def button(user):
        doc = lxml_html.fromstring(world.client_for(user).get(world.url(DRIVERS_URL)).get_data(as_text=True))
        return doc.xpath("//*[@data-card='recommended']//a[@data-role='dispatch-link']")

    (link,) = button(world.managers["dispatcher"])
    assert link.text_content().strip() == "จ่ายงาน"
    assert {"btn", "btn-success", "btn-sm"} <= set(link.get("class").split())
    assert link.get("title") == "ไปที่รายการรออนุมัติเพื่อเลือกคนขับ"
    assert urlparse(link.get("href")).path == "/car_reservation/requests/inbox"
    assert parse_qs(urlparse(link.get("href")).query) == {"organization_id": [str(world.org.id)]}
    for viewer in (world.org_admin, world.managers["vehicle_unit_head"], world.managers["strategy_head"]):
        assert button(viewer) == []  # เห็นชื่อที่แนะนำแต่ไม่มีปุ่ม
    admin_page = world.client_for(world.org_admin).get(world.url(DRIVERS_URL))
    assert "Bravo Driver" in card_text(admin_page, "recommended")


def test_the_recommended_card_is_neutral_without_a_button_when_everyone_is_level(world, fixed_now):
    fixed_now(NOW)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    assert "ภาระงานเท่ากันทุกคน" in card_text(response, "recommended")
    assert not doc.xpath("//a[@data-role='dispatch-link']") and not doc.xpath("//*[@data-role='recommended']")
    assert card_fields(response, "overview") == {"trips": "0", "hours": "0.0", "km": "0", "avg-hours": "0.0"}
    assert card_fields(response, "queue") == {"booked-hours": "0.0", "ot-hours": "0.0", "upcoming-drivers": "0"}


def test_matrix_orders_fewest_first_with_ranks_status_and_the_recommended_row(world, fixed_now):
    fixed_now(NOW)
    busy_alpha(world)  # Alpha: ทำแล้ว 8 ชม. และกำลังเดินทางอยู่ / Bravo: 2 ชม. ว่าง

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    rows = ordered_rows(response)
    assert [name for name, _ in rows] == ["Bravo Driver", "Alpha Driver"]
    assert [fields["rank"] for _, fields in rows] == ["1", "2"]
    assert [fields["status"] for _, fields in rows] == ["ว่าง", "ติดงาน"]
    assert [fields["workload"] for _, fields in rows] == ["2.0", "8.0"]
    assert [fields["vs-average"] for _, fields in rows] == ["ต่ำกว่าค่าเฉลี่ย", "สูงกว่าค่าเฉลี่ย"]
    doc = lxml_html.fromstring(response.get_data(as_text=True))
    first, second = doc.xpath("//tr[@data-role='driver-row']")
    assert "bg-success/10" in first.get("class").split() and "bg-success/10" not in second.get("class").split()
    assert "badge-success" in first.xpath(".//*[@data-field='rank']/@class")[0].split()
    assert "badge-ghost" in second.xpath(".//*[@data-field='rank']/@class")[0].split()
    assert first.xpath(".//*[@data-role='recommended']")[0].text_content().strip() == "แนะนำจ่ายงาน"
    assert not second.xpath(".//*[@data-role='recommended']")
    # สถานะเป็น badge ของระบบรถ: ว่าง = success, ติดงาน = warning
    assert "badge-success" in first.xpath(".//*[@data-field='status']/..")[0].get("class").split()
    assert "badge-warning" in second.xpath(".//*[@data-field='status']/..")[0].get("class").split()


def visible_text(node):
    """ข้อความที่เห็นของ node ไม่รวมคำอธิบายใน tooltip (.tooltip-content ของ DaisyUI ซ่อนไว้จนกว่าจะชี้)"""
    return " ".join(
        " ".join(node.xpath(".//text()[not(ancestor::*[@data-role='average-explain'])]")).split()
    )


def test_matrix_shows_the_columns_with_values_and_pale_zero_cells(world, fixed_now):
    fixed_now(NOW)
    give_team_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    headers = [visible_text(th) for th in doc.xpath("//*[@data-role='unified-matrix']//thead//th")]
    assert headers == [
        "คิว", "พนักงานขับรถ", "สัดส่วนภาระงานเทียบค่าเฉลี่ยทีม", "ในเวลา", "OT (เที่ยว/ชม.)",
        "ชั่วโมงรวม", "ระยะทาง", "วันหยุด / ค้างคืน",
    ]
    rows = dict(ordered_rows(response))
    alpha, bravo = rows["Alpha Driver"], rows["Bravo Driver"]
    assert (alpha["in_hours"], alpha["ot"], alpha["ot_hours"], alpha["hours"], alpha["km"]) == ("1", "1", "2.0", "5.0", "50")
    assert (alpha["upcoming"], alpha["upcoming_hours"], alpha["workload"]) == ("1", "5.0", "10.0")
    assert (bravo["in_hours"], bravo["ot"], bravo["hours"], bravo["km"], bravo["workload"]) == ("1", "0", "1.0", "0", "1.0")
    alpha_tr, bravo_tr = (
        doc.xpath(f"//tr[@data-driver-id='{driver.id}']")[0] for driver in (world.driver, world.other_driver)
    )
    ot_text = " ".join(alpha_tr.xpath(".//*[@data-field='ot']/..")[0].text_content().split())
    assert ot_text == "1 / 2.0"
    for field in ("in_hours", "hours"):  # ไม่ใช่ศูนย์: ไม่จาง
        assert "text-base-content/50" not in alpha_tr.xpath(f".//*[@data-field='{field}']/..")[0].get("class")
    for field in ("ot", "km"):  # Bravo ศูนย์: จาง
        assert "text-base-content/50" in bravo_tr.xpath(f".//*[@data-field='{field}']/..")[0].get("class")
    assert "text-base-content/50" in bravo_tr.xpath(".//*[@data-field='off_day']")[0].get("class")
    assert "text-base-content/50" in bravo_tr.xpath(".//*[@data-field='overnight']")[0].get("class")
    # หน่วยอยู่ข้างตัวเลข ไม่ตัดบรรทัด
    assert " ".join(alpha_tr.xpath(".//*[@data-field='km']/..")[0].text_content().split()) == "50 กม."
    assert "whitespace-nowrap" in alpha_tr.xpath(".//*[@data-field='km']/..")[0].get("class").split()


def test_matrix_bar_has_done_then_booked_segments_and_the_team_average_marker(world, fixed_now):
    fixed_now(NOW)
    world.job(world.driver, DT(2026, 3, 2, 9), 4)  # Alpha ทำแล้ว 4 ชม.
    world.job(world.other_driver, DT(2026, 3, 20, 9), 2, status="active")  # Bravo จองไว้ 2 ชม.

    doc = lxml_html.fromstring(
        world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL)).get_data(as_text=True)
    )

    def bar(driver):
        tr = doc.xpath(f"//tr[@data-driver-id='{driver.id}']")[0]
        widths = {
            b.get("data-bar"): re.search(r"width: ([\d.]+)%", b.get("style")).group(1)
            for b in tr.xpath(".//*[@data-bar]")
        }
        marker = re.search(r"left: ([\d.]+)%", tr.xpath(".//*[@data-marker='average']")[0].get("style")).group(1)
        return widths, marker, tr.xpath(".//*[@title]/@title")

    alpha_widths, alpha_marker, _ = bar(world.driver)
    bravo_widths, bravo_marker, bravo_titles = bar(world.other_driver)
    assert alpha_widths == {"done": "100.0"}  # สูงสุด = เต็มราง ไม่มีส่วนส้ม
    assert bravo_widths == {"booked": "50.0"}  # ไม่มีส่วนน้ำเงิน
    assert alpha_marker == bravo_marker == "75.0"  # เฉลี่ย (4+2)/2 = 3 จาก 4
    assert "จองล่วงหน้า 1 งาน (2.0 ชม.)" in bravo_titles
    min_width = doc.xpath("//*[@data-bar][contains(@style, 'min-width: 2px')]")
    assert len(min_width) == 2


def test_matrix_header_has_the_title_the_subtitle_and_the_legend(world):
    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL))

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    text = " ".join(doc.xpath("//*[@data-role='unified-matrix']")[0].text_content().split())
    assert "ตารางภาระงาน" in text
    legend = doc.xpath("//*[@data-role='matrix-legend']/li")
    assert [visible_text(li) for li in legend] == ["วิ่งแล้ว", "จองล่วงหน้า", "ค่าเฉลี่ยทีม"]
    assert [li.xpath("./span/@class")[0].split()[-1] if i < 2 else "bg-accent" for i, li in enumerate(legend)] == [
        "bg-primary", "bg-secondary", "bg-accent",
    ]
    assert "รายคน" not in text and "ดัชนีความสมดุล" not in response.get_data(as_text=True)


def test_each_driver_name_links_to_their_page_with_the_date_range(world, fixed_now):
    fixed_now(NOW)

    doc = lxml_html.fromstring(
        world.client_for(world.managers["dispatcher"])
        .get(world.url(DRIVERS_URL, start_date="2026-02-01", end_date="2026-02-28"))
        .get_data(as_text=True)
    )

    links = {a.text_content().strip(): a.get("href") for a in doc.xpath("//a[@data-role='open-driver']")}
    assert set(links) == {"Alpha Driver", "Bravo Driver"}
    parsed = urlparse(links["Alpha Driver"])
    assert parsed.path == f"{DRIVERS_URL}/{world.driver.id}"
    assert parse_qs(parsed.query) == {
        "organization_id": [str(world.org.id)], "start_date": ["2026-02-01"], "end_date": ["2026-02-28"],
    }


def test_data_filters_change_the_team_cards_and_the_matrix(world, van, fixed_now):
    fixed_now(NOW)
    world.job(world.driver, DT(2026, 3, 2, 9), 2, mileage=(0, 20))  # เก๋ง
    world.job(world.driver, DT(2026, 3, 3, 9), 6, mileage=(0, 60), car=van)
    world.job(world.other_driver, DT(2026, 3, 4, 9), 4, mileage=(0, 40), car=van, request_type="airport")
    dispatcher = world.client_for(world.managers["dispatcher"])

    everything = dispatcher.get(world.url(DRIVERS_URL))
    only_vans = dispatcher.get(world.url(DRIVERS_URL, vehicle_type="ตู้"))
    only_airport = dispatcher.get(world.url(DRIVERS_URL, request_type="airport"))
    nothing = dispatcher.get(world.url(DRIVERS_URL, vehicle_type="บัส"))

    assert card_fields(everything, "overview") == {"trips": "3", "hours": "12.0", "km": "120", "avg-hours": "6.0"}
    assert card_fields(only_vans, "overview") == {"trips": "2", "hours": "10.0", "km": "100", "avg-hours": "5.0"}
    assert card_fields(only_airport, "overview") == {"trips": "1", "hours": "4.0", "km": "40", "avg-hours": "2.0"}
    assert [(n, f["workload"]) for n, f in ordered_rows(only_airport)] == [("Alpha Driver", "0.0"), ("Bravo Driver", "4.0")]
    assert card_fields(only_airport, "recommended")["recommended-name"] == "Alpha Driver"
    assert nothing.status_code == 200
    assert {f["workload"] for _, f in ordered_rows(nothing)} == {"0.0"}
    assert "ภาระงานเท่ากันทุกคน" in card_text(nothing, "recommended")


def test_display_filters_narrow_the_rows_but_keep_each_rank_and_the_team_cards(world, fixed_now):
    fixed_now(NOW)
    busy_alpha(world)
    dispatcher = world.client_for(world.managers["dispatcher"])

    everyone = dispatcher.get(world.url(DRIVERS_URL))
    free = dispatcher.get(world.url(DRIVERS_URL, availability="free"))
    busy = dispatcher.get(world.url(DRIVERS_URL, availability="busy"))
    one = dispatcher.get(world.url(DRIVERS_URL, driver=world.driver.id))

    assert [(n, f["rank"]) for n, f in ordered_rows(everyone)] == [("Bravo Driver", "1"), ("Alpha Driver", "2")]
    assert [(n, f["rank"]) for n, f in ordered_rows(free)] == [("Bravo Driver", "1")]
    assert [(n, f["rank"]) for n, f in ordered_rows(busy)] == [("Alpha Driver", "2")]  # ยังเป็นคิวที่ 2 ของทีม
    assert [(n, f["rank"]) for n, f in ordered_rows(one)] == [("Alpha Driver", "2")]
    for response in (free, busy, one):
        for card in ("overview", "queue", "recommended"):
            assert card_text(response, card) == card_text(everyone, card)
    # คนที่แนะนำไม่อยู่ในแถวที่แสดง ก็ยังแนะนำ Bravo ในการ์ด และแถว Alpha ไม่มีป้ายแนะนำ
    assert "Bravo Driver" in card_text(busy, "recommended")
    assert not lxml_html.fromstring(busy.get_data(as_text=True)).xpath("//tr//*[@data-role='recommended']")


def test_matrix_shows_the_empty_state_when_the_filters_leave_no_rows(world, fixed_now):
    fixed_now(NOW)
    world.job(world.driver, DT(2026, 3, 2, 9), 2)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, availability="busy"))

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    assert response.status_code == 200
    assert not doc.xpath("//tr[@data-role='driver-row']")
    assert "ไม่พบพนักงานขับรถ" in " ".join(doc.xpath("//*[@data-role='unified-matrix']")[0].text_content().split())
    assert card_fields(response, "overview")["hours"] == "2.0"  # การ์ดทีมยังอยู่ครบ


def test_the_team_average_uses_daisyui_tooltips_that_explain_how_it_is_calculated(world):
    give_unequal_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **span()))

    html = response.get_data(as_text=True)
    doc = lxml_html.fromstring(html)
    assert "title=\"ค่าเฉลี่ยทีม" not in html  # ไม่ใช้ title ของเบราว์เซอร์แล้ว
    # ในแถว: tooltip สั้นบรรทัดเดียว ที่เส้นชมพูและข้อความ สูง/ต่ำกว่าค่าเฉลี่ย
    markers = doc.xpath("//*[@data-marker='average']//*[contains(@class,'tooltip')]")
    labels = doc.xpath("//*[@data-field='vs-average']/ancestor::*[contains(@class,'tooltip')][1]")
    assert len(markers) == 2 and len(labels) == 2  # หนึ่งต่อแถว
    short = markers[0].get("data-tip")
    assert short.startswith("ค่าเฉลี่ยทีม ") and short.endswith("ชม./คน")
    assert all(node.get("data-tip") == short for node in markers + labels)
    # หัวคอลัมน์และคำอธิบายสี: อธิบายเต็มด้วย .tooltip-content
    explains = doc.xpath("//*[@data-role='average-explain']")
    assert len(explains) == 2
    for explain in explains:
        assert "tooltip-content" in explain.get("class").split()
        text = " ".join(explain.text_content().split())
        assert text.startswith("ค่าเฉลี่ยทีม = ") and "ชม./คน" in text
        assert "ชั่วโมงที่วิ่งแล้ว + ชั่วโมงที่จองล่วงหน้า" in text
        assert "÷ 2 คน" in text  # หารด้วยจำนวน พขร. ในทีม (ตัวอย่างนี้มี 2 คน)
        assert "ตัวกรองประเภทรถ/ประเภทงาน" in text and "นับจากเวลาปัจจุบัน" in text


def test_the_average_tooltip_is_signposted_with_info_icons_in_the_header_and_the_legend(world):
    give_unequal_jobs(world)

    response = world.client_for(world.managers["dispatcher"]).get(world.url(DRIVERS_URL, **span()))

    doc = lxml_html.fromstring(response.get_data(as_text=True))
    (header,) = doc.xpath("//th//*[@data-role='average-tip']")
    assert "tooltip" in header.get("class").split() and header.get("aria-label")
    assert header.xpath(".//i[contains(@class,'ph-info')]") and header.xpath(".//*[@data-role='average-explain']")
    (legend,) = doc.xpath("//*[@data-role='matrix-legend']//*[@data-role='average-tip-legend']")
    assert "tooltip" in legend.get("class").split()
    assert legend.xpath(".//i[contains(@class,'ph-info')]") and legend.xpath(".//*[@data-role='average-explain']")


def test_filters_sit_in_one_card_with_the_dropdowns_in_an_equal_column_grid(world):
    dispatcher = world.client_for(world.managers["dispatcher"])

    doc = lxml_html.fromstring(dispatcher.get(world.url(DRIVERS_URL)).get_data(as_text=True))
    (form,) = doc.xpath("//form[@data-role='driver-filter']")
    assert {"card", "border", "bg-base-100"} <= set(form.get("class").split())
    (grid,) = form.xpath(".//*[@data-role='filter-dropdowns']")
    cells = grid.xpath("./div")
    assert len(cells) == 4  # ประเภทรถ · ประเภทงาน · สถานะ · พนักงานขับรถ
    assert all(len(cell.xpath(".//*[@data-dropdown-select]")) == 1 for cell in cells)
    assert {"grid", "lg:grid-cols-4"} <= set(grid.get("class").split())

    # หน้ารายคนมีแค่แถวช่วงวันที่ ไม่มีกริด dropdown
    own = lxml_html.fromstring(
        driver_page(world, world.managers["dispatcher"], world.driver).get_data(as_text=True)
    )
    assert not own.xpath("//*[@data-role='filter-dropdowns']")
