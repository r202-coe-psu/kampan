"""รักษาการใน role: อนุมัติได้เหมือนตัวจริง และประวัติ/PDF จำสถานะ ณ ตอนตัดสิน"""

import datetime

import pytest

from kampan import models
from kampan.utils import car_reservation_flow as flow
from tests.test_car_reservation_paper import (  # noqa: F401 (fixtures)
    mock_redis_queue,
    pdf_text,
    type_details,
    world,
)


def membership(world, user):
    return models.OrganizationUserRole.objects(
        organization=world.org, user=user
    ).first()


def set_acting(world, step_key, acting=True):
    member = membership(world, world.holders[step_key])
    member.acting_roles = list(member.roles) if acting else []
    member.save()


def set_all_acting(world):
    for key in world.holders:
        set_acting(world, key)


def detail_html(world, reservation):
    return (
        world.client_for(world.org_admin)
        .get(
            f"/car_reservation/requests/{reservation.id}?organization_id={world.org.id}"
        )
        .get_data(as_text=True)
    )


def test_acting_roles_are_dropped_together_with_the_role(world):
    member = membership(world, world.dispatcher)
    member.roles = ["dispatcher", "staff"]
    member.acting_roles = ["dispatcher"]
    member.save()

    member.roles = ["staff"]
    member.save()

    member.reload()
    assert member.acting_roles == []


def test_acting_holder_approves_and_the_step_and_history_say_so(world):
    set_acting(world, "dispatcher")

    reservation = world.reservation(approved_steps=2)

    reservation.reload()
    assert [a.is_acting for a in reservation.step_approvals] == [False, True]
    assert "(รักษาการแทนผู้จัดรถ)" in detail_html(world, reservation)


def test_a_user_who_does_not_see_the_assignment_still_sees_it_was_acting(world):
    set_acting(world, "dispatcher")
    reservation = world.reservation(approved_steps=2)

    logs = flow.audit_logs_without_assignment(reservation)

    assert [log.is_acting for log in logs if log.step_key == "dispatcher"] == [True]


def test_acting_division_head_is_recorded_on_the_supervisor_step(world):
    set_acting(world, "supervisor")

    reservation = world.reservation(approved_steps=1)

    assert reservation.step_approvals[0].is_acting


def test_acting_head_of_another_division_does_not_count(world):
    """คนเดียวกันเป็นหัวหน้าตัวจริงของฝ่ายนี้ แต่รักษาการอีกฝ่าย"""
    models.OrganizationUserRole(
        organization=world.org,
        user=world.supervisor,
        roles=["head"],
        acting_roles=["head"],
        division=world.other_division,
        added_by=world.org_admin,
        last_modifier=world.org_admin,
    ).save()

    reservation = world.reservation(approved_steps=1)

    assert not reservation.step_approvals[0].is_acting


def test_acting_holder_denying_is_recorded(world):
    set_acting(world, "supervisor")
    reservation = world.reservation(approved_steps=0)

    flow.deny(reservation, world.supervisor, "ไม่ผ่าน")

    assert reservation.step_approvals[0].is_acting
    assert "(รักษาการแทนผู้บังคับบัญชา)" in detail_html(world, reservation)


def test_clearing_acting_later_keeps_the_old_request_as_acting(world):
    set_all_acting(world)
    reservation = world.reservation()
    for key in world.holders:
        set_acting(world, key, acting=False)

    reservation.reload()

    assert all(a.is_acting for a in reservation.step_approvals)
    assert "รักษาการแทนผู้จัดรถ" in detail_html(world, reservation)
    assert "รักษาการแทน" in pdf_text(world.paper(world.org_admin, reservation))


@pytest.mark.parametrize(
    "request_type, scope, count",
    [
        ("domestic", "out_of_province", 4),
        ("airport", None, 2),
        ("welfare", None, 3),
        ("abroad", None, 4),
    ],
)
def test_every_signature_box_on_the_form_says_acting(world, request_type, scope, count):
    set_all_acting(world)
    reservation = world.reservation(request_type, province_scope=scope)

    text = pdf_text(world.paper(world.org_admin, reservation))

    assert text.count("รักษาการแทน") == count


def test_form_without_acting_approvers_is_unchanged(world):
    reservation = world.reservation(province_scope="out_of_province")

    text = pdf_text(world.paper(world.org_admin, reservation))

    assert "รักษาการแทน" not in text
    assert "(นิติธร ผู้อนุมัติ)" not in text


def test_acting_director_name_replaces_the_one_printed_on_the_domestic_form(world):
    set_acting(world, "physical_director")
    reservation = world.reservation(province_scope="out_of_province")

    text = pdf_text(world.paper(world.org_admin, reservation))

    assert "(นิติธร ผู้อนุมัติ)" in text


def _own_request(world, departure_hour):
    """คำขอที่ผู้จัดรถสร้างเอง วันเดียวกับคำขอปกติของ world"""
    return models.CarReservation(
        organization=world.org,
        creator=world.dispatcher,
        requester_unit="หน่วยยานพาหนะ",
        phone="081-234-5678",
        request_type="domestic",
        province_scope="in_province",
        location="หาดใหญ่",
        request_reason="ส่งเอกสาร",
        departure_datetime=datetime.datetime(2026, 12, 3, departure_hour, 0),
        return_datetime=datetime.datetime(2026, 12, 3, departure_hour + 1, 0),
        passenger_number=1,
        details=type_details("domestic"),
    )


def test_urgent_request_by_an_acting_dispatcher_is_recorded(world):
    set_acting(world, "dispatcher")
    urgent = _own_request(world, 10)

    flow.submit_urgent(urgent, world.dispatcher, car=world.car, driver=world.driver)

    assert [a.is_acting for a in urgent.step_approvals] == [True]


def test_inserted_job_by_an_acting_dispatcher_is_recorded(world):
    world.reservation()  # งานหลักของ พขร. ในวันเดียวกัน
    set_acting(world, "dispatcher")
    inserted = _own_request(world, 10)

    flow.submit_insert(inserted, world.dispatcher, world.car, world.driver)

    assert [a.is_acting for a in inserted.step_approvals] == [True]
    assert "(รักษาการแทนผู้จัดรถ)" in detail_html(world, inserted)


def test_every_dispatcher_entry_in_the_history_says_acting(world):
    """ลดจำนวนรถ แก้ OT และรับทราบการยกเลิก ต้องบอกตรงกับรายการอนุมัติ"""
    set_acting(world, "dispatcher")
    reservation = world.reservation(approved_steps=1)
    reservation.details.vehicle_count = 2
    reservation.save()

    flow.approve(
        reservation,
        world.dispatcher,
        car=world.car,
        driver=world.driver,
        reduce_reason="รถไม่พอ",
    )
    flow.set_overtime(
        reservation, world.dispatcher, reservation.assignments[0], True
    )
    flow.cancel(reservation, world.requester, "เลื่อนงาน")
    flow.confirm_cancel(reservation, world.dispatcher)

    logs = [log for log in reservation.audit_logs if log.step_key == "dispatcher"]
    assert {log.action: log.is_acting for log in logs} == {
        "vehicle_count_reduced": True,
        "approved": True,
        "overtime_changed": True,
        "cancel_confirmed": True,
    }


def test_a_long_acting_director_name_keeps_its_closing_bracket(world):
    director = world.holders["physical_director"]
    director.first_name = "ว่าที่ร้อยตรีหญิงพิมพ์ลภัสรดา"
    director.last_name = "วงศ์สุวรรณประเสริฐศักดิ์"
    director.save()
    set_acting(world, "physical_director")
    reservation = world.reservation(province_scope="out_of_province")

    text = pdf_text(world.paper(world.org_admin, reservation))

    assert "...)" in text
