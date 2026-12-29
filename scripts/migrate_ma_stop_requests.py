"""ย้าย MA ที่ค้างเป็น "ขอไม่ต่ออายุ" (รอต่ออายุ + renewal_request=stop) ไปเป็น "ไม่ต่ออายุ" (disactive)

กติกาใหม่: ผู้รับผิดชอบเปลี่ยนเป็นไม่ต่ออายุได้ทันที ไม่ต้องรอเจ้าหน้าที่พัสดุยืนยัน
จึงไม่มีสถานะ "ขอไม่ต่ออายุ" ค้างรออนุมัติอีกต่อไป · รันกับฐานข้อมูลของแต่ละ environment ครั้งเดียว
ใช้ --dry-run เพื่อดูจำนวนก่อน
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from flask import Flask

from kampan import models


def migrate(dry_run: bool = False) -> int:
    pending = models.Procurement.objects(status="renewal-requested", renewal_request="stop")
    count = pending.count()
    print(f"พบ MA ที่ค้างขอไม่ต่ออายุ {count} รายการ")
    if dry_run or not count:
        return count
    pending.update(set__status="disactive", unset__renewal_request=True)
    print(f"ย้ายเป็นไม่ต่ออายุแล้ว {count} รายการ")
    return count


if __name__ == "__main__":
    app = Flask(__name__)
    app.config.from_pyfile(os.path.join(os.path.dirname(__file__), "..", "kampan-development.cfg"))
    models.init_mongoengine(app.config)

    migrate(dry_run="--dry-run" in sys.argv)
