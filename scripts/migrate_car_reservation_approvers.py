#!/usr/bin/env python3
"""
Migration: ใส่ผู้อนุมัติที่ถูกเลือก (assigned_approvers) ให้คำขอใช้รถที่ค้างอยู่กลางเส้นทาง

ตั้งแต่ #108 คำขอขึ้นกล่องรออนุมัติของคนที่ขั้นก่อนหน้าเลือกเท่านั้น คำขอที่เดินผ่านขั้นผู้บังคับบัญชา
ไปแล้วก่อนหน้านั้นยังไม่มีใครถูกเลือก จึงไม่ขึ้นกล่องของใครจนกว่าจะรัน script นี้:

- ตำแหน่งของขั้นที่รออยู่มีคนเดียว: ใส่คนนั้นให้
- มีหลายคน: ไม่เดา พิมพ์ชื่อผู้ที่ต้องกด "เปลี่ยนผู้อนุมัติ" ในหน้าคำขอ (ระบบไม่แจ้งให้เอง ต้องไปบอก)
- ใบเร่งด่วนที่รถชนแล้วถอยมารอผู้จัดรถที่ขั้นแรก: คืนให้ผู้จัดรถที่สร้างใบ (เหมือน submit_urgent)
- ไม่มีใครเลย: พิมพ์ว่าต้องกำหนดตำแหน่งก่อน

รันซ้ำได้ (คำขอที่มีคนแล้วถูกข้าม) และมี --dry-run รัน scripts/backup-mongodb.py ก่อนรันจริง

    .venv/bin/python scripts/migrate_car_reservation_approvers.py --dry-run
    .venv/bin/python scripts/migrate_car_reservation_approvers.py [--organization <org_id>]
"""

import argparse
import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from kampan import models
from kampan.utils import car_reservation_flow as flow


def migrate(organization_id=None, dry_run=False, log=print):
    """คืน (จำนวนที่ใส่ให้, จำนวนที่ต้องให้คนเลือก, จำนวนที่ไม่มีผู้ดำรงตำแหน่ง)"""
    prefix = "[dry-run] " if dry_run else ""
    query = {"status": "pending"}
    if organization_id:
        query["organization"] = organization_id
    assigned = to_choose = vacant = 0
    for reservation in models.CarReservation.objects(**query):
        key = flow.current_step_key(reservation)
        if key in (None, "supervisor") or reservation.assigned_approvers.get(key):
            continue
        name = f"{prefix}{reservation.id} ({reservation.organization.name}) รอ{flow.step_label(key)}"
        candidates = flow.eligible_approvers(reservation.organization, key)
        if reservation.current_step == 0:
            # ขั้นแรกไม่มีขั้นก่อนหน้าเป็นคนเลือก: ผู้จัดรถที่สร้างใบเร่งด่วนคือคนของขั้นนี้อยู่แล้ว
            creator = [c for c in candidates if c.user == reservation.creator]
            candidates = creator or candidates
        if len(candidates) == 1:
            log(f"{name}: ใส่ {candidates[0].label}")
            assigned += 1
            if not dry_run:
                # มีเงื่อนไขว่ายังไม่มีคนและยังอยู่ขั้นเดิม: ไม่ทับการกดของผู้ใช้ระหว่างที่ script ทำงาน
                models.CarReservation.objects(
                    __raw__={
                        "_id": reservation.id,
                        "status": "pending",
                        "current_step": reservation.current_step,
                        f"assigned_approvers.{key}": None,
                    }
                ).update_one(
                    __raw__={"$set": {f"assigned_approvers.{key}": candidates[0].user.to_dbref()}}
                )
        elif candidates and reservation.current_step == 0:
            log(f"{name}: ผู้สร้างใบไม่ได้ถือตำแหน่งนี้แล้ว ต้องให้เขายกเลิกแล้วสร้างใบใหม่")
            to_choose += 1
        elif candidates:
            choosers = ", ".join(user.get_name() for user in flow.approver_choosers(reservation))
            log(f"{name}: มี {len(candidates)} คน ต้องให้ {choosers or 'admin ของ org (ยังไม่มี)'} เลือก")
            to_choose += 1
        else:
            log(f"{name}: ไม่มีผู้ดำรงตำแหน่ง ต้องกำหนดตำแหน่งก่อน")
            vacant += 1
    log(f"{prefix}ใส่ให้ {assigned} รายการ ต้องเลือกเอง {to_choose} รายการ ไม่มีผู้ดำรงตำแหน่ง {vacant} รายการ")
    return assigned, to_choose, vacant


def main():
    import mongoengine

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="mongodb://localhost:27017")
    parser.add_argument("--db", default="kampandb")
    parser.add_argument("--organization")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    mongoengine.connect(args.db, host=args.host)
    migrate(organization_id=args.organization, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
