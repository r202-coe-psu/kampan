# Spec: แจ้งเตือนอีเมลระบบจองรถ (เติมส่วนที่ขาด)

วันที่: 2569-11-26 · ที่มา: grilling session

## เป้าหมาย

- ผู้อนุมัติได้อีเมล **ทันที** เมื่อคำขอมาถึงขั้นของตน
- ผู้ขอได้อีเมล **ทันที** เมื่อ `status` ของคำขอเปลี่ยน

## สถานะปัจจุบัน (บน `develop`)

ระบบมีอยู่แล้วใน `kampan/utils/car_reservation_email.py` — `notify()` คำนวณผู้รับต่อเหตุการณ์ แล้ว enqueue ลง RQ (`kampan-worker`) ส่งผ่าน `PSUSMTP` พร้อม template ไฟล์ใน `web/templates/email/car_reservation/` และ template ที่ org แก้ได้ (sandbox)

| เหตุการณ์ | จุดเรียก | ผู้รับอีเมลปัจจุบัน |
|---|---|---|
| `submitted` | `requests.create` | หัวหน้าฝ่าย (ขั้น supervisor) |
| `approved` (ผ่านขั้นกลาง) | `requests.approve`, `create_urgent` | ทุกคนที่ถือ role ขั้นถัดไป |
| `active` | `requests.approve` (ขั้นสุดท้าย) | ผู้ขอ + พขร. (+ contact) |
| `denied` | `requests.deny` | ผู้ขอ (+ contact) |
| `cancel_requested` | `requests.cancel` | ผู้จัดรถ |
| `cancelled` | `requests.cancel`, `confirm_cancel` | ผู้ขอ + พขร. (+ contact) |
| `completed` | `tasks.close` | ผู้ขอ (+ contact) |
| `close_disputed` | `requests.close_confirmation` | ผู้จัดรถ |

ยังไม่ merge เข้า `main` — งานนี้ต่อยอดบน `develop`

## ขอบเขต

- แก้เฉพาะระบบใหม่ (`car_reservation`) ไม่แตะระบบเก่า `vehicle_lending/car_permissions`
- ใช้ RQ queue และ template ชุดเดิม
- ไม่มี opt-out รายบุคคล
- ผู้อนุมัติที่ role มีหลายคน: ส่งอีเมลหาทุกคน (คงเดิม)

## การเปลี่ยนแปลง

### R1 — อีเมลผู้ขอส่งเฉพาะตอน `status` เปลี่ยน; ผ่านขั้นกลางแจ้ง in-app

- คงอีเมล `approved` ไว้ให้ผู้อนุมัติขั้นถัดไปเท่านั้น (ไม่เพิ่มอีเมลหาผู้ขอ)
- เพิ่มแจ้งเตือน **in-app** ให้ผู้ขอทุกครั้งที่ผ่านขั้นกลาง
  - หัวข้อ: `คำขอใช้รถผ่านขั้น {step_label ที่เพิ่งอนุมัติ}`
  - ผู้รับ: `creator` (คำขอปกติ) — สำหรับคำขอเร่งด่วน/งานแทรก ข้าม (ดู R2)

### R2 — คำขอที่ผู้จัดรถสร้างแทน: อีเมลฝั่งผู้ขอไปที่ `contact_email` อย่างเดียว

- ใช้กับ `is_urgent=True` และ `is_insert=True`
- ในเหตุการณ์ที่ "ผู้ขอ" เป็นผู้รับ (`active`, `denied`, `cancelled`, `completed`) ตัด `creator` (ผู้จัดรถ) ออกจาก **อีเมล** และส่งหา `contact_email` แทน
- in-app ไม่เปลี่ยน (ผู้จัดรถยังเห็นใน in-app ตามเดิม)
- `contact_email` เป็นช่องบังคับในทุกฟอร์ม (`CommonReservationForm` 5 ประเภท + `InsertJobForm`) จึงมีผู้รับเสมอ

### R3 — งานแทรกส่งอีเมล `active`

- `requests.insert` หลัง `flow.submit_insert` สำเร็จ → `notify(reservation, "active")`
- ผู้รับ: `contact_email` + พขร. (ตาม R2 ไม่รวมผู้จัดรถที่สร้าง)
- ใช้ template `active.html` เดิม

### R4 — ไม่ส่งอีเมลหาผู้กด (actor)

- `notify(reservation, event, actor)` ตัดอีเมลของ actor ออกจากผู้รับอีเมล
- `contact_email` ยังได้ตามปกติ แม้ creator จะเป็น actor (เว้นแต่อีเมลตรงกับ actor)
- in-app own-action (`record_own_action`) คงเดิม

### R5 — ยกเลิกตอน `pending`: ไม่แจ้งผู้อนุมัติ

คงพฤติกรรมเดิม (คำขอหายจาก inbox เอง) — ระบุไว้เพื่อไม่ให้ใครเพิ่มภายหลังโดยไม่ตั้งใจ

### R6 — ผู้ขอแก้ไขคำขอ: แจ้งหัวหน้าฝ่ายทาง in-app

- `requests.edit` หลัง `flow.edit` สำเร็จ → แจ้ง in-app (ไม่ส่งอีเมล) ไปหาผู้มีสิทธิ์ขั้นปัจจุบัน (หัวหน้าฝ่าย)
- หัวข้อ: `คำขอใช้รถที่รออนุมัติถูกแก้ไข`
- เพิ่ม event `edited` ใน `IN_APP_TITLES` (ไม่อยู่ใน `EVENTS` ของอีเมล)

### R7 — ความน่าเชื่อถือ: 1 job ต่อผู้รับ + retry

- `notify()` enqueue **หนึ่ง job ต่อหนึ่งผู้รับ** (args: `request_id, event, recipient, host_url, variables`)
- `send_car_reservation_email` เมื่อ SMTP login/ส่งล้มเหลว ให้ **raise** แทน `return False`
- enqueue ด้วย `retry=Retry(max=3, interval=[60, 300, 900])`
- คำขอที่ถูกลบ (`reservation is None`) ยัง log แล้วจบ ไม่ retry
- การ enqueue ล้มเหลวยังต้องไม่ทำให้ request เป็น 500 (คงพฤติกรรมเดิม)

## ตารางผู้รับอีเมลหลังเปลี่ยน

| เหตุการณ์ | อีเมล | in-app เพิ่ม |
|---|---|---|
| `submitted` | หัวหน้าฝ่าย − actor | — |
| ผ่านขั้นกลาง | role ขั้นถัดไป − actor | ผู้ขอ (R1) |
| `active` | ผู้ขอ/contact (R2) + พขร. − actor | — |
| `active` (งานแทรก) | contact + พขร. (R3) | — |
| `denied` / `cancelled` / `completed` | ผู้ขอ/contact (R2) (+พขร. สำหรับ cancelled) − actor | — |
| `cancel_requested` / `close_disputed` | ผู้จัดรถ − actor | — |
| `edited` | ไม่ส่ง | หัวหน้าฝ่าย (R6) |

## การทดสอบ

TDD (red → green) ด้วย pytest — mock RQ queue และ `PSUSMTP`

1. ผ่านขั้นกลาง: ผู้ขอได้ in-app, ไม่มีอีเมลถึงผู้ขอ
2. คำขอเร่งด่วน `active`/`denied`: อีเมลไป `contact_email` ไม่ไปผู้จัดรถที่สร้าง
3. งานแทรก: enqueue `active` ไป contact + พขร.
4. actor ไม่อยู่ในผู้รับ; contact ที่ต่างอีเมลยังได้
5. ยกเลิกตอน pending: ไม่มีอีเมลถึงผู้อนุมัติ
6. แก้ไขคำขอ: หัวหน้าฝ่ายได้ in-app, ไม่มีอีเมล
7. enqueue 1 job ต่อผู้รับ พร้อม `Retry`; SMTP ล้ม → raise
8. test เดิมของ `car_reservation_email` ต้องผ่านทั้งหมด (ปรับ signature ตาม R7)

Browser check: คลิกจริงบน dev ผ่าน flow ยื่น → อนุมัติขั้นกลาง → อนุมัติครบ, งานแทรก, แก้ไข แล้วตรวจ job ที่ enqueue และ in-app notification

## นอกขอบเขต

- ระบบเก่า `vehicle_lending`
- opt-out / ตั้งค่าผู้รับต่อ role
- template อีเมลใหม่ (ไม่มี event อีเมลใหม่)
