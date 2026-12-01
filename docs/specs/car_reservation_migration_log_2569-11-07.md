# Migration log: ระบบจองรถออนไลน์ (branch `snor-car-booking`)

> เริ่ม 2569-11-07 · เทียบกับ `develop` (`0c04b743`) · อัปเดตทุกครั้งที่ schema หรือ script เปลี่ยน
> spec: `docs/specs/snor_car_booking_2569-11-07_spec.md` · plan: `docs/specs/snor_car_booking_plan_2569-11-07.md`

## 1. สรุป: ต้อง migrate อะไรบ้างเมื่อ deploy จาก `develop` (staging / production)

staging และ production **ไม่เคย deploy POC car form templates และไม่เคยมี `snor_car` / `car_flow`** จึงไม่ต้องรัน script ล้าง POC ทั้งสองตัว งานจริงมีแค่นี้

| # | อะไร | ต้องทำไหม | วิธี |
|---|---|---|---|
| 1 | `Organization.enabled_modules` (field ใหม่) | ไม่ต้อง migrate | ไม่มี field = เปิดทุกโมดูลเหมือนเดิม org ใหม่ที่สร้างหลัง deploy เริ่มที่ปิดทั้งหมด |
| 2 | เปิดโมดูล `car_reservation` ให้ org ที่ใช้ระบบจองรถ | **ต้องทำ** | admin ระบบ: หน้าแก้ org → "ระบบที่เปิดใช้" ติ๊กระบบที่ org ใช้ + "ระบบจองรถออนไลน์" (การบันทึกครั้งแรกจะเปลี่ยนจาก "เปิดทั้งหมด" เป็นรายการที่ติ๊ก) |
| 3 | role ใหม่ 6 ตัวของสายอนุมัติ (`dispatcher`, `vehicle_unit_head`, `strategy_head`, `physical_director`, `vice_president_hatyai`, `president`) + `Organization.enabled_roles` | **ต้องทำ** (ตั้งค่า) | ไม่มี `enabled_roles` = เปิด 8 role เดิม (org เดิมไม่เปลี่ยน) · admin ระบบ: หน้าแก้ org → "Role ที่เปิดใช้" ติ๊ก 6 role ใหม่ให้ org ที่ใช้ระบบจองรถ · admin ของ org: ให้ role กับคนในหน้าจัดการสมาชิก (คนขับรับ role อนุมัติไม่ได้) |
| 4 | ฝ่าย (division) + head ของทุกฝ่ายที่มีผู้ขอ | **ต้องทำ** (ตั้งค่า) | ผู้ขอต้องมีฝ่าย, ฝ่ายต้องมี `head` ไม่งั้นยื่นไม่ได้ |
| 5 | `Car.seat_count` (field ใหม่, ไม่บังคับใน model) | **ควรทำ** | กรอกที่นั่งของรถในหน้า "จัดการรถ" ของระบบจองรถ (ฟอร์มนี้บังคับกรอก) รถ DIIS ไม่ต้อง |
| 6 | `Car.vehicle_type` (field ใหม่) | ควรทำสำหรับรถของระบบจองรถ | กรอกในหน้าจัดการรถ |
| 7 | collection ใหม่ `car_reservations`, `car_holidays` | ไม่ต้อง | สร้างเองตอนใช้งาน |
| 8 | วันหยุด (`car_holidays`) | ควรทำ | กรอกวันหยุดของปี (หน้า settings ยังไม่ทำ) ไม่กรอก = นับแค่เสาร์-อาทิตย์ |
| 9 | email template ของระบบจองรถ (6 ประเภทใหม่) | ไม่บังคับ | ไม่ตั้ง = ใช้ข้อความมาตรฐานของระบบ ตั้งได้ในหน้า email template กลุ่ม "ระบบจองรถ" |
| 10 | `User.picture` เปลี่ยนขนาดเก็บ (512px, thumbnail 128px) | ไม่ต้อง | รูปเดิมยังอ่านได้ รูปใหม่ถูกย่อตอนบันทึก |
| 11 | Index | **ควรทำ** | ดูข้อ 4 |
| 12 | backup ก่อน deploy | **ต้องทำ** | `mongodump --db <db> --collection organizations --collection organization_user_roles --collection cars` (staging ไม่มี NTP นาฬิกาอาจเพี้ยน) |

ไม่มีการเปลี่ยนแปลง schema ของระบบ DIIS (`car_applications`) ที่ต้อง migrate: field ที่ POC เคยเพิ่มถูกเอาออกหมด เหลือแค่ refactor method `get_first_per_car` (ไม่กระทบข้อมูล)

## 2. Script ที่มีใน branch

| script | ใช้เมื่อ | รันที่ไหนแล้ว |
|---|---|---|
| `scripts/migrate_drop_car_form_poc.py [--dry-run]` | DB ที่เคยรันโค้ด POC (`poc-car-application`): ย้ายคำขอจาก template ไป `car_applications_poc_archive`, ลบ field POC, rename `car_form_templates`/`car_form_paper_files` เป็น `*_poc_archive` | local ✅ |
| `scripts/migrate_car_reservation_module.py [--dry-run] [--organization <id>]` | DB ที่เคยรันโค้ดระหว่างทางของ branch นี้: ลบ `organizations.car_flow`, เปลี่ยน module key เก่าเป็น `car_reservation`, rename collection เก่า (`snor_car_requests` → `car_reservations`, `car_flow_positions` → `car_reservation_positions`), เปิด `car_reservation` ให้ org ที่ระบุ | local ✅ |

ทั้งสองตัวรันซ้ำได้และมี test (`tests/test_migrate_drop_car_form_poc.py`, `tests/test_migrate_car_reservation_module.py`)
**staging/production ไม่ต้องรันทั้งสองตัว** (ข้อมูลที่ script จัดการไม่เคยเกิดที่นั่น) รัน `--dry-run` ดูก่อนได้ ควรได้ 0 ทุกบรรทัด

## 3. Log การรันบน DB local (`kampandb` ใน container `mongodb`)

| เวลา (2569-11-07) | ทำอะไร | ผล | backup |
|---|---|---|---|
| 00:59 | `migrate_drop_car_form_poc.py` (dry-run แล้วรันจริง 2 รอบ) | ย้ายคำขอจาก template 9 ใบไป archive, rename template 7 + PDF 10 เป็น archive, รอบสองไม่มีอะไรเปลี่ยน, `CarApplication` โหลดได้ | scratchpad `backup-kampandb-20261107-005934-{car_applications,car_form_templates,car_form_paper_files}.archive` |
| 01:36 | `migrate_snor_car_module.py --snor-organization 6adeb31c…` (ชื่อเดิมของ script) | ลบ `car_flow` 1 org (สํานักงานอธิการบดี เคยบันทึกฟอร์มแก้ org ตอนมี field นี้), เปิดโมดูลชื่อเดิมให้ org นั้น | `backup-kampandb-20261107-013611-organizations.archive` |
| 02:00 | `migrate_car_reservation_module.py --organization 6adeb31c…` | org มี `car_reservation` อยู่แล้ว (บันทึกผ่านฟอร์ม), ไม่มี collection เก่าที่ต้อง rename, รันซ้ำไม่เปลี่ยน | `backup-kampandb-20261107-020056-organizations.archive` |
| หลัง 02:30 | `migrate_car_reservation_module.py` (เวอร์ชันแบบ B) | แปลงตำแหน่งเป็น role 0 รายการ (collection ว่าง), drop `car_reservation_positions`, รันซ้ำไม่เปลี่ยน | ไม่ต้อง (collection ว่าง) |

backup อยู่ที่ `/tmp/claude-1000/-home-saktanuthpeak-kampan/51007970-716f-40b8-839a-b546f6600242/scratchpad/` (ของ session ถ้าจะเก็บให้ย้ายออก)

สถานะ local ล่าสุด: org 3 (สํานักงานอธิการบดี เปิด inventory/procurement/car/car_reservation/motorcycle, อีก 2 org ยังไม่ตั้ง = เปิดทั้งหมด), `car_applications` 1, `cars` 2, `car_reservation_positions` 0, archive ของ POC ยังเก็บไว้ (`*_poc_archive`) ลบได้เมื่อแน่ใจว่าไม่ต้องใช้

## 4. Index ที่ควรสร้าง

```js
db.car_reservations.createIndex({organization: 1, status: 1, current_step: 1})   // inbox
db.car_reservations.createIndex({organization: 1, creator: 1, created_date: -1})  // คำขอของฉัน
db.car_reservations.createIndex({organization: 1, car: 1, departure_datetime: 1}) // รถชนเวลา + สถิติ
db.car_reservations.createIndex({organization: 1, driver: 1, departure_datetime: 1})
db.car_holidays.createIndex({organization: 1, date: 1}, {unique: true})
```

## 5. รายการที่จะเปลี่ยนต่อ (จะอัปเดต log นี้)

- [x] แบบ B: role ใหม่ 6 ตัวแทน `CarReservationPosition`, `Organization.enabled_roles`, script แปลงตำแหน่งเป็น role แล้ว drop collection (local รันแล้ว)
- [x] ฟอร์ม 4 ประเภท: `details` (embedded ต่อประเภท), `pickup_place`, `pickup_time`, `project_file` (GridFS), `extra_travelers` ใน `car_reservations` (ยังไม่มีข้อมูลจริง ไม่ต้อง migrate)
- [ ] รายการงานคนขับ: น้ำมัน (ลิตร), กรณีค่าใช้จ่าย ใน `car_reservations`
- [ ] แบบประเมิน: seed `CarFeedbackTemplate` ของ org ที่ใช้ระบบจองรถ (script)
