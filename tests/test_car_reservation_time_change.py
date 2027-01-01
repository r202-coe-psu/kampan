"""แทรกงานเข้างานหลัก และแก้เวลางาน (#131): กติกาเวลาชน สิทธิ์ การแจ้งเตือน และการถอยกลับ"""

import datetime
from urllib.parse import urlencode

import pytest
from lxml import html as lxml_html

from kampan import models
from kampan.utils import car_reservation_email, notifications
from kampan.utils import car_reservation_flow as flow
from tests.test_car_reservation import (  # noqa: F401 (fixtures)
    BASE,
    DAY,
    assigned_request,
    assignment_id_of,
    detail_url,
    email_jobs,
    insert_data,
    insert_jobs,
    insert_url,
    insert_world,
    mock_redis_queue,
    post_insert,
    time_data,
    world,
)

HOUR = datetime.timedelta(hours=1)


@pytest.fixture
def jobs(insert_world):
    """insert_world + ทางลัดสร้างงานและเรียกหน้าแก้เวลา"""
    w = insert_world
    w.main = w.main_job
    w.other_driver = w.add_driver("Other", "Driver")
    w.dispatcher_client = w.client_for(w.dispatcher)

    def job(start, end, car=None, driver=None, **fields):
        reservation = assigned_request(
            w, DAY + start * HOUR, DAY + end * HOUR, car=car or w.car, driver=driver or w.driver
        )
        for name, value in fields.items():
            setattr(reservation, name, value)
        return reservation.save()

    def url(reservation, action, org=None):
        return f"{BASE}/{reservation.id}/{action}?organization_id={(org or w.org).id}"

    w.job = job
    w.url = url
    w.post_time = lambda reservation, **new: w.dispatcher_client.post(
        url(reservation, "time"), data=time_data(reservation, **new)
    )
    w.check_time = lambda reservation, **new: w.dispatcher_client.get(
        check_url(reservation, w.org, **new)
    ).get_data(as_text=True)
    return w


def check_url(reservation, org, **new):
    query = urlencode({"organization_id": str(org.id), **time_data(reservation, **new)})
    return f"{BASE}/{reservation.id}/time_check?{query}"


def times(start, end, pickup=""):
    return flow.TripTimes(DAY + start * HOUR, DAY + end * HOUR, pickup)


def key_of(reservation):
    """MainJob.key ของงานที่มีรถคันเดียว"""
    return str(assignment_id_of(reservation))


def fresh(reservation):
    return models.CarReservation.objects.get(id=reservation.id)


def add_second_car(w, reservation):
    reservation.assignments.append(models.CarAssignment(car=w.second_car, driver=w.other_driver))
    return reservation.save()


# ---- แก้เวลา: กติกา ----


def test_the_dispatcher_changes_the_time_and_it_is_logged(jobs):
    jobs.main.pickup_time = "07:30"
    jobs.main.save()

    response = jobs.post_time(
        jobs.main, departure_time="09:00", return_time="18:30", pickup_time="08:15"
    )

    assert response.status_code == 302
    saved = fresh(jobs.main)
    assert flow.TripTimes.of(saved) == times(1, 10.5, "08:15")
    log = saved.audit_logs[-1]
    assert (log.action, log.actor) == ("time_changed", jobs.dispatcher)
    page = jobs.dispatcher_client.get(detail_url(jobs, saved)).get_data(as_text=True)
    assert "แก้เวลางาน" in page


def test_an_unchanged_time_saves_and_sends_nothing(jobs, mock_redis_queue):
    response = jobs.post_time(jobs.main)

    assert response.status_code == 302
    assert fresh(jobs.main).audit_logs == jobs.main.audit_logs
    assert email_jobs(mock_redis_queue, "time_changed") == []


@pytest.mark.parametrize("same", ["car", "driver"])
def test_a_clash_of_the_car_or_the_driver_blocks_the_change(jobs, same):
    other = (
        jobs.job(10, 12, driver=jobs.other_driver)
        if same == "car"
        else jobs.job(10, 12, car=jobs.second_car)
    )

    response = jobs.post_time(jobs.main, return_time="19:00")

    page = response.get_data(as_text=True)
    subject = "รถ กก 1234" if same == "car" else f"พขร. {jobs.driver.get_name()}"
    assert response.status_code == 200
    assert f"{subject} ชนกับงาน งานเดิม" in page
    assert detail_url(jobs, other).replace("&", "&amp;") in page
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)
    # หน้าต่างแก้เวลาเปิดค้างพร้อมเวลาที่กรอก
    doc = lxml_html.fromstring(page)
    assert doc.xpath("//dialog[@id='time-modal']//input[@name='new-return_time']/@value") == ["19:00"]
    assert "getElementById('time-modal').showModal();</script>" in page


def test_a_diis_loan_blocks_the_change(jobs):
    models.vehicle_applications.CarApplication(
        organization=jobs.org,
        car=jobs.car,
        location="ตรัง",
        status="active",
        using_type="general",
        request_reason="ยืม",
        departure_datetime=DAY + 10 * HOUR,
        return_datetime=DAY + 12 * HOUR,
    ).save()

    assert "ใบยืมรถในระบบยืมรถเดิม" in jobs.post_time(jobs.main, return_time="19:00").get_data(as_text=True)
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


def test_back_to_back_jobs_do_not_clash(jobs):
    jobs.job(10, 12)

    assert jobs.post_time(jobs.main, return_time="18:00").status_code == 302
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 10)


@pytest.mark.parametrize("status", ["cancelled", "denied", "completed"])
def test_a_job_that_no_longer_uses_the_car_does_not_clash(jobs, status):
    jobs.job(10, 12, status=status)

    assert jobs.post_time(jobs.main, return_time="19:00").status_code == 302


def test_every_open_car_of_the_request_is_checked(jobs):
    main = add_second_car(jobs, jobs.main)
    jobs.job(10, 12, car=jobs.second_car, driver=jobs.add_driver("Third", "Driver"))

    with pytest.raises(flow.ScheduleConflictError) as error:
        flow.change_time(main, jobs.dispatcher, times(0, 11))

    assert [c.subject for c in error.value.conflicts] == ["รถ ขข 5678"]


def test_a_closed_car_of_the_request_is_not_checked(jobs):
    main = add_second_car(jobs, jobs.main)
    main.assignments[1].completed_at = DAY
    main.save()
    jobs.job(10, 12, car=jobs.second_car, driver=jobs.other_driver)

    assert flow.change_time(main, jobs.dispatcher, times(0, 11)) == times(0, 9)


def test_an_existing_driver_clash_must_be_solved_before_a_new_time_is_saved(jobs):
    jobs.job(1, 2, car=jobs.second_car)

    with pytest.raises(flow.ScheduleConflictError):
        flow.change_time(jobs.main, jobs.dispatcher, times(0, 8))


def test_an_old_insert_with_the_same_car_and_driver_does_not_clash(jobs):
    insert = jobs.job(2, 3, is_insert=True)

    assert flow.change_time(jobs.main, jobs.dispatcher, times(1, 10)) == times(0, 9)
    assert flow.change_time(insert, jobs.dispatcher, times(3, 5)) == times(2, 3)


@pytest.mark.parametrize(
    "new, message",
    [
        ({"return_time": "08:00"}, flow.TRIP_END_NOT_AFTER_START),
        ({"return_time": ""}, "กรุณากรอก"),
    ],
)
def test_wrong_times_are_refused(jobs, new, message):
    response = jobs.post_time(jobs.main, **new)

    assert response.status_code == 200
    assert message in response.get_data(as_text=True)
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


def test_a_pickup_time_cannot_be_removed(jobs):
    jobs.main.pickup_time = "07:30"
    jobs.main.save()

    response = jobs.post_time(jobs.main, return_time="18:00", pickup_time="")

    assert response.status_code == 200
    assert "กรุณากรอกเวลารับ" in response.get_data(as_text=True)
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9, "07:30")


def test_a_started_job_can_still_change_but_a_closed_one_cannot(jobs):
    jobs.main.assignments[0].started_at = DAY
    jobs.main.save()
    assert jobs.post_time(jobs.main, return_time="18:00").status_code == 302

    main = fresh(jobs.main)
    main.assignments[0].completed_at = DAY
    main.save()
    page = jobs.dispatcher_client.get(detail_url(jobs, main)).get_data(as_text=True)
    jobs.post_time(main, return_time="19:00")

    assert 'data-role="open-change-time"' not in page
    assert 'data-role="insert-into"' not in page
    assert flow.TripTimes.of(fresh(main)) == times(0, 10)


@pytest.mark.parametrize("status", ["pending", "completed", "denied", "cancelled"])
def test_only_an_active_job_can_change(jobs, status):
    jobs.main.status = status
    jobs.main.save()

    jobs.post_time(jobs.main, return_time="18:00")

    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


# ---- แก้พร้อมกัน ----


def test_a_form_opened_before_someone_elses_change_does_not_overwrite_it(jobs):
    stale = time_data(jobs.main, return_time="20:00")
    jobs.post_time(jobs.main, return_time="18:00")

    response = jobs.dispatcher_client.post(jobs.url(jobs.main, "time"), data=stale)

    page = jobs.dispatcher_client.get(response.location).get_data(as_text=True)
    assert flow.TRIP_CHANGED_RELOAD in page
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 10)


def test_a_change_between_the_check_and_the_write_is_not_overwritten(jobs, monkeypatch):
    real = flow.check_times

    def then_someone_else_saves(app, new):
        real(app, new)
        models.CarReservation.objects(id=app.id).update_one(set__return_datetime=DAY + 10 * HOUR)

    monkeypatch.setattr(flow, "check_times", then_someone_else_saves)

    with pytest.raises(flow.ConcurrentChangeError):
        flow.change_time(jobs.main, jobs.dispatcher, times(0, 12))
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 10)


def test_a_clash_that_appears_while_saving_puts_the_old_time_back(jobs, monkeypatch):
    real = flow.check_times

    def then_another_job_is_saved(app, new):
        real(app, new)
        jobs.job(10, 12)

    monkeypatch.setattr(flow, "check_times", then_another_job_is_saved)

    with pytest.raises(flow.ScheduleConflictError):
        flow.change_time(jobs.main, jobs.dispatcher, times(0, 11))
    saved = fresh(jobs.main)
    assert flow.TripTimes.of(saved) == times(0, 9)
    assert [log.action for log in saved.audit_logs if log.action == "time_changed"] == []


# ---- แทรกงานพร้อมแก้เวลางานหลัก ----


def test_an_insert_saves_the_new_main_time_with_it_and_tells_it_in_one_email(jobs, mock_redis_queue):
    response = post_insert(jobs, **time_data(jobs.main, return_time="18:00"))

    assert response.status_code == 302, response.get_data(as_text=True)
    assert len(insert_jobs(jobs)) == 1
    main = fresh(jobs.main)
    assert flow.TripTimes.of(main) == times(0, 10)
    assert [log.action for log in main.audit_logs].count("time_changed") == 0
    assert [(c.field, c.new[-5:]) for c in main.audit_logs[-1].changes] == [("return_datetime", "18:00")]
    assert email_jobs(mock_redis_queue, "time_changed") == []
    sent = email_jobs(mock_redis_queue, "inserted")
    told = [address for job in sent for address in job[2]]
    assert sorted(told) == sorted([jobs.requester.email, jobs.driver.email])
    for job in sent:
        subject, body = car_reservation_email._render_file("inserted", job[4])
        assert "มีงานแทรก และเวลาเดินทางเปลี่ยน" in subject
        assert "สนามบินหาดใหญ่" in body and "ไปรับพัสดุด่วน" in body
        assert "17:00" in body.split("เวลาใหม่")[0] and "18:00" in body.split("เวลาใหม่")[1]
    for user in (jobs.requester, jobs.driver):
        [notice] = [n for n in notifications.inbox(user, jobs.org) if n.event == "inserted"]
        assert "สนามบินหาดใหญ่" in notice.message and "08:00 - 18:00" in notice.message


def test_an_insert_without_a_new_time_says_the_time_is_the_same(jobs, mock_redis_queue):
    post_insert(jobs)

    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)
    for job in email_jobs(mock_redis_queue, "inserted"):
        subject, body = car_reservation_email._render_file("inserted", job[4])
        assert "เวลาเดินทางเปลี่ยน" not in subject + body
        assert "(ไม่เปลี่ยน)" in body


def test_before_the_reveal_date_an_insert_does_not_tell_the_requester_the_car(jobs, mock_redis_queue):
    assert flow.assignment_hidden_from_requester(jobs.main)

    post_insert(jobs)

    for job in email_jobs(mock_redis_queue, "inserted"):
        _, body = car_reservation_email._render_file("inserted", job[4])
        secrets = ("กก 1234", jobs.driver.get_name(), "สถานะ: ")
        if jobs.requester.email in job[2]:
            assert not [secret for secret in secrets if secret in body]
        else:
            assert all(secret in body for secret in secrets)


def test_a_clash_of_the_new_time_saves_neither(jobs):
    jobs.job(10, 12, driver=jobs.other_driver)

    response = post_insert(jobs, **time_data(jobs.main, return_time="19:00"))

    assert response.status_code == 200
    assert "ชนกับงาน งานเดิม" in response.get_data(as_text=True)
    assert insert_jobs(jobs) == []
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


def test_a_clash_that_appears_while_inserting_undoes_everything(jobs, monkeypatch):
    real = flow.check_times

    def then_another_job_is_saved(app, new):
        real(app, new)
        jobs.job(10, 12)

    monkeypatch.setattr(flow, "check_times", then_another_job_is_saved)

    with pytest.raises(flow.ScheduleConflictError):
        flow.insert_job(
            jobs.main, jobs.dispatcher, jobs.main.first_assignment, "ในมอ", "ด่วน", times=times(0, 11)
        )
    saved = fresh(jobs.main)
    assert flow.TripTimes.of(saved) == times(0, 9)
    assert saved.inserted_jobs == []
    assert "inserted" not in [log.action for log in saved.audit_logs]


def test_a_car_closed_while_inserting_gets_no_job(jobs, monkeypatch):
    main = add_second_car(jobs, jobs.main)
    real = flow._check_seen

    def then_the_driver_closes(app, seen):
        real(app, seen)
        models.CarReservation._get_collection().update_one(
            {"_id": app.id}, {"$set": {"assignments.1.completed_at": DAY}}
        )

    monkeypatch.setattr(flow, "_check_seen", then_the_driver_closes)

    with pytest.raises(flow.ConcurrentChangeError):
        flow.insert_job(main, jobs.dispatcher, main.assignments[1], "ในมอ", "ด่วน")
    assert insert_jobs(jobs) == []


def test_two_inserts_stay_in_the_order_they_were_added(jobs):
    post_insert(jobs, location="ที่หนึ่ง")
    post_insert(jobs, location="ที่สอง")

    assert [job.location for job in insert_jobs(jobs)] == ["ที่หนึ่ง", "ที่สอง"]


def test_an_insert_without_a_main_job_is_refused(jobs):
    page = post_insert(jobs, main_job="").get_data(as_text=True)

    assert flow.INSERT_MAIN_JOB_REQUIRED in page
    assert insert_jobs(jobs) == []


@pytest.mark.parametrize("status", ["pending", "completed", "denied", "cancelled"])
def test_an_insert_into_a_job_that_is_not_active_is_refused(jobs, status):
    jobs.main.status = status
    jobs.main.save()

    assert flow.TRIP_CHANGED_RELOAD in post_insert(jobs).get_data(as_text=True)
    assert insert_jobs(jobs) == []


def test_a_job_cannot_be_put_into_an_old_insert(jobs):
    insert = jobs.job(2, 3, is_insert=True)

    response = post_insert(jobs, main_job=key_of(insert), **time_data(insert))

    assert response.status_code == 200
    assert insert_jobs(jobs) == []


def test_a_stale_insert_page_shows_the_latest_main_time_and_keeps_the_insert_fields(jobs):
    stale = insert_data(jobs, location="ท่าเรือ", **time_data(jobs.main, return_time="20:00"))
    jobs.post_time(jobs.main, return_time="18:00")

    page = jobs.dispatcher_client.post(insert_url(jobs), data=stale).get_data(as_text=True)

    doc = lxml_html.fromstring(page)
    assert flow.TRIP_CHANGED_RELOAD in page
    assert doc.xpath("//input[@name='new-return_time']/@value") == ["18:00"]
    assert doc.xpath("//input[@name='new-seen']/@value") == [times(0, 10).token]
    assert doc.xpath("//input[@name='location']/@value") == ["ท่าเรือ"]
    assert insert_jobs(jobs) == []
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 10)


def test_one_car_of_a_two_car_job_is_chosen(jobs):
    main = add_second_car(jobs, jobs.main)

    response = post_insert(jobs, main_job=str(main.assignments[1].assignment_id))

    assert response.status_code == 302, response.get_data(as_text=True)
    [insert] = insert_jobs(jobs)
    assert insert.assignment_id == main.assignments[1].assignment_id
    saved = fresh(main)
    assert saved.inserted_jobs_of(saved.assignments[0]) == []
    assert saved.inserted_jobs_of(saved.assignments[1]) == [insert]


# ---- ค้นหางานหลัก ----


def found(w, **params):
    page = w.dispatcher_client.get(
        f"{BASE}/insert/jobs", query_string={"organization_id": str(w.org.id), **params}
    )
    assert page.status_code == 200
    return lxml_html.fromstring(f"<div>{page.get_data(as_text=True)}</div>").xpath(
        "//*[@data-role='main-job-option']/@data-key"
    )


def test_main_jobs_are_listed_per_open_car_by_departure(jobs):
    early = jobs.job(-5, -2)
    main = add_second_car(jobs, jobs.main)
    jobs.job(30, 31, status="pending")
    jobs.job(40, 41, is_insert=True)

    assert found(jobs) == [
        key_of(early),
        *(str(a.assignment_id) for a in main.assignments),
    ]


def test_main_jobs_can_be_searched_and_filtered(jobs):
    airport = jobs.job(
        48, 50, car=jobs.second_car, driver=jobs.other_driver,
        request_type="airport", request_reason="รับวิทยากร", location="สนามบิน",
    )
    main, other = key_of(jobs.main), key_of(airport)

    assert found(jobs, q="วิทยากร") == [other]
    assert found(jobs, q="สนามบิน") == [other]
    assert found(jobs, q="ขข 5678") == [other]
    assert found(jobs, q="Other") == [other]
    assert found(jobs, q="Requester") == [main, other]
    assert found(jobs, q="วิทยากร 1234") == []
    assert found(jobs, q=".*") == []
    assert found(jobs, request_type="airport") == [other]
    assert found(jobs, request_type="welfare") == []
    assert found(jobs, date=DAY.date().isoformat()) == [main]
    assert found(jobs, date=(DAY + 48 * HOUR).date().isoformat()) == [other]
    assert found(jobs, date="bad", request_type="bad") == [main, other]


def test_the_list_stops_at_the_limit_and_says_so(jobs, monkeypatch):
    monkeypatch.setattr(flow.find_main_jobs, "__defaults__", ("", "", None, 2))
    jobs.job(20, 21)
    url = f"{BASE}/insert/jobs?organization_id={jobs.org.id}"
    assert 'data-role="main-jobs-more"' not in jobs.dispatcher_client.get(url).get_data(as_text=True)

    jobs.job(30, 31)

    assert len(found(jobs)) == 2
    assert 'data-role="main-jobs-more"' in jobs.dispatcher_client.get(url).get_data(as_text=True)
    assert "ไม่พบงานที่แทรกได้" in jobs.dispatcher_client.get(url + "&q=ไม่มีแน่").get_data(as_text=True)


def test_choosing_a_main_job_prefills_the_page(jobs):
    key = key_of(jobs.main)

    for url in (f"{insert_url(jobs)}&main={key}", f"{BASE}/insert/jobs/{key}?organization_id={jobs.org.id}"):
        page = jobs.dispatcher_client.get(url).get_data(as_text=True)
        doc = lxml_html.fromstring(page)
        assert doc.xpath("//input[@name='main_job']/@value") == [key]
        assert doc.xpath("//input[@name='new-departure_time']/@value") == ["08:00"]
        assert doc.xpath("//input[@name='new-return_time']/@value") == ["17:00"]
        assert "กก 1234" in doc.xpath("string(//*[@data-role='main-job-car'])")
        assert jobs.driver.get_name() in doc.xpath("string(//*[@data-role='main-job-driver'])")
        assert f"{DAY:%d/%m/%Y} 08:00 - 17:00" in page


@pytest.mark.parametrize(
    "new, state",
    [
        ({}, "unchanged"),
        ({"return_time": "18:00"}, "free"),
        ({"return_time": "19:00"}, "error"),
        ({"return_time": "07:00"}, "error"),
        ({"return_time": ""}, "incomplete"),
    ],
)
def test_the_live_check_uses_the_rules_of_saving(jobs, new, state):
    jobs.job(10, 12)

    page = jobs.check_time(jobs.main, **new)

    assert f'data-state="{state}"' in page
    assert ("ชนกับงาน งานเดิม" in page) == (new.get("return_time") == "19:00")
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


# ---- หน้ารายละเอียด ----


def inserted_on(page):
    return lxml_html.fromstring(page).xpath("//*[@data-role='inserted-job']")


def test_the_detail_page_lists_the_inserted_jobs(jobs):
    post_insert(jobs)

    page = jobs.dispatcher_client.get(detail_url(jobs, jobs.main)).get_data(as_text=True)

    [job] = inserted_on(page)
    for text in ("สนามบินหาดใหญ่", "ไปรับพัสดุด่วน", "กก 1234"):
        assert text in job.text_content()


def test_the_requester_sees_the_inserted_job_but_not_the_car_or_the_buttons(jobs):
    post_insert(jobs)

    page = jobs.client_for(jobs.requester).get(detail_url(jobs, jobs.main)).get_data(as_text=True)

    [job] = inserted_on(page)
    assert "สนามบินหาดใหญ่" in job.text_content()
    assert "กก 1234" not in page
    for role in ("insert-into", "open-change-time", "time-modal"):
        assert f'data-role="{role}"' not in page


def test_the_insert_button_offers_each_open_car(jobs):
    main = add_second_car(jobs, jobs.main)

    doc = lxml_html.fromstring(jobs.dispatcher_client.get(detail_url(jobs, main)).get_data(as_text=True))

    links = doc.xpath("//a[@data-role='insert-into']/@href")
    assert len(links) == 2
    for link, assignment in zip(links, main.assignments):
        assert f"main={assignment.assignment_id}" in link
    assert "เวลาใหม่มีผลกับทุกคัน" in doc.xpath("string(//dialog[@id='time-modal'])")


# ---- แจ้งเตือน ----


def test_requester_contact_and_drivers_are_told_the_old_and_new_times(jobs, mock_redis_queue):
    main = add_second_car(jobs, jobs.main)
    main.contact_email = "contact@example.com"
    main.save()

    jobs.post_time(main, return_time="18:00")

    sent = email_jobs(mock_redis_queue, "time_changed")
    told = {address for job in sent for address in job[2]}
    assert told == {jobs.requester.email, "contact@example.com", jobs.driver.email, jobs.other_driver.email}
    for job in sent:
        subject, body = car_reservation_email._render_file("time_changed", job[4])
        assert "เวลาเดินทางเปลี่ยน" in subject
        assert "17:00" in body.split("เวลาใหม่")[0] and "18:00" in body.split("เวลาใหม่")[1]
    for user in (jobs.requester, jobs.driver, jobs.other_driver):
        [notice] = [n for n in notifications.inbox(user, jobs.org) if n.event == "time_changed"]
        assert "08:00 - 17:00" in notice.message and "08:00 - 18:00" in notice.message


def test_before_the_reveal_date_the_requester_is_not_told_the_car_driver_or_status(jobs, mock_redis_queue):
    assert flow.assignment_hidden_from_requester(jobs.main)

    jobs.post_time(jobs.main, return_time="18:00")

    for job in email_jobs(mock_redis_queue, "time_changed"):
        _, body = car_reservation_email._render_file("time_changed", job[4])
        secrets = ("กก 1234", jobs.driver.get_name(), "สถานะ: ")
        if jobs.requester.email in job[2]:
            assert jobs.driver.email not in job[2]
            assert not [secret for secret in secrets if secret in body]
        else:
            assert all(secret in body for secret in secrets)
    [notice] = [n for n in notifications.inbox(jobs.requester, jobs.org) if n.event == "time_changed"]
    assert "กก 1234" not in notice.message + notice.title
    page = jobs.client_for(jobs.requester).get(detail_url(jobs, jobs.main)).get_data(as_text=True)
    assert "แก้เวลางาน" in page and "กก 1234" not in page


# ---- สิทธิ์และหน่วยงาน ----


def call_endpoints(w, client, org):
    """เรียกทุก endpoint ใหม่ด้วยข้อมูลที่ถูกต้องของงานใน w: {ชื่อ: response}"""
    key = key_of(w.main)
    new = time_data(w.main, return_time="18:00")
    return {
        "insert": client.get(f"{BASE}/insert?organization_id={org.id}&main={key}"),
        "insert_post": client.post(f"{BASE}/insert?organization_id={org.id}", data=insert_data(w)),
        "jobs": client.get(f"{BASE}/insert/jobs?organization_id={org.id}"),
        "job": client.get(f"{BASE}/insert/jobs/{key}?organization_id={org.id}"),
        "check": client.get(check_url(w.main, org, return_time="18:00")),
        "time": client.post(w.url(w.main, "time", org), data=new),
    }


@pytest.mark.parametrize("who", ["requester", "supervisor", "stranger", "driver"])
def test_people_who_are_not_dispatchers_cannot_call_any_endpoint(jobs, who):
    responses = call_endpoints(jobs, jobs.client_for(getattr(jobs, who)), jobs.org)

    for name, response in responses.items():
        assert response.status_code in (302, 403), name
        assert detail_url(jobs, jobs.main) not in (response.location or ""), name
    assert insert_jobs(jobs) == []
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


def test_a_system_admin_without_the_role_cannot_call_any_endpoint(jobs, create_user, assign_user_to_org):
    admin = create_user("System", "Admin", roles=["admin"])
    assign_user_to_org(admin, jobs.org, roles=["staff"])

    responses = call_endpoints(jobs, jobs.client_for(admin), jobs.org)

    # 403 ถูก error handler ของแอปเปลี่ยนเป็น redirect
    for name, response in responses.items():
        assert response.status_code in (302, 403), name
        assert detail_url(jobs, jobs.main) not in (response.location or ""), name
    assert insert_jobs(jobs) == []
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


def test_a_dispatcher_of_another_organization_cannot_reach_the_job(
    jobs, create_org, create_user, assign_user_to_org
):
    other = create_org("Other Org")
    other.enabled_modules = ["car_reservation"]
    other.enabled_roles = ["dispatcher"]
    other.save()
    outsider = create_user("Out", "Sider")
    assign_user_to_org(outsider, other, roles=["dispatcher"])
    client = jobs.client_for(outsider)

    # ใช้หน่วยงานของตัวเองแต่ id งานของหน่วยงานอื่น
    own = call_endpoints(jobs, client, other)
    assert {n: own[n].status_code for n in ("job", "check", "time")} == dict.fromkeys(("job", "check", "time"), 404)
    for name in ("insert", "insert_post", "jobs"):
        assert "กก 1234" not in own[name].get_data(as_text=True), name
    # อ้างหน่วยงานที่ตัวเองไม่ได้อยู่
    for name, response in call_endpoints(jobs, client, jobs.org).items():
        assert response.status_code in (302, 403, 404), name
        assert "กก 1234" not in response.get_data(as_text=True), name
    assert insert_jobs(jobs) == []
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


# ---- กดซ้ำ ฟอร์มหมดอายุ และค่าที่ผิดปกติ ----


INSERT_ID = "0123456789abcdef01234567"


def test_pressing_save_twice_inserts_the_job_once(jobs, mock_redis_queue):
    data = insert_data(jobs, insert_id=INSERT_ID, **time_data(jobs.main, return_time="18:00"))

    responses = [jobs.dispatcher_client.post(insert_url(jobs), data=data) for _ in range(2)]

    assert [r.status_code for r in responses] == [302, 302]
    assert responses[1].location.endswith(detail_url(jobs, jobs.main))
    assert len(insert_jobs(jobs)) == 1
    told = [address for job in email_jobs(mock_redis_queue, "inserted") for address in job[2]]
    assert sorted(told) == sorted([jobs.requester.email, jobs.driver.email])


def test_a_second_save_that_arrives_while_the_first_is_saving_is_not_added(jobs):
    stale = fresh(jobs.main)
    save = lambda app: flow.insert_job(  # noqa: E731
        app, jobs.dispatcher, app.assignments[0], "ท่าเรือ", "รับเอกสาร", insert_id=INSERT_ID
    )
    save(jobs.main)

    with pytest.raises(flow.AlreadyInsertedError):
        save(stale)
    assert len(insert_jobs(jobs)) == 1


def test_going_back_to_enter_another_job_in_the_same_form_adds_it(jobs):
    for place in ("ท่าเรือ", "สถานีรถไฟ"):
        post_insert(jobs, insert_id=INSERT_ID, location=place)

    saved = insert_jobs(jobs)
    assert [job.location for job in saved] == ["ท่าเรือ", "สถานีรถไฟ"]
    assert saved[0].insert_id != saved[1].insert_id


def test_the_insert_page_carries_an_id_for_the_new_job(jobs):
    ids = [
        lxml_html.fromstring(jobs.dispatcher_client.get(insert_url(jobs)).get_data(as_text=True)).xpath(
            "//form[@data-role='insert-form']//input[@name='insert_id']/@value"
        )
        for _ in range(2)
    ]

    assert len(ids[0]) == 1 and ids[0] != ids[1]


def test_saving_without_a_csrf_token_changes_nothing_and_says_so(jobs, app, monkeypatch):
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)

    changed = jobs.post_time(jobs.main, return_time="18:00")
    inserted = post_insert(jobs)

    assert changed.status_code == 400
    assert inserted.status_code == 200
    assert "เปิดหน้านี้ไว้นานเกินไป" in inserted.get_data(as_text=True)
    assert insert_jobs(jobs) == []
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


def test_a_form_without_the_time_it_was_opened_with_is_refused(jobs):
    data = time_data(jobs.main, return_time="18:00")
    del data["new-seen"]

    jobs.dispatcher_client.post(jobs.url(jobs.main, "time"), data=data)

    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


@pytest.mark.parametrize("new", [{"departure_date": "0001-01-01"}, {"return_date": "2570-01-21"}])
def test_a_mistyped_year_is_refused(jobs, new):
    response = jobs.post_time(jobs.main, **new)

    assert response.status_code == 200
    assert flow.TRIP_SHIFT_TOO_FAR in response.get_data(as_text=True)
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 9)


def test_a_job_can_end_after_midnight(jobs):
    next_day = (DAY + 24 * HOUR).date().isoformat()

    assert jobs.post_time(jobs.main, return_date=next_day, return_time="02:00").status_code == 302
    assert flow.TripTimes.of(fresh(jobs.main)) == times(0, 18)


@pytest.mark.parametrize("query", ["date=9999-12-31", "date=abc", "q=%00", "q=(.*", "main=zzz", "request_type=zzz"])
def test_odd_search_values_do_not_break_the_page(jobs, query):
    for path in ("insert", "insert/jobs"):
        page = jobs.dispatcher_client.get(f"{BASE}/{path}?organization_id={jobs.org.id}&{query}")
        assert page.status_code == 200, path


def test_overdue_jobs_come_after_the_ones_still_to_come(jobs):
    older = jobs.job(-24 * 90, -24 * 90 + 2)
    old = jobs.job(-24 * 60, -24 * 60 + 2)
    later = jobs.job(24, 26)

    found_jobs, has_more = flow.find_main_jobs(jobs.org)

    assert [job.reservation.id for job in found_jobs] == [jobs.main.id, later.id, old.id, older.id]
    assert not has_more
    assert [j.reservation.id for j in flow.find_main_jobs(jobs.org, date=(DAY - 60 * 24 * HOUR).date())[0]] == [old.id]


def test_the_list_loads_cars_and_people_together(jobs, monkeypatch):
    import mongomock

    for day in range(1, 11):
        car = models.vehicles.Car(license_plate=f"คค {day}", organization=jobs.org, status="active").save()
        jobs.job(24 * day, 24 * day + 2, car=car, driver=jobs.add_driver(f"Driver{day}", "Many"))
    calls = []
    real = mongomock.Collection.find
    monkeypatch.setattr(
        mongomock.Collection, "find", lambda self, *a, **kw: calls.append(self.name) or real(self, *a, **kw)
    )

    found_jobs, _ = flow.find_main_jobs(jobs.org)
    names = [(j.reservation.creator.get_name(), j.assignment.driver.get_name()) for j in found_jobs]

    assert len(names) == 11
    assert len(calls) <= 10, calls
