#!/usr/bin/env python3
"""
สร้างคำขอใช้รถ mock จำนวนมาก ให้แดชบอร์ด พขร. (/car_reservation/stats/drivers) และรายการคำขอมีข้อมูลดู

Usage:
    python scripts/seed_mock_car_reservations.py --org ORG_ID [--count 120] [--db kampandb]
    python scripts/seed_mock_car_reservations.py --clear [--db kampandb]

คำขอที่สร้างมี contact_email = MOCK_EMAIL เป็นเครื่องหมาย (ไม่โชว์ในรายการ) ส่วน --clear ลบเฉพาะคำขอเหล่านั้น
ใช้รถ / พขร. / สมาชิกที่มีอยู่แล้วใน org ไม่ส่งอีเมลหรือแจ้งเตือน
"""

import argparse
import datetime
import decimal
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from kampan import models  # noqa: E402
from kampan.models import car_reservations as cr  # noqa: E402
from kampan.utils import car_reservation_flow as flow  # noqa: E402

from seed_mock_notifications import make_app  # noqa: E402

MOCK_EMAIL = "seed@mock.kampan.local"

PLACES = [
    ("ศาลากลางจังหวัดสงขลา", "เมืองสงขลา", "สงขลา", "in_province"),
    ("โรงพยาบาลสงขลานครินทร์", "หาดใหญ่", "สงขลา", "in_province"),
    ("มหาวิทยาลัยทักษิณ", "เมืองสงขลา", "สงขลา", "in_province"),
    ("ม.อ. วิทยาเขตปัตตานี", "เมืองปัตตานี", "ปัตตานี", "out_of_province"),
    ("ม.อ. วิทยาเขตภูเก็ต", "กะทู้", "ภูเก็ต", "out_of_province"),
    ("ม.อ. วิทยาเขตสุราษฎร์ธานี", "เมืองสุราษฎร์ธานี", "สุราษฎร์ธานี", "out_of_province"),
    ("ม.อ. วิทยาเขตตรัง", "เมืองตรัง", "ตรัง", "out_of_province"),
    ("กระทรวง อว.", "ราชเทวี", "กรุงเทพมหานคร", "out_of_province"),
    ("อุทยานแห่งชาติเขาน้ำค้าง", "นาทวี", "สงขลา", "in_province"),
    ("สำนักงานเขตพื้นที่การศึกษา", "เมืองนครศรีธรรมราช", "นครศรีธรรมราช", "out_of_province"),
]
REASONS = ["ประชุมวิชาการ", "ตรวจเยี่ยมหน่วยงาน", "อบรมบุคลากร", "รับ-ส่งวิทยากร", "ประสานงานโครงการ", "ศึกษาดูงาน"]
PHONES = ["0812345678", "0898765432", "074282000", "0861112233"]


def build(org, creator, division, cars, drivers, departure, status, rng):
    place, district, province, scope = rng.choice(PLACES)
    request_type = rng.choices(["domestic", "airport", "welfare"], [7, 2, 1])[0]
    hours = rng.choice([3, 4, 6, 8, 9]) if scope == "in_province" else rng.choice([10, 12, 24, 34, 48])
    if request_type == "airport":
        place, district, province, scope, hours = "สนามบินหาดใหญ่", "หาดใหญ่", "สงขลา", "in_province", rng.choice([2, 3])
        details = cr.AirportDetails(
            transfer=rng.choice(["pickup", "dropoff"]),
            flight_number=f"FD{rng.randint(3000, 3299)}",
            flight_date=departure.date(),
            departure_time=departure.strftime("%H:%M"),
            passengers=[cr.AirportPassenger(name="ผู้โดยสารทดสอบ", phone=rng.choice(PHONES))],
            requester_position="นักวิชาการ",
        )
    elif request_type == "welfare":
        details = cr.WelfareDetails(
            employee_type=rng.choice(cr.WELFARE_EMPLOYEE_TYPES),
            affiliation="สำนักงานอธิการบดี",
            vehicle_kind=rng.choice(cr.WELFARE_VEHICLE_KINDS),
            event_type=rng.choice(cr.WELFARE_EVENT_TYPES),
            host_name="คุณสมชาย ใจดี",
            house="บ้านเลขที่ 12",
            subdistrict="คอหงส์",
            district=district,
            province=province,
        )
    else:
        details = cr.DomesticDetails(
            vehicle_kind=rng.choice(cr.VEHICLE_KINDS), vehicle_count=1, district=district, province=province
        )
    res = models.CarReservation(
        organization=org,
        division=division,
        creator=creator,
        created_date=departure - datetime.timedelta(days=rng.randint(3, 14)),
        requester_unit="สำนักงานอธิการบดี",
        phone=rng.choice(PHONES),
        location=place,
        request_reason=f"{rng.choice(REASONS)}ที่{place}",
        contact_email=MOCK_EMAIL,
        departure_datetime=departure,
        return_datetime=departure + datetime.timedelta(hours=hours),
        passenger_number=rng.randint(1, 10),
        pickup_place="หน้าอาคารสำนักงานอธิการบดี",
        pickup_time=departure.strftime("%H:%M"),
        request_type=request_type,
        province_scope=scope,
        details=details,
    )
    flow.submit(res, creator)
    if status == "pending":
        res.current_step = rng.randrange(len(res.route_snapshot) or 1)
    else:
        res.current_step = len(res.route_snapshot)
    res.status = status
    key = flow.current_step_key(res)
    if key not in (None, "supervisor"):
        # คำขอขึ้นกล่องรออนุมัติของคนที่ถูกเลือกเท่านั้น: ใส่ผู้ดำรงตำแหน่งคนแรกให้
        for candidate in flow.eligible_approvers(org, key)[:1]:
            res.assigned_approvers[key] = candidate.user
    if status in ("active", "completed", "cancel_requested"):
        car, driver = rng.choice(cars), rng.choice(drivers)
        a = cr.CarAssignment(car=car, driver=driver, is_overtime=rng.random() < 0.25)
        if status == "completed":
            start_km = rng.randint(20000, 150000)
            a.last_mileage_before = start_km
            a.last_mileage = start_km + (rng.randint(20, 120) if scope == "in_province" else rng.randint(200, 1500))
            a.started_at = departure + datetime.timedelta(minutes=rng.randint(-10, 20))
            a.completed_at = res.return_datetime + datetime.timedelta(minutes=rng.randint(-30, 90))
            a.fuel_liters = decimal.Decimal(rng.randint(10, 80))
        res.assignments = [a]
    res.save()
    return res


def seed(org_id, count, seed_value):
    rng = random.Random(seed_value)
    org = models.Organization.objects(id=org_id).first()
    if org is None:
        sys.exit(f"ไม่พบ organization {org_id}")
    cars = list(flow.assignable_cars(org))
    drivers = flow.assignable_drivers(org)
    driver_ids = {d.id for d in drivers}
    members = [
        r for r in models.OrganizationUserRole.objects(organization=org, status="active")
        if r.user is not None and r.user.id not in driver_ids
    ] or list(models.OrganizationUserRole.objects(organization=org, status="active"))
    if not cars or not drivers or not members:
        sys.exit("org นี้ยังไม่มีรถ / พขร. / สมาชิก")
    # พขร. บางคนงานเยอะ บางคนน้อย ให้แดชบอร์ดมีความต่าง
    weights = [rng.uniform(0.3, 3) for _ in drivers]
    now = datetime.datetime.now().replace(second=0, microsecond=0)
    made = {}
    for _ in range(count):
        offset = rng.randint(-60, 30)
        departure = (now + datetime.timedelta(days=offset)).replace(hour=rng.choice([6, 7, 8, 9, 13]), minute=rng.choice([0, 30]))
        if departure <= now:
            status = rng.choices(["completed", "active", "denied", "cancelled"], [14, 2, 1, 1])[0]
        else:
            status = rng.choices(["active", "pending", "cancel_requested", "denied"], [6, 5, 1, 1])[0]
        member = rng.choice(members)
        driver_pick = rng.choices(drivers, weights)[0]
        build(org, member.user, member.division, cars, [driver_pick], departure, status, rng)
        made[status] = made.get(status, 0) + 1
    print(f"สร้างคำขอ mock {count} รายการใน {org.name}: {made}")


def clear():
    print(f"ลบคำขอ mock {models.CarReservation.objects(contact_email=MOCK_EMAIL).delete()} รายการ")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--org")
    parser.add_argument("--count", type=int, default=120)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--db", default="kampandb")
    parser.add_argument("--clear", action="store_true")
    args = parser.parse_args()
    app = make_app(args.db)
    with app.test_request_context():
        if args.clear:
            clear()
        elif args.org:
            seed(args.org, args.count, args.seed)
        else:
            parser.error("ต้องระบุ --org หรือ --clear")


if __name__ == "__main__":
    main()
