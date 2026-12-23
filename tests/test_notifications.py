"""แจ้งเตือนในระบบ (กระดิ่ง): เหตุการณ์ของคำขอใช้รถส่งถึงผู้เกี่ยวข้องในองค์กรเดียวกัน"""

from lxml import html as lxml_html

from kampan.utils import notifications
from tests.test_car_reservation import (  # noqa: F401
    approve_url,
    mock_redis_queue,
    request_at_dispatcher,
    step_data,
    world,
)


def events_of(user, org):
    return [n.event for n in notifications.inbox(user, org)]


def test_submitting_a_request_notifies_the_division_head_and_records_it_for_the_requester(world):
    world.submit_request()

    assert events_of(world.supervisor, world.org) == ["submitted"]
    own = notifications.inbox(world.requester, world.org)
    assert [(n.event, n.title) for n in own] == [("submitted", "คุณยื่นคำขอใช้รถแล้ว")]
    # สิ่งที่ทำเองเริ่มเป็นยังไม่อ่านเหมือนรายการอื่น จนกว่าจะกดเปิด
    assert notifications.unread_count(world.requester, world.org) == 1
    world.client_for(world.requester).get(f"{NOTI}/{own.first().id}/open?organization_id={world.org.id}")
    assert notifications.unread_count(world.requester, world.org) == 0


def test_own_actions_show_on_the_notifications_page_as_done_by_you(world):
    world.submit_request()

    html = world.client_for(world.requester).get(
        f"{NOTI}?organization_id={world.org.id}"
    ).get_data(as_text=True)

    assert "คุณยื่นคำขอใช้รถแล้ว" in html
    assert "โดยคุณ" in html


def test_dispatcher_assigning_a_driver_notifies_the_driver_and_the_next_approver(world):
    car_application = request_at_dispatcher(world)

    world.client_for(world.dispatcher).post(
        approve_url(world, car_application), data=step_data(world, "dispatcher")
    )

    assert events_of(world.driver, world.org) == ["driver_assigned"]
    assert events_of(world.holders["vehicle_unit_head"], world.org) == ["approved"]
    # อนุมัติเอง (ใหม่สุด) + แจ้งจากขั้นผู้บังคับบัญชา
    assert events_of(world.dispatcher, world.org) == ["approved", "approved"]
    assert notifications.unread_count(world.dispatcher, world.org) == 2


NOTI = "/car_reservation/notifications"


def test_opening_a_notification_marks_it_read_and_goes_to_the_request(world):
    car_application = world.submit_request()
    notification = notifications.inbox(world.supervisor, world.org).first()

    response = world.client_for(world.supervisor).get(
        f"{NOTI}/{notification.id}/open?organization_id={world.org.id}"
    )

    assert response.status_code == 302
    assert str(car_application.id) in response.headers["Location"]
    assert notifications.unread_count(world.supervisor, world.org) == 0


def test_a_user_cannot_open_someone_elses_notification(world):
    world.submit_request()
    notification = notifications.inbox(world.supervisor, world.org).first()

    response = world.client_for(world.stranger).get(
        f"{NOTI}/{notification.id}/open?organization_id={world.org.id}"
    )

    assert response.status_code == 404
    assert notifications.unread_count(world.supervisor, world.org) == 1


def test_badge_shows_the_unread_count(world):
    world.submit_request()
    client = world.client_for(world.supervisor)

    badge = client.get(f"{NOTI}/badge?organization_id={world.org.id}").get_data(as_text=True)

    assert 'data-role="notification-count"' in badge and ">1<" in badge


def test_unread_tab_lists_only_unread_and_the_all_tab_keeps_read_ones(world):
    world.submit_request()
    notifications.send(
        world.org, [world.supervisor], module="car_reservation", event="cancelled",
        title="อ่านแล้วนะ",
    )
    read_one = notifications.inbox(world.supervisor, world.org).filter(title="อ่านแล้วนะ").first()
    notifications.mark_read(read_one)
    client = world.client_for(world.supervisor)

    unread = client.get(f"{NOTI}?organization_id={world.org.id}&tab=unread").get_data(as_text=True)
    everything = client.get(f"{NOTI}?organization_id={world.org.id}").get_data(as_text=True)

    assert "มีคำขอใช้รถรอการอนุมัติ" in unread and "อ่านแล้วนะ" not in unread
    assert 'data-role="unread-tab-count">1<' in unread
    assert "มีคำขอใช้รถรอการอนุมัติ" in everything and "อ่านแล้วนะ" in everything
    assert "วันนี้" in everything


def test_unread_tab_says_everything_is_read_when_nothing_is_left(world):
    page = world.client_for(world.supervisor).get(
        f"{NOTI}?organization_id={world.org.id}&tab=unread"
    ).get_data(as_text=True)

    assert "อ่านครบทุกรายการแล้ว" in page


def test_read_all_clears_the_unread_count(world):
    world.submit_request()

    response = world.client_for(world.supervisor).post(
        f"{NOTI}/read-all?organization_id={world.org.id}"
    )

    assert response.status_code == 302
    assert notifications.unread_count(world.supervisor, world.org) == 0


def test_the_notifications_page_lists_only_my_notifications_in_this_organization(
    world, create_org
):
    world.submit_request()
    other_org = create_org("Other Org")
    notifications.send(
        other_org, [world.supervisor], module="car_reservation", event="submitted",
        title="ของอีก org",
    )

    page = world.client_for(world.supervisor).get(f"{NOTI}?organization_id={world.org.id}")

    html = page.get_data(as_text=True)
    assert page.status_code == 200
    assert "มีคำขอใช้รถรอการอนุมัติ" in html
    assert "ของอีก org" not in html


def test_sidebar_has_a_notifications_menu_that_polls_the_unread_count(world):
    html = world.client_for(world.supervisor).get(
        f"/car_reservation/requests/?organization_id={world.org.id}"
    ).get_data(as_text=True)

    assert 'data-role="notification-menu"' in html
    assert 'data-role="notification-bell"' not in html
    assert f"{NOTI}/badge?organization_id={world.org.id}" in html
    assert "every 60s" in html


def test_the_page_numbers_match_the_request_list_and_keep_the_tab(world):
    for number in range(45):
        notifications.send(
            world.org, [world.supervisor], module="car_reservation", event="submitted", title=f"เรื่องที่ {number}"
        )
    client = world.client_for(world.supervisor)

    def open_page(page):
        response = client.get(f"{NOTI}?organization_id={world.org.id}&tab=unread&page={page}")
        assert response.status_code == 200
        return lxml_html.fromstring(response.get_data(as_text=True))

    doc = open_page(1)
    assert len(doc.xpath("//*[@data-role='notification-item']")) == 20
    links = doc.xpath("//nav[@data-role='pagination']//a[normalize-space()='3']/@href")
    assert links and all("tab=unread" in link and "page=3" in link for link in links)
    # หน้าที่เกินมาแสดงหน้าสุดท้าย ไม่ใช่ 404
    for page in (3, 99):
        assert len(open_page(page).xpath("//*[@data-role='notification-item']")) == 5


def test_stray_query_arguments_do_not_break_the_page_links(world):
    for number in range(21):
        notifications.send(
            world.org, [world.supervisor], module="car_reservation", event="submitted", title=f"เรื่องที่ {number}"
        )

    for stray in ("endpoint=x", "_method=PUT"):
        response = world.client_for(world.supervisor).get(f"{NOTI}?organization_id={world.org.id}&{stray}")
        assert response.status_code == 200
