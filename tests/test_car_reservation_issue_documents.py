"""หน้า "คำขอของฉัน": แถว/การ์ดของคำขอที่ผู้ดูออกเอกสารได้ มีเมนู "ออกเอกสาร" ที่ลิสต์เฉพาะเอกสารที่ผู้ดูออกได้"""

import datetime
from unittest.mock import MagicMock, patch

import pytest
from lxml import html as lxml_html

from kampan import models
from kampan.web import redis_rq

BASE = "/car_reservation/requests"


@pytest.fixture(autouse=True)
def mock_redis_queue():
    with patch.object(redis_rq.redis_queue, "queue", MagicMock(), create=True):
        yield


@pytest.fixture
def world(app, create_org, create_user, assign_user_to_org, login_as, create_car):
    org = create_org("Issue Org")
    org.enabled_modules = ["car_reservation"]
    org.save()

    class Setup:
        pass

    s = Setup()
    s.org = org
    s.requester = create_user("Requester", "Issue")
    assign_user_to_org(s.requester, org, roles=["staff"])
    s.head = create_user("Head", "Issue")
    assign_user_to_org(s.head, org, roles=["head"])
    s.finance = create_user("Money", "Issue")
    assign_user_to_org(s.finance, org, roles=["finance"])
    s.driver = create_user("สมชาย", "ใจดี")
    assign_user_to_org(s.driver, org, roles=["driver"])
    s.car = create_car(org, "กก 1234", vehicle_type="เก๋ง")
    s.car2 = create_car(org, "ขข 5678", vehicle_type="เก๋ง")

    def assignment(car):
        return models.CarAssignment(
            car=car,
            driver=s.driver,
            started_at=datetime.datetime(2026, 11, 20, 8, 40),
            completed_at=datetime.datetime(2026, 11, 20, 16, 10),
        )

    def reservation(creator, request_type="domestic", status="completed", cars=None, sent=True):
        cars = [s.car] if cars is None else cars
        return models.CarReservation(
            organization=org,
            creator=creator,
            requester_unit="คณะวิศวกรรมศาสตร์",
            phone="081-234-5678",
            request_type=request_type,
            province_scope="in_province" if request_type == "domestic" else None,
            location="กรุงเทพฯ",
            request_reason="ประชุม",
            departure_datetime=datetime.datetime(2026, 11, 20, 8, 30),
            return_datetime=datetime.datetime(2026, 11, 20, 16, 30),
            status=status,
            route_snapshot=["supervisor", "dispatcher"],
            current_step=2,
            reimbursement_sent_at=(
                datetime.datetime(2026, 11, 21, 9, 0) if sent and status == "completed" else None
            ),
            assignments=[assignment(car) for car in cars],
        ).save()

    s.reservation = reservation

    def page(user):
        client = login_as(app.test_client(), user)
        response = client.get(f"{BASE}/?organization_id={org.id}")
        assert response.status_code == 200
        return lxml_html.fromstring(response.data)

    s.page = page
    return s


def controls(doc, within):
    """เมนูออกเอกสารใน within (tr ของตาราง หรือการ์ดมือถือ)"""
    return doc.xpath(f"{within}//*[@data-role='issue-documents']")


ROW = "//tr[.//*[@data-role='view-request']]"
CARD = "//*[@data-role='request-card']"


def items(control, role):
    return control.xpath(f".//*[@data-role='{role}']")


def download_action(item):
    """ใบขอใช้รถดาวน์โหลดด้วยปุ่ม submit ของฟอร์ม POST (ไม่ใช่ลิงก์ GET) ที่ปุ่มอ้างด้วย form=: คืน action ของฟอร์มนั้น"""
    assert item.tag == "button" and item.get("type") == "submit"
    (form,) = item.xpath(f"//form[@id='{item.get('form')}']")
    assert form.get("method") == "post"
    return form.get("action")


def test_requester_without_finance_role_gets_only_the_paper_on_a_completed_request(world):
    world.reservation(world.requester)
    doc = world.page(world.requester)

    for where in (ROW, CARD):
        (control,) = controls(doc, where)
        (paper,) = items(control, "issue-paper")
        assert "/paper" in download_action(paper)
        assert items(control, "issue-finance") == []


def test_finance_officer_who_created_a_domestic_request_gets_paper_and_both_finance_forms(world):
    reservation = world.reservation(world.finance)
    doc = world.page(world.finance)

    for where in (ROW, CARD):
        (control,) = controls(doc, where)
        assert len(items(control, "issue-paper")) == 1
        finance = items(control, "issue-finance")
        assert [item.get("data-doc") for item in finance] == ["travel", "allowance"]
        assert f"/{reservation.id}/finance/travel" in finance[0].get("href")
        assert f"/{reservation.id}/finance/allowance" in finance[1].get("href")
        assert "download" not in finance[0].get("href")


def test_finance_forms_wait_until_the_request_is_sent_and_a_head_no_longer_gets_them(world):
    world.reservation(world.finance, sent=False)
    world.reservation(world.head)

    for user in (world.finance, world.head):
        (control,) = controls(world.page(user), ROW)
        assert len(items(control, "issue-paper")) == 1
        assert items(control, "issue-finance") == []


def test_airport_request_offers_the_paper_and_both_finance_forms_to_finance(world):
    world.reservation(world.finance, request_type="airport")
    doc = world.page(world.finance)

    (control,) = controls(doc, ROW)
    assert len(items(control, "issue-paper")) == 1
    assert [item.get("data-doc") for item in items(control, "issue-finance")] == ["travel", "allowance"]


def test_request_that_is_not_yet_approved_has_no_issue_documents_control(world):
    world.reservation(world.head, status="pending")
    doc = world.page(world.head)

    assert controls(doc, ROW) == []
    assert controls(doc, CARD) == []


def test_approved_request_offers_the_paper_but_not_the_finance_claims_yet(world):
    # ใบเบิกใช้เวลาจริงของทริป จึงยังรอจนเสร็จสิ้น แม้ผู้ดูมีสิทธิ์ออกใบเบิก
    world.reservation(world.finance, status="active")
    doc = world.page(world.finance)

    for where in (ROW, CARD):
        (control,) = controls(doc, where)
        assert len(items(control, "issue-paper")) == 1
        assert items(control, "issue-finance") == []


def test_two_car_request_lists_one_paper_per_car_with_its_assignment_id(world):
    reservation = world.reservation(world.requester, cars=[world.car, world.car2])
    first, second = reservation.assignments
    doc = world.page(world.requester)

    for where in (ROW, CARD):
        (control,) = controls(doc, where)
        papers = items(control, "issue-paper")
        assert [" ".join(p.text_content().split()) for p in papers] == [
            "ใบขอใช้รถ คันที่ 1 (กก 1234)",
            "ใบขอใช้รถ คันที่ 2 (ขข 5678)",
        ]
        assert f"/paper/{first.assignment_id}" in download_action(papers[0])
        assert f"/paper/{second.assignment_id}" in download_action(papers[1])


def test_division_head_who_requested_two_cars_does_not_see_plates_before_the_reveal_date(
    world,
):
    # หัวหน้าฝ่ายเห็นความคืบหน้าของคำขอฝ่ายตัวเองทันที แต่ยังไม่เห็นรถจนถึงวันเปิดเผย
    division = models.Division(name="ฝ่ายบริการ", organization=world.org).save()
    member = models.OrganizationUserRole.objects(
        organization=world.org, user=world.head
    ).first()
    member.division = division
    member.save()
    reservation = world.reservation(
        world.head, status="active", cars=[world.car, world.car2]
    )
    reservation.division = division
    reservation.departure_datetime = datetime.datetime(2031, 1, 10, 8, 30)
    reservation.return_datetime = datetime.datetime(2031, 1, 10, 16, 30)
    reservation.save()
    doc = world.page(world.head)

    for where in (ROW, CARD):
        (control,) = controls(doc, where)
        papers = items(control, "issue-paper")
        assert [" ".join(p.text_content().split()) for p in papers] == [
            "ใบขอใช้รถ คันที่ 1",
            "ใบขอใช้รถ คันที่ 2",
        ]
