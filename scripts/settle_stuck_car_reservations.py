#!/usr/bin/env python3
"""
ซ่อมคำขอใช้รถที่ค้างเป็น active ทั้งที่ทุกชุด (รถ + พขร.) ปิดงานแล้ว แล้วส่งอีเมล "completed" ที่ตกหล่น

เกิดเมื่อโปรเซสล้มหลังปิดชุดสุดท้ายแต่ก่อนพลิกสถานะคำขอ หน้ารายละเอียดและหน้างานของ พขร. ซ่อมให้เองตอนเปิด
แต่คำขอที่ไม่มีใครเปิดจะค้างต่อไป (ผู้ขอไม่ได้อีเมลขอประเมิน สถิติไม่นับ) สคริปต์นี้กวาดซ้ำได้ทั้งระบบ
เหมาะกับตั้ง cron เป็นระยะ รันซ้ำได้ปลอดภัย (พลิกแบบมีเงื่อนไข status=active ส่งอีเมลเฉพาะตัวที่พลิกได้จริง)

    .venv/bin/python scripts/settle_stuck_car_reservations.py --dry-run
    .venv/bin/python scripts/settle_stuck_car_reservations.py
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from kampan import models, utils
from kampan.utils import email_utils

# active + มีชุดอย่างน้อยหนึ่งชุด + ไม่เหลือชุดที่ยังไม่ปิด
STUCK_QUERY = {
    "status": "active",
    "assignments.0": {"$exists": True},
    "assignments": {"$not": {"$elemMatch": {"completed_at": None}}},
}


def find_stuck():
    """คำขอที่ค้าง (query ระดับ Mongo เป็นแค่ตัวคัด การตัดสินจริงอยู่ที่ all_closed ใน complete_if_all_closed)"""
    ids = [
        row["_id"]
        for row in models.CarReservation._get_collection().find(STUCK_QUERY, {"_id": 1})
    ]
    return [models.CarReservation.objects(id=i).first() for i in ids]


def settle_all(app, dry_run=False, log=print):
    """ซ่อมทุกใบที่ค้าง คืนจำนวนที่ซ่อมได้ (dry-run คืนจำนวนที่จะซ่อม)

    อีเมล/แจ้งเตือนสร้างลิงก์ด้วย url_for จึงต้องมี request context ที่ชี้ไปที่ KAMPAN_HOST_URL ของ environment นี้
    """
    with app.test_request_context("/", base_url=email_utils.get_host_url(app.config)):
        return _settle_all(dry_run, log)


def _settle_all(dry_run, log):
    settled = 0
    for reservation in find_stuck():
        if reservation is None:
            continue
        log(f"{'[dry-run] ' if dry_run else ''}reservation {reservation.id} ({reservation.organization.id})")
        if dry_run:
            settled += 1
        elif utils.car_reservation_email.settle_stuck_completion(reservation):
            settled += 1
    log(f"{'[dry-run] ' if dry_run else ''}{settled} reservation(s) settled")
    return settled


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    from kampan.web import create_app

    settle_all(create_app(), dry_run=args.dry_run)


if __name__ == "__main__":
    main()
