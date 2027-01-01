"""เอกสารเบิกค่าใช้จ่ายของ พขร. (ระบบจองรถ): จำนวนเงินตัวอักษรไทย และ PDF ใบเบิกที่การเงินกรอกเงินแล้วดาวน์โหลด"""

import datetime
import io
import re
import urllib.parse
import zipfile
from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest
from lxml import etree as lxml_etree
from lxml import html as lxml_html
from PyPDF2 import PdfReader

from kampan import models, utils
from kampan.utils import thai_pdf
from kampan.web import redis_rq

thai_baht_text = utils.car_reservation_finance.thai_baht_text
pytestmark = pytest.mark.usefixtures("app")


@pytest.mark.parametrize(
    "amount, expected",
    [
        (830, "แปดร้อยสามสิบบาทถ้วน"),
        (150, "หนึ่งร้อยห้าสิบบาทถ้วน"),
        ("21.50", "ยี่สิบเอ็ดบาทห้าสิบสตางค์"),
        (1000000, "หนึ่งล้านบาทถ้วน"),
        (11, "สิบเอ็ดบาทถ้วน"),
        (21, "ยี่สิบเอ็ดบาทถ้วน"),
        (0, "ศูนย์บาทถ้วน"),
        ("0.25", "ศูนย์บาทยี่สิบห้าสตางค์"),
        (101, "หนึ่งร้อยเอ็ดบาทถ้วน"),
        (1234567, "หนึ่งล้านสองแสนสามหมื่นสี่พันห้าร้อยหกสิบเจ็ดบาทถ้วน"),
    ],
)
def test_thai_baht_text_spells_the_amount_in_thai_words(amount, expected):
    assert thai_baht_text(Decimal(str(amount))) == expected


def test_half_satang_rounds_half_even_like_the_saved_money():
    assert thai_baht_text(Decimal("37.625")) == "สามสิบเจ็ดบาทหกสิบสองสตางค์"
    assert thai_baht_text(Decimal("2.675")) == "สองบาทหกสิบแปดสตางค์"


def test_other_items_are_rounded_once_so_figures_words_and_total_agree():
    from kampan.utils.template_filters import format_amount

    data = utils.car_reservation_finance.FinanceData(
        other_items=(("ก", Decimal("75.25"), Decimal("0.5")), ("ข", Decimal("100.01"), Decimal("0.5")))
    )
    assert data.other_amounts == (Decimal("37.62"), Decimal("50.00"))
    assert data.total == Decimal("87.62")
    assert format_amount(data.total) == "87.62"
    assert thai_baht_text(data.total) == "แปดสิบเจ็ดบาทหกสิบสองสตางค์"


BASE = "/car_reservation/requests"


@pytest.fixture(autouse=True)
def mock_redis_queue():
    """ปิดงานแล้วระบบส่งอีเมลเข้าคิว: กันการต่อ Redis จริง"""
    with patch.object(redis_rq.redis_queue, "queue", MagicMock(), create=True):
        yield


@pytest.fixture
def world(app, create_org, create_user, assign_user_to_org, login_as, create_car):
    org = create_org("Finance Org")
    org.enabled_modules = ["car_reservation"]
    org.save()

    class Setup:
        pass

    s = Setup()
    s.org = org
    s.requester = create_user("Requester", "Finance")
    assign_user_to_org(s.requester, org, roles=["staff"])
    s.driver = create_user("สมชาย", "ใจดี")
    assign_user_to_org(s.driver, org, roles=["driver"])
    s.finance = create_user("Money", "Finance")
    assign_user_to_org(s.finance, org, roles=["finance"])
    s.head = create_user("Head", "Finance")
    assign_user_to_org(s.head, org, roles=["head"])
    s.dispatcher = create_user("Dispatcher", "Finance")
    assign_user_to_org(s.dispatcher, org, roles=["dispatcher"])
    s.org_admin = create_user("Admin", "Finance")
    assign_user_to_org(s.org_admin, org, roles=["admin"])
    s.car = create_car(org, "กก 1234", vehicle_type="เก๋ง")

    def client_for(user):
        return login_as(app.test_client(), user)

    s.client_for = client_for

    def reservation(request_type="domestic", status="completed", sent=True):
        """ใบที่เสร็จสิ้นถูกส่งเบิกแล้ว (เอกสารการเงินเปิดได้หลังส่งเบิกเท่านั้น)"""
        return models.CarReservation(
            organization=org,
            creator=s.requester,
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
            reimbursement_sent_at=datetime.datetime(2026, 11, 21, 9, 0) if sent else None,
            assignments=[
                models.CarAssignment(
                    car=s.car,
                    driver=s.driver,
                    started_at=datetime.datetime(2026, 11, 20, 8, 40),
                    completed_at=datetime.datetime(2026, 11, 20, 16, 10),
                )
            ],
        ).save()

    s.reservation = reservation
    return s


def finance_url(world, reservation, doc=None):
    """หน้าเบิก หรือที่อยู่สำหรับดาวน์โหลดเอกสาร doc"""
    path = f"/{doc}" if doc else ""
    return f"{BASE}/{reservation.id}/finance{path}?organization_id={world.org.id}"


def shown_version(reservation):
    """รุ่นของใบเบิกที่หน้าเบิกแสดงอยู่ตอนนี้ (ส่งกลับมากับฟอร์ม)"""
    finance = utils.car_reservation_finance
    return finance.version_of(finance.saved_claim(reservation))


def complete(reservation, user):
    """user เปิดหน้าเบิกล่าสุดแล้วกดเบิกแล้ว"""
    utils.car_reservation_reimbursement.complete(reservation, user, shown_version(reservation))


MEALS = "เงินช่วยเหลือค่าอาหาร พขร."


def finance_data(**overrides):
    """ค่าที่กรอกในฟอร์ม (None = ไม่ส่งช่องนั้นเลย เช่น ช่องติ๊กที่ไม่ได้ติ๊ก)"""
    data = {
        "memo_number": "ศธ 0521.1/123",
        "memo_date": "2026-11-18",
        "has_other": "y",
        "other_heading": MEALS,
        "other_items-0-name": MEALS,
        "other_items-0-rate": "380",
        "other_items-0-days": "1",
        "other_items-1-name": MEALS,
        "other_items-1-rate": "450",
        "other_items-1-days": "1",
        "evidence_count": "2",
    }
    data.update(overrides)
    return {name: value for name, value in data.items() if value is not None}


def page_text(page):
    """ข้อความของหน้า PDF: แทนตัวอักษรที่เลื่อนตำแหน่งแล้ว (thai_pdf.shape) กลับเป็นอักขระไทยปกติ"""
    text = page.extract_text()
    for table in (
        thai_pdf.LOW,
        thai_pdf.LOW_LEFT,
        thai_pdf.HIGH_LEFT,
        thai_pdf.UPPER_LEFT,
        thai_pdf.LOWERED,
        thai_pdf.WITHOUT_BASE,
    ):
        for char, shifted in table.items():
            text = text.replace(shifted, char)
    return re.sub("ํ([่้๊๋์])า", r"\1ำ", text)


def pdf_text(response):
    reader = PdfReader(io.BytesIO(response.data))
    return "\n".join(page_text(page) for page in reader.pages)


def test_finance_downloads_a_travel_expense_pdf_filled_with_the_trip_and_the_money(world):
    reservation = world.reservation()

    response = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data=finance_data()
    )

    assert response.status_code == 200
    assert response.mimetype == "application/pdf"
    disposition = urllib.parse.unquote(response.headers["Content-Disposition"])
    assert "ใบเบิกค่าเดินทาง_" in disposition
    assert f"_{str(reservation.id)[-6:]}.pdf" in disposition
    text = pdf_text(response)
    for expected in (
        "สมชาย ใจดี",  # พขร.
        "20 พฤศจิกายน 2569",  # วันเดินทาง (พ.ศ.)
        "830",  # รวมเงิน
        "แปดร้อยสามสิบบาทถ้วน",  # ตัวอักษร
    ):
        assert expected in text


def pdf_pages(response):
    return [page_text(page) for page in PdfReader(io.BytesIO(response.data)).pages]


@pytest.mark.parametrize(
    "doc, pages", [("travel", ["ส่วนที่ 1", "-2-"]), ("receipt", ["ใบสำคัญรับเงิน"])]
)
def test_the_claim_and_the_receipt_download_separately(world, doc, pages):
    """ทุกเอกสารพิมพ์ยอดรวมเดียวกัน ซึ่งรวมเบี้ยเลี้ยงด้วย"""
    reservation = world.reservation()
    pdf = pdf_pages(post_finance(world, reservation, doc, "download", **ALL_CLAIM_ITEMS))
    assert len(pdf) == len(pages)
    for text, title in zip(pdf, pages):
        assert title in text and "5,030.50" in text.replace("5,030 50", "5,030.50").replace("5,030\n50", "5,030.50")

    word = text_of(docx_root(post_finance(world, reservation, doc, "download_docx", **ALL_CLAIM_ITEMS).data))
    assert ("ผู้ขอรับเงิน" in word) == (doc != "receipt")
    assert ("อยู่บ้านเลขที่" in word) == (doc != "travel")
    assert "ห้าพันสามสิบบาทห้าสิบสตางค์" in word


ALL_TYPES = ["domestic", "welfare", "abroad", "airport"]


@pytest.mark.parametrize("doc", ["travel", "receipt"])
@pytest.mark.parametrize("request_type", ALL_TYPES)
def test_every_request_type_opens_saves_and_downloads_every_document(world, request_type, doc):
    reservation = world.reservation(request_type)
    client = world.client_for(world.finance)
    url = finance_url(world, reservation, doc)

    assert client.get(finance_url(world, reservation)).status_code == 200
    assert client.post(url, data={**finance_data(), "action": "save"}).status_code == 302
    assert saved_records(world, reservation).count() == 1
    pdf = client.post(url, data={**finance_data(), "action": "download"})
    assert pdf.mimetype == "application/pdf" and "สมชาย ใจดี" in pdf_text(pdf)
    word = client.post(url, data={**finance_data(), "action": "download_docx"})
    assert word.mimetype == DOCX_MIMETYPE and "สมชาย ใจดี" in text_of(docx_root(word.data))


def test_an_unknown_document_is_not_found(world):
    assert world.client_for(world.finance).get(finance_url(world, world.reservation(), "other")).status_code == 404


@pytest.mark.parametrize("who", ["requester", "driver", "head", "dispatcher"])
def test_people_without_a_finance_role_are_refused(world, who):
    reservation = world.reservation()

    for method in ("get", "post"):
        response = getattr(world.client_for(getattr(world, who)), method)(
            finance_url(world, reservation, "travel"), data=finance_data()
        )
        assert response.status_code in (302, 403)
        assert "login" in response.headers.get("Location", "login")
    assert saved_records(world, reservation).count() == 0


@pytest.mark.parametrize("who", ["finance", "org_admin", "system_admin"])
def test_finance_and_admins_may_issue_the_documents(world, create_user, who):
    world.system_admin = create_user("Root", "Finance", roles=["admin"])
    reservation = world.reservation()

    response = world.client_for(getattr(world, who)).post(
        finance_url(world, reservation, "travel"), data=finance_data()
    )

    assert response.status_code == 200


def test_the_documents_open_only_after_the_request_is_sent_and_keep_the_old_numbers(world):
    reservation = world.reservation()
    client = world.client_for(world.finance)
    client.post(finance_url(world, reservation, "travel"), data={**finance_data(), "action": "save"})
    reservation.update(unset__reimbursement_sent_at=1)

    for user in (world.finance, world.org_admin):
        refused = world.client_for(user).get(finance_url(world, reservation))
        assert refused.status_code in (302, 403)
        page = world.client_for(user).get(f"{BASE}/{reservation.id}?organization_id={world.org.id}")
        assert "/finance" not in page.get_data(as_text=True)

    utils.car_reservation_reimbursement.send(reservation.reload(), world.dispatcher)
    page = client.get(finance_url(world, reservation)).get_data(as_text=True)
    assert 'value="ศธ 0521.1/123"' in page
    complete(reservation, world.finance)
    assert client.get(finance_url(world, reservation)).status_code == 200


def test_finance_prints_the_request_paper_only_after_it_is_sent(world):
    sent, unsent = world.reservation(), world.reservation(sent=False)

    def paper(user, reservation):
        return world.client_for(user).get(f"{BASE}/{reservation.id}/paper?organization_id={world.org.id}")

    assert paper(world.finance, sent).mimetype == "application/pdf"
    assert paper(world.finance, unsent).status_code in (302, 403)
    # คนที่พิมพ์ได้อยู่เดิมไม่ขึ้นกับการส่งเบิก
    for user in (world.requester, world.head, world.dispatcher, world.org_admin):
        assert paper(user, unsent).mimetype == "application/pdf"
        assert paper(user, sent).mimetype == "application/pdf"


@pytest.mark.parametrize("status", ["pending", "active", "denied", "cancelled"])
def test_a_trip_that_is_not_completed_has_no_finance_document(world, status):
    reservation = world.reservation(status=status)

    response = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data=finance_data()
    )

    assert response.status_code in (302, 403)
    assert response.mimetype != "application/pdf"


def test_finance_form_asks_for_the_money_before_downloading(world):
    reservation = world.reservation()

    response = world.client_for(world.finance).get(finance_url(world, reservation))

    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert response.mimetype == "text/html"
    for field in ("memo_number", "lodging_amount", "vehicle_cost", "has_other", "other_items-0-rate", "evidence_count"):
        assert f'name="{field}"' in html


def test_detail_page_offers_finance_roles_one_button_to_the_claim_page(world):
    reservation = world.reservation("airport")
    url = f"{BASE}/{reservation.id}?organization_id={world.org.id}"

    page = lxml_html.fromstring(world.client_for(world.finance).get(url).get_data(as_text=True))
    others = [
        world.client_for(user).get(url).get_data(as_text=True)
        for user in (world.requester, world.head, world.dispatcher)
    ]

    (link,) = page.xpath("//a[contains(@href, '/finance')]")
    assert f"/requests/{reservation.id}/finance?" in link.get("href")
    assert link.text_content().strip() == "ไปหน้าเบิก"
    assert by_role(page, "finance-documents") == []
    assert all("/finance" not in html for html in others)


def test_detail_page_hides_the_documents_of_an_unfinished_trip(world):
    pending = world.reservation("domestic", status="pending")

    html = world.client_for(world.finance).get(
        f"{BASE}/{pending.id}?organization_id={world.org.id}"
    ).get_data(as_text=True)

    assert "/finance" not in html


def test_trip_hours_come_from_the_actual_start_and_close_times(world):
    reservation = world.reservation()
    assignment = reservation.assignments[0]
    assignment.started_at = datetime.datetime(2026, 11, 20, 8, 0)
    assignment.completed_at = datetime.datetime(2026, 11, 21, 12, 30)

    assert utils.car_reservation_finance.trip_duration(reservation) == (1, 4)

    assignment.started_at = assignment.completed_at = None
    assert utils.car_reservation_finance.trip_duration(reservation) == (0, 8)


def test_a_request_without_assignments_falls_back_to_the_planned_times_and_no_payee(world):
    reservation = world.reservation()
    reservation.assignments = []

    assert utils.car_reservation_finance.trip_duration(reservation) == (0, 8)
    assert utils.car_reservation_finance.payee_name(reservation) == ""


def test_finance_uses_the_first_assignment_for_the_payee_and_the_trip_times(
    world, create_user, create_car
):
    # ใบเบิกยังเป็นใบเดียวต่อคำขอ: ชื่อผู้เบิกและเวลาทริปมาจากชุดแรก (หลาย พขร. อยู่ใน #80)
    reservation = world.reservation()
    reservation.assignments.append(
        models.CarAssignment(
            car=create_car(world.org, "ขข 9999"),
            driver=create_user("สมหมาย", "ขับเก่ง"),
            started_at=datetime.datetime(2026, 11, 22, 6, 0),
            completed_at=datetime.datetime(2026, 11, 25, 22, 0),
        )
    )
    reservation.save()
    finance = utils.car_reservation_finance

    assert finance.payee_name(reservation) == world.driver.get_name()
    assert finance.trip_period(reservation) == (
        datetime.datetime(2026, 11, 20, 8, 40),
        datetime.datetime(2026, 11, 20, 16, 10),
    )
    assert finance.trip_duration(reservation) == (0, 7)


def test_finance_paper_prints_the_first_assignments_driver_name(world, create_user, create_car):
    reservation = world.reservation()
    reservation.assignments.append(
        models.CarAssignment(
            car=create_car(world.org, "ขข 9999"), driver=create_user("สมหมาย", "ขับเก่ง")
        )
    )
    reservation.save()

    response = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data=finance_data()
    )

    text = pdf_text(response)
    assert response.mimetype == "application/pdf"
    assert world.driver.get_name() in text
    assert "สมหมาย" not in text


def test_travel_times_printed_are_the_actual_start_and_end_the_duration_is_counted_from(
    world,
):
    reservation = world.reservation()

    response = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data=finance_data()
    )

    text = pdf_text(response)
    assert "08.40" in text  # started_at, not the planned 08.30
    assert "16.10" in text  # completed_at, not the planned 16.30
    assert "08.30" not in text


def printed(reservation):
    """ตัวเลขที่ทุกเอกสารจะพิมพ์จากใบเบิกที่บันทึกไว้"""
    finance = utils.car_reservation_finance
    return finance.FinanceData.from_record(finance.saved_claim(reservation))


def saved_records(world, reservation):
    return models.CarReservationFinanceDocument.objects(reservation=reservation)


def test_saving_keeps_the_numbers_in_their_own_collection_and_reopens_the_form_with_them(world):
    reservation = world.reservation()
    client = world.client_for(world.finance)

    response = client.post(
        finance_url(world, reservation, "travel"), data={**finance_data(), "action": "save"}
    )

    assert response.status_code == 302
    (record,) = saved_records(world, reservation)
    assert (record.organization, record.created_by) == (world.org, world.finance)
    assert record.memo_number == "ศธ 0521.1/123"
    assert record.memo_date == datetime.date(2026, 11, 18)
    assert record.other_expenses.heading == MEALS and record.evidence_count == 2
    assert [(i.name, i.rate, i.days) for i in record.other_expenses.items] == [(MEALS, 380, 1), (MEALS, 450, 1)]
    page = client.get(response.headers["Location"]).get_data(as_text=True)
    assert 'value="ศธ 0521.1/123"' in page
    assert 'value="380.00"' in page
    assert 'data-role="finance-saved-at"' in page


def other_officer_writes_first(world, monkeypatch, reservation, **values):
    """อีกคนบันทึกหลังจากการบันทึกนี้ตรวจรุ่นไปแล้ว แต่ก่อนที่ค่าจะลงฐานข้อมูล"""
    finance = utils.car_reservation_finance
    write = finance.save_document

    def written_first(*args):
        monkeypatch.setattr(finance, "save_document", write)
        save(world, reservation, **values)
        return write(*args)

    monkeypatch.setattr(finance, "save_document", written_first)


@pytest.mark.parametrize("already_saved", [False, True])
def test_two_saves_racing_keep_the_first_and_refuse_the_other(world, monkeypatch, already_saved):
    models.CarReservationFinanceDocument.ensure_indexes()
    reservation = world.reservation()
    if already_saved:
        save(world, reservation)
    other_officer_writes_first(world, monkeypatch, reservation, memo_number="ศธ 1")

    response = post_finance(world, reservation, "travel", "save", memo_number="ศธ 2")

    assert response.status_code == 302
    (record,) = saved_records(world, reservation)
    assert record.memo_number == "ศธ 1"
    assert refusal(world, reservation, memo_number="ศธ 3", version="") == reimbursement.STALE


def test_pressing_save_twice_is_not_reported_as_a_conflict(world, monkeypatch):
    models.CarReservationFinanceDocument.ensure_indexes()
    reservation = world.reservation()
    other_officer_writes_first(world, monkeypatch, reservation)
    post_finance(world, reservation, "travel", "save")
    page = claim_page(world, reservation)
    assert reimbursement.STALE not in page.text_content()
    assert refusal(world, reservation, version="") is None
    assert len(saved_records(world, reservation)) == 1


def refusal(world, reservation, action="save", **values):
    """ข้อความ STALE ถ้าการส่งฟอร์มถูกปฏิเสธ ไม่ถูกปฏิเสธคืน None"""
    response = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"),
        data={"version": shown_version(reservation), **finance_data(**values), "action": action},
        follow_redirects=True,
    )
    return reimbursement.STALE if reimbursement.STALE in response.get_data(as_text=True) else None


@pytest.mark.parametrize("action", ["save", "download", "download_docx"])
def test_a_form_opened_before_someone_else_saved_does_not_overwrite_them(world, action):
    reservation = world.reservation()
    save(world, reservation, vehicle_cost="100")
    opened = shown_version(reservation)
    save(world, reservation, vehicle_cost="500")
    before, history = stored(world, reservation), claim_history(reservation)

    assert refusal(world, reservation, action, vehicle_cost="100", version=opened) == reimbursement.STALE

    assert stored(world, reservation) == before
    assert claim_history(reservation) == history


def test_completing_needs_the_total_shown_in_the_modal_to_be_the_saved_one(world):
    reservation = world.reservation()
    save(world, reservation, vehicle_cost="100")
    page = claim_page(world, reservation)
    (version,) = page.xpath("//dialog[@id='complete-claim']//input[@name='version']/@value")
    assert page.xpath("//form[@data-role='finance-form']//input[@name='version']/@value") == [version]
    save(world, reservation, vehicle_cost="900")
    url = f"{BASE}/{reservation.id}/reimbursement/complete?organization_id={world.org.id}"
    client = world.client_for(world.finance)

    response = client.post(url, data={"version": version}, follow_redirects=True)
    assert reimbursement.STALE in response.get_data(as_text=True)
    assert reservation.reload().reimbursed_at is None

    client.post(url, data={"version": shown_version(reservation)})
    assert reservation.reload().reimbursed_at is not None


def test_a_rejected_form_keeps_the_version_it_was_opened_with(world):
    reservation = world.reservation()
    save(world, reservation)
    response = world.client_for(world.finance).post(
        finance_url(world, reservation),
        data={**finance_data(vehicle_cost="-1"), "version": "opened-earlier", "action": "save"},
    )
    page = lxml_html.fromstring(response.get_data(as_text=True))
    assert page.xpath("//form[@data-role='finance-form']//input[@name='version']/@value") == ["opened-earlier"]


def test_one_claim_is_updated_in_place_and_holds_every_amount(world):
    reservation = world.reservation()
    save(world, reservation, **ALL_CLAIM_ITEMS)
    save(world, reservation, memo_number="ศธ 999", **ALL_CLAIM_ITEMS)

    (record,) = saved_records(world, reservation)
    assert record.memo_number == "ศธ 999"
    data = printed(reservation)
    assert data.total == Decimal("5030.50") and data.allowance_type == "ประเภท ก"


def test_downloading_also_saves_the_numbers(world):
    reservation = world.reservation()

    response = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data={**finance_data(), "action": "download"}
    )

    assert response.mimetype == "application/pdf"
    assert saved_records(world, reservation).count() == 1


# ---------------------------------------------------------------------------
# ไฟล์ Word (.docx): แบบฟอร์มเดียวกับ PDF เติมค่าลงช่องของตารางในไฟล์ต้นฉบับ
# ---------------------------------------------------------------------------

DOCX_MIMETYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CHECKED_BOX = "F052"


def docx_root(data):

    from lxml import etree

    return etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml"))


def text_of(element):
    return "".join(t.text or "" for t in element.iter(W + "t")).strip()


def docx_rows(root):
    """ทุกแถวของทุกตาราง: [[ข้อความของแต่ละช่อง]]"""
    return [[text_of(tc) for tc in tr.findall(W + "tc")] for tr in root.iter(W + "tr")]


def row_with(rows, label, nth=0):
    return [row for row in rows if label in row][nth]


def cell_after(rows, row_label, cell_label, offset=1):
    row = row_with(rows, row_label)
    return row[row.index(cell_label) + offset]


def checked(root, row_label, cell_label):
    """ช่องสี่เหลี่ยมหน้าข้อความ cell_label ในแถวที่มี row_label ถูกติ๊กไหม"""
    for tr in root.iter(W + "tr"):
        cells = tr.findall(W + "tc")
        texts = [text_of(tc) for tc in cells]
        if row_label in texts:
            box = cells[texts.index(cell_label) - 1]
            return [sym.get(W + "char") for sym in box.iter(W + "sym")] == [CHECKED_BOX]
    raise AssertionError(row_label)


def download_docx(world, reservation, doc, **overrides):
    response = world.client_for(world.finance).post(
        finance_url(world, reservation, doc),
        data={**finance_data(**overrides), "action": "download_docx"},
    )
    assert response.status_code == 200
    return response


def test_finance_downloads_the_document_as_word_too(world):
    reservation = world.reservation()

    response = download_docx(world, reservation, "travel")

    assert response.mimetype == DOCX_MIMETYPE
    disposition = urllib.parse.unquote(response.headers["Content-Disposition"])
    assert "ใบเบิกค่าเดินทาง_" in disposition
    assert f"_{str(reservation.id)[-6:]}.docx" in disposition
    assert saved_records(world, reservation).count() == 1


def test_word_travel_document_fills_the_first_page_cells(world):
    reservation = world.reservation()
    rows = docx_rows(docx_root(download_docx(world, reservation, "travel").data))
    money = utils.car_reservation_finance.money

    assert cell_after(rows, "ตามบันทึก", "ตามบันทึก") == "ศธ 0521.1/123"
    assert cell_after(rows, "ตามบันทึก", "ลงวันที่") == "18 พฤศจิกายน 2569"
    assert cell_after(rows, "ได้อนุมัติให้ข้าพเจ้า", "ได้อนุมัติให้ข้าพเจ้า") == "สมชาย ใจดี"
    assert cell_after(rows, "เดินทางไปปฏิบัติราชการ", "เดินทางไปปฏิบัติราชการ") == "ประชุม ณ กรุงเทพฯ"
    assert cell_after(rows, "โดยออกเดินทางจาก", "ตั้งแต่วันที่") == "20 พฤศจิกายน 2569"
    assert cell_after(rows, "และกลับถึง", "เวลา") == "08.40"
    assert cell_after(rows, "และกลับถึง", "ตั้งแต่วันที่") == "20 พฤศจิกายน 2569"
    assert cell_after(rows, "รวมเวลาไปราชการครั้งนี้", "เวลา") == "16.10"
    assert cell_after(rows, "รวมเวลาไปราชการครั้งนี้", "รวมเวลาไปราชการครั้งนี้") == "0"
    assert cell_after(rows, "รวมเวลาไปราชการครั้งนี้", "วัน") == "7"
    assert cell_after(rows, "ค่าใช้จ่ายอื่น", "รวม") == money(830)
    assert cell_after(rows, "จำนวนเงิน (ตัวอักษร)", "จำนวนเงิน (ตัวอักษร)") == "แปดร้อยสามสิบบาทถ้วน"
    assert cell_after(rows, "จำนวนเงิน (ตัวอักษร)", "รวมเงินทั้งสิ้น") == money(830)
    assert cell_after(rows, "ฉบับ", "จำนวน") == "2"
    signer = rows[rows.index(row_with(rows, "ผู้ขอรับเงิน")) + 1]
    assert signer == ["(", "สมชาย ใจดี", ")"]


def test_word_travel_document_ticks_office_and_self(world):
    root = docx_root(download_docx(world, world.reservation(), "travel").data)

    assert checked(root, "โดยออกเดินทางจาก", "สำนักงาน")
    assert not checked(root, "โดยออกเดินทางจาก", "บ้านพัก")
    assert checked(root, "และกลับถึง", "สำนักงาน")
    assert checked(root, "ดังนี้", "ข้าพเจ้า")
    assert not checked(root, "ดังนี้", "คณะเดินทาง")


def test_word_travel_document_fills_the_receipt_parts(world):
    rows = docx_rows(docx_root(download_docx(world, world.reservation(), "travel").data))
    money = utils.car_reservation_finance.money

    # หน้า 2 ส่วนรับเงิน
    assert cell_after(rows, "ได้รับเงินค่าใช้จ่ายในการเดินทางไปปฏิบัติงาน", "จำนวน") == money(830)
    assert cell_after(rows, "ไว้เป็นการถูกต้องแล้ว", "ไว้เป็นการถูกต้องแล้ว", -1) == "(แปดร้อยสามสิบบาทถ้วน)"
    payee = rows[rows.index(row_with(rows, "ผู้รับเงิน")) + 1]
    assert payee[:3] == ["(", "สมชาย ใจดี", ")"]
    # ใบสำคัญรับเงิน
    root = docx_root(download_docx(world, world.reservation(), "receipt").data)
    rows = docx_rows(root)
    items = [row for row in rows if row and row[0].startswith("เงินช่วยเหลือ")][0]
    assert items[0] == "เงินช่วยเหลือค่าอาหาร พขร. (380 บาท x 1 วัน)เงินช่วยเหลือค่าอาหาร พขร. (450 บาท x 1 วัน)"
    assert items[1] == "380450" and items[2] == "--"
    total = rows[rows.index(items) + 1]
    assert total[1:] == ["830", "-"]
    paragraphs = [text_of(p) for p in root.iter(W + "p")]
    assert any("ข้าพเจ้า" in p and "สมชาย ใจดี" in p and "อยู่บ้านเลขที่" in p for p in paragraphs)
    assert any(p.startswith("จำนวนเงิน") and "แปดร้อยสามสิบบาทถ้วน" in p for p in paragraphs)


ALL_CLAIM_ITEMS = dict(
    allowance_type="ประเภท ก",
    allowance_days="2",
    allowance_amount="2000",
    lodging_days="1.5",
    lodging_amount="1500.50",
    vehicle_cost="700",
)


def test_the_receipt_lists_every_claimed_item_so_its_rows_add_up_to_its_total(world):
    """ยอดรวมในใบสำคัญรับเงินต้องเท่าผลรวมของรายการที่แสดง ไม่ใช่รวมรายการที่ไม่ได้พิมพ์"""
    root = docx_root(download_docx(world, world.reservation(), "receipt", **ALL_CLAIM_ITEMS).data)
    (header,) = [row for row in root.iter(W + "tr") if text_of(row).startswith("รายการ")]
    items = header.getnext()
    lines = [[text_of(p) for p in cell.findall(W + "p") if text_of(p).strip()] for cell in items.findall(W + "tc")]

    assert lines == [
        [
            "ค่าเบี้ยเลี้ยงเดินทาง ประเภท ก (2 วัน)",
            "ค่าเช่าที่พัก (1.5 วัน)",
            "ค่าพาหนะ",
            "เงินช่วยเหลือค่าอาหาร พขร. (380 บาท x 1 วัน)",
            "เงินช่วยเหลือค่าอาหาร พขร. (450 บาท x 1 วัน)",
        ],
        ["2,000", "1,500", "700", "380", "450"],
        ["-", "50", "-", "-", "-"],
    ]
    assert [text_of(cell).strip() for cell in items.getnext().findall(W + "tc")][1:] == ["5,030", "50"]


def test_the_receipt_page_of_the_pdf_lists_the_same_items_as_the_word_file(world):
    response = world.client_for(world.finance).post(
        finance_url(world, world.reservation(), "receipt"), data=finance_data(**ALL_CLAIM_ITEMS)
    )
    receipt = page_text(PdfReader(io.BytesIO(response.data)).pages[0])

    for expected in ("1,500", "700", "380", "450", "5,030"):
        assert expected in receipt


def test_receipt_items_add_up_to_the_total_and_skip_blank_amounts():
    FinanceData = utils.car_reservation_finance.FinanceData
    data = FinanceData(allowance_type="ประเภท ก", allowance_amount=Decimal("150"), lodging_days=Decimal(2))

    # ไม่กรอกจำนวนวัน: ไม่พิมพ์ "(0 วัน)" และรายการที่ไม่มียอดไม่ขึ้นบรรทัด
    assert data.receipt_items == (("ค่าเบี้ยเลี้ยงเดินทาง ประเภท ก", Decimal("150")),)
    assert sum(amount for _, amount in data.receipt_items) == data.total
    assert FinanceData().receipt_items == ()


def test_the_receipt_page_is_centred_on_the_paper(world):
    """ต้นฉบับเยื้องขวา: ชื่อเอกสาร ย่อหน้า และตารางต้องมีระยะห่างขอบกระดาษซ้าย-ขวาเท่ากัน"""
    root = docx_root(download_docx(world, world.reservation(), "receipt").data)
    paper = int(next(root.iter(W + "pgSz")).get(W + "w"))
    margin = next(root.iter(W + "pgMar"))
    left, right = int(margin.get(W + "left")), int(margin.get(W + "right"))

    (table,) = [t for t in root.iter(W + "tbl") if text_of(t).startswith("รายการ")]
    table_left = left + int(table.find(f"{W}tblPr/{W}tblInd").get(W + "w"))
    table_width = sum(int(col.get(W + "w")) for col in table.iter(W + "gridCol"))
    assert abs(table_left - (paper - table_left - table_width)) <= 2

    title, body = [
        next(p for p in root.iter(W + "p") if text in text_of(p)) for text in ("ใบสำคัญรับเงิน", "อยู่บ้านเลขที่")
    ]
    for paragraph in (title, body):
        indent = paragraph.find(f"{W}pPr/{W}ind")
        assert abs(left + int(indent.get(W + "left")) - right - int(indent.get(W + "right"))) <= 2
    # แท็บนำหน้า "ข้าพเจ้า" กว้างเท่าต้นฉบับ (141) ไม่อย่างนั้นบรรทัดจุดไข่ปลาล้นลงบรรทัดใหม่และดันตารางลง
    assert int(body.find(f"{W}pPr/{W}tabs/{W}tab").get(W + "pos")) - int(indent.get(W + "left")) == 141
    assert title.find(f"{W}pPr/{W}jc").get(W + "val") == "center"
    assert text_of(title) == "ใบสำคัญรับเงิน"


SIX_ITEMS = {
    f"other_items-{n - 1}-{part}": value
    for n in range(1, 7)
    for part, value in (("name", f"รายการ{n}"), ("rate", str(100 * n)), ("days", "1"))
}


def receipt_lines(root):
    """[[บรรทัดในช่องรายการ], [ในช่องบาท], [ในช่องสตางค์]] ของใบสำคัญรับเงิน"""
    (header,) = [row for row in root.iter(W + "tr") if text_of(row).startswith("รายการ")]
    return [[text_of(p) for p in cell.findall(W + "p")] for cell in header.getnext().findall(W + "tc")]


def test_six_named_items_are_saved_shown_again_and_all_printed_under_their_heading(world):
    reservation = world.reservation()
    data = {**ALL_CLAIM_ITEMS, **SIX_ITEMS, "other_heading": "ค่าผ่านทาง"}
    root = docx_root(download_docx(world, reservation, "receipt", **data).data)

    # บรรทัดแรกว่างตามต้นฉบับ หัวข้อไม่มียอดของตัวเอง
    descriptions, baht, satang = receipt_lines(root)
    assert descriptions[1:11] == [
        "ค่าเบี้ยเลี้ยงเดินทาง ประเภท ก (2 วัน)",
        "ค่าเช่าที่พัก (1.5 วัน)",
        "ค่าพาหนะ",
        "ค่าผ่านทาง",
        *(f"- รายการ{n} ({n}00 บาท x 1 วัน)" for n in range(1, 7)),
    ]
    assert baht[1:11] == ["2,000", "1,500", "700", "", "100", "200", "300", "400", "500", "600"]
    assert satang[1:11] == ["-", "50", "-", "", "-", "-", "-", "-", "-", "-"]
    assert not any(descriptions[11:] + baht[11:])
    claim = docx_root(download_docx(world, reservation, "travel", **data).data)
    assert cell_after(docx_rows(claim), "ค่าใช้จ่ายอื่น", "ค่าใช้จ่ายอื่น") == "ค่าผ่านทาง"

    pdf = post_finance(world, reservation, "receipt", "download", **data)
    receipt = page_text(PdfReader(io.BytesIO(pdf.data)).pages[0])
    assert "รายการ6" in receipt and "6,300" in receipt
    page = claim_page(world, reservation)
    assert [f.get("value") for f in page.xpath("//*[@data-role='other-items']//input[contains(@name, '-name')]")] == [
        f"รายการ{n}" for n in range(1, 7)
    ]


def test_a_new_claim_hides_and_disables_the_other_expenses_until_ticked(world):
    """ช่องที่ซ่อนต้อง disabled: ไม่อย่างนั้นเบราว์เซอร์บังคับกรอกช่องที่มองไม่เห็น"""
    page = claim_page(world, world.reservation())
    (others,) = by_role(page, "other-expenses")
    assert others.get("hidden") is not None and others.get("disabled") is not None
    (items,) = by_role(page, "other-items")
    assert len(by_role(items, "other-item")) == 1 and items.get("data-max") == "6"
    assert page.xpath("//template//input/@name") == [f"other_items-__index__-{name}" for name in ("name", "rate", "days")]
    assert page.xpath("//input[@name='has_other'][@checked]") == []
    assert len(page.xpath("//input[@name='other_heading'][@required]")) == 1


@pytest.mark.parametrize(
    "overrides, wrong",
    [
        ({"other_heading": "  "}, ["other_heading"]),
        ({"other_items-1-name": " "}, ["other_items-1-name"]),
        ({"other_items-1-rate": "", "other_items-1-days": "0"}, ["other_items-1-rate", "other_items-1-days"]),
    ],
)
def test_ticked_other_expenses_need_a_heading_and_complete_items(world, overrides, wrong):
    reservation = world.reservation()
    response = world.client_for(world.finance).post(
        finance_url(world, reservation),
        data={"version": shown_version(reservation), **finance_data(**overrides), "action": "save"},
    )
    assert response.status_code == 200
    assert saved_records(world, reservation).count() == 0
    page = lxml_html.fromstring(response.get_data(as_text=True))
    boxes = [box.get("id") for box in page.xpath("//fieldset[starts-with(@id, 'field-')][.//*[contains(@class, 'text-error')][normalize-space() != '*']]")]
    assert boxes == [f"field-{name}" for name in wrong]


def test_items_removed_in_the_middle_leave_gaps_in_the_field_names(world):
    reservation = world.reservation()
    data = {f"other_items-7-{part}": value for part, value in (("name", "ค่าทางด่วน"), ("rate", "60"), ("days", "1"))}
    data.update({f"other_items-0-{part}": None for part in ("name", "rate", "days")})
    save(world, reservation, **data)
    (record,) = saved_records(world, reservation)
    assert [item.name for item in record.other_expenses.items] == [MEALS, "ค่าทางด่วน"]
    assert printed(reservation).total == Decimal("510")


def test_unticking_other_expenses_drops_them_even_when_they_are_still_posted(world):
    reservation = world.reservation()
    save(world, reservation, vehicle_cost="700")
    save(world, reservation, vehicle_cost="700", has_other=None, **{"other_items-0-rate": "ไม่ใช่ตัวเลข"})

    (record,) = saved_records(world, reservation)
    assert record.other_expenses is None
    assert printed(reservation).total == Decimal("700")


def test_word_document_has_none_of_the_sample_values_of_the_original(world):
    for doc in ("travel", "receipt"):
        text = text_of(docx_root(download_docx(world, world.reservation(), doc).data))
        for sample in ("นายจิรชัย", "ชื่อ-สกุล พนักงานขับรถ", "หนึ่งร้อยห้าสิบบาทถ้วน", "(บาทถ้วน)"):
            assert sample not in text, (doc, sample)


def test_word_travel_document_fills_the_allowance_row(world):
    rows = docx_rows(
        docx_root(
            download_docx(
                world,
                world.reservation(),
                "travel",
                allowance_type="ประเภท ก",
                allowance_days="0.5",
                allowance_amount="150",
                has_other=None,
            ).data
        )
    )
    money = utils.car_reservation_finance.money

    assert cell_after(rows, "ค่าเบี้ยเลี้ยงเดินทาง", "ค่าเบี้ยเลี้ยงเดินทาง") == "ประเภท ก"
    assert cell_after(rows, "ค่าเบี้ยเลี้ยงเดินทาง", "จำนวน") == "0.5"
    assert cell_after(rows, "ค่าเบี้ยเลี้ยงเดินทาง", "รวม") == money(150)
    assert cell_after(rows, "จำนวนเงิน (ตัวอักษร)", "จำนวนเงิน (ตัวอักษร)") == "หนึ่งร้อยห้าสิบบาทถ้วน"
    assert cell_after(rows, "ไว้เป็นการถูกต้องแล้ว", "ไว้เป็นการถูกต้องแล้ว", -1) == "(หนึ่งร้อยห้าสิบบาทถ้วน)"


def test_finance_form_offers_pdf_and_word_downloads(world):
    html = (
        world.client_for(world.finance)
        .get(finance_url(world, world.reservation()))
        .get_data(as_text=True)
    )

    assert 'value="download"' in html
    assert 'value="download_docx"' in html


def issued_logs(reservation):
    reservation.reload()
    return [log for log in reservation.audit_logs if log.action == "document_issued"]


def post_finance(world, reservation, doc, action, **overrides):
    return world.client_for(world.finance).post(
        finance_url(world, reservation, doc),
        data={"version": shown_version(reservation), **finance_data(**overrides), "action": action},
    )


def test_downloading_a_finance_pdf_records_who_issued_it_in_the_history(world):
    reservation = world.reservation()

    response = post_finance(world, reservation, "travel", "download")

    assert response.status_code == 200
    (log,) = issued_logs(reservation)
    assert log.actor == world.finance
    assert log.comment == "ใบเบิกค่าใช้จ่ายในการเดินทาง (PDF)"
    assert log.get_action_display() == "ออกเอกสาร"


def test_downloading_a_finance_word_file_records_it_in_the_history(world):
    reservation = world.reservation()

    post_finance(world, reservation, "receipt", "download_docx")

    (log,) = issued_logs(reservation)
    assert log.actor == world.finance
    assert log.comment == "ใบสำคัญรับเงิน (Word)"


def test_downloading_without_an_action_counts_as_a_pdf_download(world):
    reservation = world.reservation()

    world.client_for(world.finance).post(finance_url(world, reservation, "receipt"), data=finance_data())

    (log,) = issued_logs(reservation)
    assert log.comment == "ใบสำคัญรับเงิน (PDF)"


def test_saving_the_numbers_does_not_record_an_issue(world):
    reservation = world.reservation()

    post_finance(world, reservation, "travel", "save")

    assert issued_logs(reservation) == []


def test_a_refused_or_invalid_finance_download_leaves_no_history(world):
    reservation = world.reservation()
    pending = world.reservation(status="active")

    world.client_for(world.requester).post(
        finance_url(world, reservation, "travel"), data={**finance_data(), "action": "download"}
    )
    post_finance(world, pending, "travel", "download")
    world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"),
        data={**finance_data(memo_date="not-a-date"), "action": "download"},
    )

    assert issued_logs(reservation) == []
    assert issued_logs(pending) == []


def test_detail_page_history_shows_the_finance_document_issue_and_who_issued_it(world):
    reservation = world.reservation()
    client = world.client_for(world.finance)
    client.post(
        finance_url(world, reservation, "travel"), data={**finance_data(), "action": "download_docx"}
    )

    html = client.get(
        f"{BASE}/{reservation.id}?organization_id={world.org.id}"
    ).get_data(as_text=True)

    entry = html.split('data-role="audit-log"', 1)[1].split("</ul>", 1)[0]
    assert "ออกเอกสาร" in entry
    assert "Money Finance" in entry
    assert "(Word)" in entry


# ---------------------------------------------------------------------------
# หน้าเบิก: สรุปเที่ยวและฟอร์ม
# ---------------------------------------------------------------------------


def claim_page(world, reservation, user=None):
    response = world.client_for(user or world.finance).get(finance_url(world, reservation))
    assert response.status_code == 200
    return lxml_html.fromstring(response.get_data(as_text=True))


def by_role(node, role):
    return node.xpath(f".//*[@data-role='{role}']")


def text_at(node, role):
    (found,) = by_role(node, role)
    return " ".join(found.text_content().split())


def save(world, reservation, **overrides):
    response = world.client_for(world.finance).post(
        finance_url(world, reservation),
        data={"version": shown_version(reservation), **finance_data(**overrides), "action": "save"},
    )
    assert response.status_code == 302


@pytest.mark.parametrize("days, shown", [("2", "2"), ("0.5", "0.5"), ("10", "10"), ("1.25", "1.25")])
def test_saved_days_are_shown_without_trailing_zeros_but_money_keeps_satang(world, days, shown):
    reservation = world.reservation()
    save(
        world,
        reservation,
        allowance_days=days,
        allowance_amount="200",
        lodging_days=days,
        **{"other_items-0-days": days, "other_items-0-rate": "380"},
    )
    page = claim_page(world, reservation)
    values = {name: page.xpath(f"//input[@name='{name}']/@value") for name in
              ("allowance_days", "lodging_days", "other_items-0-days", "allowance_amount", "other_items-0-rate")}
    assert values == {
        "allowance_days": [shown],
        "lodging_days": [shown],
        "other_items-0-days": [shown],
        "allowance_amount": ["200.00"],
        "other_items-0-rate": ["380.00"],
    }


@pytest.mark.parametrize("request_type", ALL_TYPES)
def test_the_claim_page_summarises_the_trip_above_the_form(world, request_type):
    reservation = world.reservation(request_type)
    page = claim_page(world, reservation)

    summary = text_at(page, "trip-summary")
    for expected in (
        reservation.get_request_type_display(), "ประชุม", "กรุงเทพฯ", "คณะวิศวกรรมศาสตร์",
        world.requester.get_resources_fullname_th(),
        "20/11/2026 08:40", "20/11/2026 16:10", "0 วัน 7 ชั่วโมง", "กก 1234", "สมชาย ใจดี",
    ):
        assert expected in summary
    (link,) = by_role(page, "view-request")
    assert f"{BASE}/{reservation.id}?" in link.get("href")
    (form,) = by_role(page, "finance-form")
    (section,) = by_role(page, "trip-summary")
    nodes = list(page.iter())
    assert nodes.index(section) < nodes.index(form)


def test_the_summary_says_when_the_times_are_only_the_planned_ones(world):
    reservation = world.reservation()
    assert "ตามใบขอ" not in text_at(claim_page(world, reservation), "trip-summary")
    reservation.assignments[0].started_at = None
    reservation.save()
    assert "ตามใบขอ" in text_at(claim_page(world, reservation), "trip-summary")


def test_the_summary_lists_every_car_with_its_distance_and_fuel(world, create_user, create_car):
    reservation = world.reservation()
    first = reservation.assignments[0]
    first.last_mileage_before, first.last_mileage, first.fuel_liters = 1000, 1250, Decimal("30.5")
    reservation.assignments.append(
        models.CarAssignment(car=create_car(world.org, "ขข 9999"), driver=create_user("สมหมาย", "ขับเก่ง"))
    )
    reservation.save()

    cars = [" ".join(c.text_content().split()) for c in by_role(claim_page(world, reservation), "trip-car")]

    assert len(cars) == 2
    assert all(part in cars[0] for part in ("กก 1234", "สมชาย ใจดี", "250 กม.", "30.5"))
    assert all(part in cars[1] for part in ("ขข 9999", "สมหมาย ขับเก่ง", "ไม่ได้บันทึก"))


def test_the_summary_shows_the_flight_and_who_pays_only_when_the_request_says_so(world):
    airport = world.reservation("airport")
    airport.details = models.car_reservations.AirportDetails(
        transfer=models.car_reservations.AIRPORT_TRANSFERS[0][0],
        flight_number="TG 260",
        flight_date=datetime.date(2026, 11, 20),
        arrival_time="09:15",
        requester_position="อาจารย์",
        in_office_of_president=True,
        cost_responsibilities=[models.car_reservations.AIRPORT_COST_RESPONSIBILITIES[0]],
    )
    airport.save()
    summary = text_at(claim_page(world, airport), "trip-summary")
    for expected in (
        "TG 260", "20/11/2026", "09:15", airport.details.get_transfer_display(),
        models.car_reservations.AIRPORT_COST_RESPONSIBILITIES[0],
    ):
        assert expected in summary

    other = text_at(claim_page(world, world.reservation("welfare")), "trip-summary")
    assert "เที่ยวบิน" not in other and "ผู้รับผิดชอบค่าใช้จ่าย" not in other


def test_a_new_claim_form_starts_empty_and_keeps_the_allowance_type_finance_typed(world):
    """ไม่เดาประเภทเบี้ยเลี้ยงให้: เอกสารจะออกไปผิดประเภทถ้าการเงินไม่ได้สังเกต"""
    reservation = world.reservation()
    fields = "//form[@data-role='finance-form']//input[not(@name='csrf_token' or @type='checkbox')]"
    assert [f.get("name") for f in claim_page(world, reservation).xpath(fields) if f.get("value")] == []

    save(world, reservation, allowance_type="ประเภท ข")
    (field,) = claim_page(world, reservation).xpath("//input[@name='allowance_type']")
    assert field.get("value") == "ประเภท ข"


@pytest.mark.parametrize("request_type", ALL_TYPES)
def test_the_claim_page_is_one_form_that_offers_every_document_with_its_saved_total(world, request_type):
    reservation = world.reservation(request_type)
    save(world, reservation, allowance_amount="150")

    page = claim_page(world, reservation)

    assert len(by_role(page, "finance-form")) == 1 and by_role(page, "finance-tabs") == []
    documents = by_role(page, "finance-document")
    assert [document.get("data-doc") for document in documents] == ["travel", "receipt"]
    (hint,) = by_role(page, "download-hint")
    assert "980 บาท" in hint.text_content() and "บันทึกทุกช่อง" in hint.text_content()
    for document in documents:
        targets = document.xpath(".//button[@name='action']/@formaction")
        assert len(targets) == 2
        assert all(f"/{reservation.id}/finance/{document.get('data-doc')}?" in target for target in targets)


def test_the_old_address_of_each_document_leads_to_the_claim_page(world):
    reservation = world.reservation()
    client = world.client_for(world.finance)

    for doc in ("travel", "receipt", "allowance"):
        response = client.get(finance_url(world, reservation, doc))
        assert response.status_code == 302
        assert f"/{reservation.id}/finance?" in response.headers["Location"]
    assert client.post(finance_url(world, reservation, "allowance"), data=finance_data()).status_code == 404
    refused = world.client_for(world.dispatcher).get(finance_url(world, reservation))
    assert refused.headers["Location"].startswith("/login")


def test_the_form_tells_the_page_script_when_it_shows_rejected_values(world):
    """ค่าที่ไม่ผ่านการตรวจยังไม่ถูกบันทึก: หน้าเว็บต้องเตือนก่อนออกแม้ผู้ใช้ไม่ได้พิมพ์เพิ่ม"""
    reservation = world.reservation()
    assert by_role(claim_page(world, reservation), "finance-form")[0].get("data-unsaved") is None

    response = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data={**finance_data(memo_date="x"), "action": "save"}
    )

    page = lxml_html.fromstring(response.get_data(as_text=True))
    assert by_role(page, "finance-form")[0].get("data-unsaved") == "true"


# --- ล็อกหลังเบิกแล้ว -------------------------------------------------------------

reimbursement = utils.car_reservation_reimbursement


def stored(world, reservation):
    """ค่าดิบในฐานข้อมูลของใบเบิกของคำขอ"""
    return list(saved_records(world, reservation).as_pymongo())


@pytest.fixture
def locked(world):
    reservation = world.reservation()
    save(world, reservation)
    complete(reservation, world.finance)
    return reservation


@pytest.mark.parametrize("doc", ["travel", "receipt"])
@pytest.mark.parametrize("action", ["save", "download", "download_docx", None])
def test_a_reimbursed_claim_ignores_every_posted_number(world, locked, action, doc):
    before = stored(world, locked)
    assert len(before) == 1
    data = finance_data(memo_number="ศธ 999", **{"other_items-0-rate": "9999"})

    world.client_for(world.finance).post(
        finance_url(world, locked, doc), data={**data, **({"action": action} if action else {})}
    )

    assert stored(world, locked) == before


def test_saving_a_reimbursed_claim_says_why_it_was_refused(world, locked):
    response = world.client_for(world.finance).post(
        finance_url(world, locked, "travel"), data={**finance_data(), "action": "save"}, follow_redirects=True
    )
    assert reimbursement.LOCKED in response.get_data(as_text=True)


def test_a_reimbursed_claim_downloads_the_saved_values_and_is_recorded(world, locked):
    client, url = world.client_for(world.finance), finance_url(world, locked, "travel")

    pdf = client.post(url, data={"other_items-0-rate": "9999", "other_items-0-days": "1", "action": "download"})
    word = client.post(url, data={"memo_date": "not-a-date", "action": "download_docx"})

    assert "แปดร้อยสามสิบบาทถ้วน" in pdf_text(pdf)
    assert "แปดร้อยสามสิบบาทถ้วน" in text_of(docx_root(word.data))
    assert [log.comment[-6:].strip() for log in issued_logs(locked)] == ["(PDF)", "(Word)"]


def test_a_reimbursed_claim_is_read_only_until_it_is_reopened(world, locked):
    page = claim_page(world, locked)
    assert len(page.xpath("//fieldset[@disabled]//input[@name='memo_number']")) == 1
    assert page.xpath("//button[@value='save']") == []
    assert page.xpath("//button[@name='action']/@value") == ["download_docx", "download"] * 2
    # ปุ่มดาวน์โหลดและ csrf อยู่นอกกล่องที่ปิดไว้
    assert page.xpath("//fieldset[@disabled]//button[@name='action']") == []

    reimbursement.reopen(locked, world.finance)

    page = claim_page(world, locked)
    assert page.xpath("//fieldset[@disabled]//input[@name='memo_number' or @name='other_heading']") == []
    save(world, locked, memo_number="ศธ 999")
    assert stored(world, locked)[0]["memo_number"] == "ศธ 999"


def test_an_old_reimbursed_request_without_documents_is_locked_too(world):
    reservation = world.reservation()
    reservation.update(set__reimbursed_at=datetime.datetime(2026, 12, 1, 9, 0))

    save_attempt = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data={**finance_data(), "action": "save"}
    )

    assert save_attempt.status_code == 302
    assert stored(world, reservation) == []
    page = claim_page(world, reservation)
    assert len(by_role(page, "nothing-saved")) == 1 and len(by_role(page, "reopen")) == 1


def complete_during_save(world, monkeypatch, reservation):
    """อีกคนกดเบิกแล้วหลังจากการบันทึกนี้ตรวจสถานะไปแล้ว แต่ก่อนที่ค่าจะลงฐานข้อมูล"""
    finance = utils.car_reservation_finance
    write = finance.save_document

    def completed_first(*args):
        complete(models.CarReservation.objects.get(id=reservation.id), world.org_admin)
        return write(*args)

    monkeypatch.setattr(finance, "save_document", completed_first)


@pytest.mark.parametrize("doc", ["travel", "receipt"])
@pytest.mark.parametrize("action", ["save", "download"])
def test_a_save_that_loses_the_race_with_complete_leaves_the_claim_as_it_was(
    world, monkeypatch, doc, action
):
    reservation = world.reservation()
    save(world, reservation)
    before = stored(world, reservation)
    assert len(before) == 1
    complete_during_save(world, monkeypatch, reservation)

    response = world.client_for(world.finance).post(
        finance_url(world, reservation, doc),
        data={"version": shown_version(reservation), **finance_data(memo_number="ศธ 999"), "action": action},
        follow_redirects=True,
    )

    assert reservation.reload().reimbursed_at is not None
    assert stored(world, reservation) == before
    assert response.mimetype == "text/html"
    assert reimbursement.LOCKED in response.get_data(as_text=True)


def test_a_first_save_that_complete_already_counted_is_kept(world, monkeypatch):
    """เบิกแล้วสำเร็จเพราะเห็นเอกสารใบนี้ใบเดียว: ลบทิ้งจะเหลือใบที่เบิกแล้วโดยไม่มีเอกสาร"""
    reservation = world.reservation()
    finance = utils.car_reservation_finance
    write = finance.save_document

    def completed_after(*args):
        record = write(*args)
        complete(models.CarReservation.objects.get(id=reservation.id), world.org_admin)
        return record

    monkeypatch.setattr(finance, "save_document", completed_after)
    save(world, reservation)

    assert reservation.reload().reimbursed_at is not None
    assert len(stored(world, reservation)) == 1


def test_a_download_prints_exactly_what_was_saved(world):
    """ดาวน์โหลดก่อนและหลังล็อกต้องได้ยอดเดียวกัน แม้กรอกทศนิยมเกินที่ฐานข้อมูลเก็บ"""
    reservation = world.reservation()
    data = finance_data(**{"other_items-0-rate": "1000"}, **{"other_items-0-days": "0.335"}, **{"other_items-1-name": None}, **{"other_items-1-rate": None}, **{"other_items-1-days": None})
    first = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data={**data, "action": "download"}
    )
    complete(reservation, world.finance)
    again = world.client_for(world.finance).post(
        finance_url(world, reservation, "travel"), data={"action": "download"}
    )
    assert pdf_text(first) == pdf_text(again)


def claim_history(reservation):
    reservation.reload()
    return [(log.action, log.comment) for log in reservation.audit_logs if log.action != "reimbursement_sent"]


def test_every_save_and_download_is_listed_below_the_claim_with_what_changed(world):
    reservation = world.reservation()
    save(world, reservation)
    post_finance(world, reservation, "travel", "download", vehicle_cost="700")
    post_finance(world, reservation, "receipt", "download_docx", vehicle_cost="700")
    save(world, reservation, vehicle_cost="700")

    # ดาวน์โหลดที่ไม่ได้แก้ค่า ลงแค่การออกเอกสาร
    assert claim_history(reservation) == [
        ("reimbursement_saved", ""),
        ("reimbursement_saved", ""),
        ("document_issued", "ใบเบิกค่าใช้จ่ายในการเดินทาง (PDF)"),
        ("document_issued", "ใบสำคัญรับเงิน (Word)"),
        ("reimbursement_saved", "ไม่มีการเปลี่ยนแปลง"),
    ]
    second = [log for log in reservation.audit_logs if log.action == "reimbursement_saved"][1]
    assert second.actor == world.finance
    assert [(c.label, c.old, c.new) for c in second.changes] == [
        ("ค่าพาหนะ (บาท)", "-", "700"),
        ("ยอดรวม (บาท)", "830", "1,530"),
    ]
    page = claim_page(world, reservation)
    assert page.xpath("//*[@data-role='claim-tabs']//button[@aria-selected='true']/@data-claim-tab") == ["claim"]
    (history,) = by_role(page, "audit-log")
    assert history.xpath("ancestor::*[@data-claim-panel='history'][@hidden]")
    text = history.text_content()
    assert text.count("บันทึกใบเบิก") >= 3 and "ใบสำคัญรับเงิน (Word)" in text
    assert world.finance.get_name() in text


def test_a_save_refused_by_the_lock_leaves_no_history(world, locked, monkeypatch):
    before = claim_history(locked)
    post_finance(world, locked, "travel", "save", vehicle_cost="1")
    assert claim_history(locked) == before

    pending = world.reservation()
    save(world, pending)
    complete_during_save(world, monkeypatch, pending)
    post_finance(world, pending, "travel", "save", vehicle_cost="1")
    assert [action for action, _ in claim_history(pending)].count("reimbursement_saved") == 1


@pytest.mark.parametrize("typed, printed", [("โรงแรม", "โรงแรม"), ("", "ค่าที่พัก")])
def test_the_lodging_type_finance_types_is_printed_in_place_of_the_form_wording(world, typed, printed):
    reservation = world.reservation()
    data = {**ALL_CLAIM_ITEMS, "lodging_type": typed}

    rows = docx_rows(docx_root(download_docx(world, reservation, "travel", **data).data))
    assert cell_after(rows, "ค่าเช่าที่พักประเภท", "ค่าเช่าที่พักประเภท").strip() == printed
    pdf = post_finance(world, reservation, "travel", "download", **data)
    claim = page_text(PdfReader(io.BytesIO(pdf.data)).pages[0])
    assert [word for word in ("โรงแรม", "ค่าที่พัก") if word in claim] == [printed]
    receipt = receipt_lines(docx_root(download_docx(world, reservation, "receipt", **data).data))[0]
    assert f"ค่าเช่าที่พัก {typed}".strip() + " (1.5 วัน)" in receipt

    (field,) = claim_page(world, reservation).xpath("//input[@name='lodging_type']")
    assert (field.get("value") or "") == typed
    changed = [c for log in reservation.reload().audit_logs for c in log.changes if c.field == "lodging_type"]
    assert [(c.old, c.new) for c in changed] == ([("-", typed)] if typed else [])


# --- ตัวเลขเกินเพดาน ยอด 0 และหน้าที่หมดอายุ ---------------------------------------------

NO_OTHERS = {
    "has_other": None,
    "other_heading": None,
    **{f"other_items-{n}-{name}": None for n in (0, 1) for name in ("name", "rate", "days")},
}


@pytest.mark.parametrize(
    "overrides",
    [
        {"vehicle_cost": "10000000"},
        {"vehicle_cost": "1e30"},
        {"vehicle_cost": "Infinity"},
        {"vehicle_cost": "NaN"},
        {"allowance_days": "367"},
        {"evidence_count": "9" * 20},
        {"other_items-0-rate": "1e13", "other_items-0-days": "1e14"},
        {"other_items-0-rate": "0"},
    ],
)
def test_numbers_beyond_the_limits_are_rejected_and_nothing_is_saved(world, overrides):
    reservation = world.reservation()
    response = post_finance(world, reservation, "travel", "save", **overrides)
    assert response.status_code == 200
    assert stored(world, reservation) == []


def test_the_largest_allowed_numbers_are_saved_and_printed(world):
    reservation = world.reservation()
    largest = {"vehicle_cost": "9999999.99", "other_items-0-rate": "9999999.99", "other_items-0-days": "366"}
    for doc in ("travel", "receipt"):
        for action in ("download", "download_docx"):
            assert post_finance(world, reservation, doc, action, **largest).status_code == 200
    assert claim_page(world, reservation) is not None


def test_the_smallest_rate_the_field_offers_is_accepted(world):
    reservation = world.reservation()
    save(world, reservation, **{"other_items-0-rate": "0.01"})
    assert len(stored(world, reservation)) == 1


def test_a_claim_of_zero_baht_cannot_be_completed(world):
    reservation = world.reservation()
    save(world, reservation, **NO_OTHERS, allowance_days="2")
    page = claim_page(world, reservation)
    (button,) = by_role(page, "open-complete")
    assert button.get("disabled") is not None and "0 บาท" in text_at(page, "complete-reason")
    assert page.xpath("//dialog[@id='complete-claim']") == []

    with pytest.raises(utils.car_reservation_flow.FlowError, match="0 บาท"):
        complete(reservation, world.finance)
    assert reservation.reload().reimbursed_at is None


def test_an_expired_page_says_that_nothing_was_saved_and_keeps_the_typed_values(world, app, monkeypatch):
    reservation = world.reservation()
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
    page = post_finance(world, reservation, "travel", "save", vehicle_cost="321").get_data(as_text=True)
    assert "ยังไม่ได้บันทึก เพราะเปิดหน้านี้ไว้นานเกินไป" in page
    assert lxml_html.fromstring(page).xpath("//input[@name='vehicle_cost']/@value") == ["321"]
    assert stored(world, reservation) == []


def test_a_save_between_the_check_and_the_lock_undoes_the_completion(world, monkeypatch):
    reservation = world.reservation()
    save(world, reservation, vehicle_cost="100")
    lock = reimbursement._change

    def saved_just_before(*args, **kwargs):
        monkeypatch.setattr(reimbursement, "_change", lock)
        save(world, reservation, vehicle_cost="900")
        return lock(*args, **kwargs)

    monkeypatch.setattr(reimbursement, "_change", saved_just_before)
    with pytest.raises(utils.car_reservation_flow.ConcurrentChangeError):
        complete(models.CarReservation.objects.get(id=reservation.id), world.finance)

    assert reservation.reload().reimbursed_at is None and reservation.reimbursed_by is None
    assert [action for action, _ in claim_history(reservation)] == ["reimbursement_saved"] * 2
    complete(reservation, world.finance)
    assert reservation.reload().reimbursed_at is not None


# --- ข้อความที่พิมพ์ลงเอกสาร ---------------------------------------------------------


@pytest.mark.parametrize("doc", ["travel", "receipt"])
@pytest.mark.parametrize("action", ["download", "download_docx"])
@pytest.mark.parametrize("char", ["\x0b", "\x00", "\n"])
def test_control_characters_in_any_text_do_not_break_the_documents(world, doc, action, char):
    reservation = world.reservation()
    reservation.request_reason = f"ประชุม{char}วิชาการ"
    reservation.extra_travelers = f"สมหญิง{char}ใจดี"
    reservation.save()
    world.driver.first_name = f"สม{char}ชาย"
    world.driver.save()
    texts = {"memo_number": f"ศธ{char}1", "other_heading": f"หัว{char}ข้อ", "other_items-0-name": f"ค่า{char}อาหาร"}
    assert post_finance(world, reservation, doc, action, **texts).status_code == 200


def test_long_names_are_fitted_inside_their_cells(world):
    finance = utils.car_reservation_finance
    finance.register_fonts()

    def width(text, size):
        return finance.pdfmetrics.stringWidth(text, finance.FONT_NAME, size)

    name = "เฉลิมพระเกียรติวรวัฒน์ ศิริวัฒนกุลชัยพัฒนพงศ์ไพศาล"
    text, size = finance.fit(name, 125)
    assert text == name and width(text, size) <= 125
    text, size = finance.fit(name * 5, 125)
    assert text.endswith("...") and width(text, size) <= 125

    reservation = world.reservation()
    people = ", ".join(f"นายสมชาย ใจดี{n}" for n in range(12))
    reservation.extra_travelers = people
    lines = finance.traveler_lines(reservation, [202, 476])
    assert len(lines) == 2 and " ".join(lines).replace(" ", "") == people.replace(" ", "")
    reservation.extra_travelers = ""
    assert finance.traveler_lines(reservation, [202, 476]) == []


def test_receipt_rows_of_the_word_file_have_one_fixed_height(world):
    """ชื่อรายการที่ยาวถูกย่อตัวอักษร จำนวนเงินต้องยังอยู่บรรทัดเดียวกัน"""
    reservation = world.reservation()
    data = post_finance(world, reservation, "receipt", "download_docx", **{"other_items-0-name": "ค่าอาหาร" * 6}).data
    root = lxml_etree.fromstring(zipfile.ZipFile(io.BytesIO(data)).read("word/document.xml"))
    W = utils.car_reservation_finance_docx.W
    row = utils.car_reservation_finance_docx.Form(root).row("รายการ", after=1)
    assert {(s.get(W + "line"), s.get(W + "lineRule")) for s in row.iter(W + "spacing") if s.get(W + "line")} == {("426", "exact")}
