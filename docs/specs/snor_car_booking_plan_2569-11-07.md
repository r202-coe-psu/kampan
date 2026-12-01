# Plan: ย้อน POC car form templates แล้วสร้างระบบจองรถ สนอ.

> วันที่ 2569-11-07 · spec: `docs/specs/snor_car_booking_2569-11-07_spec.md`
> branch เดิม: `poc-car-application` (86 commits จาก `main`, ดู `docs/poc_car_application_changelog_2569-11-04.md`)

## 1. วิธีย้อน

**ไม่ใช้ `git revert` 86 commit** เพราะงาน UI ที่ต้องการเก็บพันอยู่กับโค้ด template ในหลาย commit

1. tag branch เดิมไว้อ้างอิง: `git tag archive/poc-car-form-templates poc-car-application`
2. สร้าง branch ใหม่จาก `main`: `git switch -c snor-car-booking main`
3. cherry-pick เฉพาะ commit ที่ไม่ผูกกับ template (ข้อ 2) ทีละ commit, แก้ conflict ด้วยการตัดส่วนที่อ้าง template ออก
4. คัดลอกโค้ดที่จะเอาไปใช้ต่อจาก tag (ไม่ cherry-pick ทั้ง commit): `StepApproval`, `CarApplicationAuditLog`, stepper/`_components.html`, PDF overlay engine (ข้อ 3)
5. DB local ที่ seed template ไว้: drop `car_form_templates`, `car_form_paper_files` และ `$unset` field POC ใน `car_applications` (staging/production ยังไม่เคย deploy POC จึงไม่มีอะไรต้องย้อน) ทำใน worktree/DB ทดสอบก่อน

ผลคือ DIIS กลับมาใช้ flow ของ `main` ครบ (หน้า header/admin/director, `paper.html`, อีเมลเดิม) ไม่มี flag `CAR_LEGACY_FLOW_ENABLED`

## 2. commit ที่เก็บ / ทิ้ง

### 2.1 cherry-pick (UI และงานทั่วไป)

| commit | เรื่อง | หมายเหตุ |
|---|---|---|
| `28ccbbd4` | `Car.vehicle_type` | ตัดส่วน `car_form_catalog.py` ออก |
| `bef9c573` | ป้ายสถานะสีอ่อน | ตัด `vehicle_type_mismatch_badge.html` |
| `a0bebee7` `00ab8417` `e33e3598` | html-renderer: error, ดอกจัน, select DaisyUI | |
| `053ed2c3` | car_feedback ตาราง DaisyUI | |
| `6359f198` | history_car_lending ตาราง + filter พับได้ | |
| `ab471be7` | car_tasks redesign + ค้นหา | ตัดส่วน template request support |
| `8219d4a9` `23696f27` `2d62cdb9` `01f9cd9e` | car_tasks: พขร. เห็นงานตัวเอง, งานรอคันเดียวกัน | |
| `4098824d` `ee761d36` `91e25b59` `4bb36e1a` `ff0a0b58` `93ebe0a2` `4d6a16b1` | flash เป็น toast | ข้าม `417eac64` `8318f288` (หน้า template) |
| `add92834` | ปฏิทินในการ์ดเดียว + legend | |
| `bdc18403` | stepper tick | |
| `6b5f89f8` + `fbd6fa48` | modal ปฏิทินแสดง stepper | ย้าย `_legacy_step_progress` จาก `car_form_flow.py` ไปไว้ใน `kampan/utils/car_flows/diis.py` |
| `ba7d6fc4` | spec inventory feedback | ไม่เกี่ยวกับรถ |
| `7da68ef9` | ภาพ flow แบบฟอร์มกองกายภาพ | |

**ผลลอง cherry-pick บน `main` (2569-11-07, worktree ชั่วคราว):** ผ่านสะอาด 17 จาก 25
- conflict 8: `28ccbbd4` `bef9c573` (ไฟล์ template ที่ไม่มีบน main → ลบทิ้ง), `00ab8417` `bdc18403` (`setup.css` → เก็บเฉพาะ CSS ของ select/stepper), `e33e3598` (`html-renderer.html`), `add92834` (`calendar.html`, `car_applications.py`), `6b5f89f8` `fbd6fa48` (`test_car_calendar.py`, `car_form_flow.py` ไม่มีบน main → ย้าย `_legacy_step_progress` ไป `car_flows/diis.py`)
- ผ่านแต่ยังอ้าง template ต้องแก้ตามหลัง: `ab471be7` (`car_tasks.py:65` เรียก `utils.car_form_flow.search`, `car_tasks/index.html` อ้าง `form_template` และ route `car_form_requests.detail`), `4d6a16b1` (`test_car_flash_messages.py` import `test_car_form_templates_views` และมี test toast ของหน้า template → ลบ test นั้น)

`8ecbab8a` `95f8ac2d` (ปฏิทินแสดง `pending`, ช่วงถึงวันกลับ): เขียนใหม่ใน Phase 2 ให้ครอบคลุมสถานะ `snor`

### 2.2 ทิ้ง
ทุก commit `car_form_templates`, `car_form_requests`, `car_form_paper`, `car_form_seeds`, `car_form_keys`, `car_form_flow`, flag `CAR_LEGACY_*` (`5d03459c`, `71b0e5e1`), สคริปต์ seed/rekey, spec POC 4 ไฟล์ (ย้ายไป `docs/specs/archive/` หรือลบ)

## 3. สิ่งที่ยกมาจาก POC (copy แล้วปรับ)

| จาก (tag `archive/poc-car-form-templates`) | ไปที่ | ปรับ |
|---|---|---|
| `StepApproval`, `CarApplicationAuditLog` ใน `vehicle_applications.py` | ที่เดิม | ไม่มีอะไรอ้าง template |
| `car_form_flow.py` (approve/deny/step_progress) | `kampan/utils/car_flows/snor.py` | step มาจาก `SNOR_ROUTES` + `CarFlowPosition` แทน template |
| `car_form_requests/_components.html`, `detail.html`, `inbox.html`, `index.html`, `_new_request_modal.html` | `templates/vehicle_lending/snor_car_requests/` | modal เลือกประเภทแทนเลือก template |
| `car_form_paper.py` (เติมข้อความลง PDF) | `kampan/utils/car_paper.py` | placements เป็นค่าคงที่, PDF ใน `static/car_papers/` |
| placements ของ `physical_*` ใน `car_form_seeds.py` | `kampan/utils/car_paper_layouts.py` | 4 layout |
| กฎ "พขร. เป็นผู้อนุมัติไม่ได้" (`84e1726d`) | validation ของ `CarFlowPosition` | |
| `User.can_approve_car_forms` (`ced2dbfd`) | `User.has_snor_inbox()` | ใช้ตำแหน่ง + supervisor แทน |

## 4. Phases

แต่ละ phase merge ได้แยกกัน, ทำแบบ TDD, micro commits

### Phase 0: ย้อน branch (0.5 วัน) — ✅ 2569-11-07
ผล: branch `snor-car-booking` แตกจาก `develop` (= `main` `0c04b743`), tag `archive/poc-car-form-templates`, cherry-pick 23 commit, ข้าม `6b5f89f8` `fbd6fa48` (stepper ในปฏิทิน ผูกกับ `car_form_flow`) ไปทำใหม่ด้วย TDD ใน Phase 2, เพิ่ม `utils.car_search` แทน `car_form_flow.search` ใน car_tasks · suite: 261 passed, 2 failed (เดิม) · DB local: รัน `scripts/migrate_drop_car_form_poc.py` แล้ว (ย้ายคำขอจาก template 9 รายการไป `car_applications_poc_archive`, rename `car_form_templates`/`car_form_paper_files` เป็น `*_poc_archive`, backup ก่อนรันด้วย mongodump) · ต้องรันบน staging/production ด้วยถ้าเคย deploy POC · ยังค้าง: ตรวจใน browser

- [ ] ข้อ 1 ทั้งหมด
- [ ] รัน test เต็ม: test DIIS เดิม (`test_car_applications_workflow.py`, `test_car_application_email.py`) ผ่านโดยไม่ต้องเปิด flag
- [ ] เปิดหน้าใน browser: ยื่น → หัวหน้า → พัสดุ → ผอ. ของ DIIS ยังทำงาน, toast/ปฏิทิน/car_tasks ใหม่แสดงถูก

### Phase 1: เปิด/ปิดระบบต่อ org + โครง flow (2 วัน)
- [ ] `Organization.enabled_modules` + `car_flow` + `has_module()` (None = เปิดทั้งหมด)
- [ ] `acl.module_required()` ใน `before_request` ของ blueprint แต่ละระบบ, test: org ที่ปิด module เข้า URL ตรงได้ 404, org เดิม (None) เข้าได้ทุกระบบ
- [ ] gate ภายในระบบรถ: route DIIS ↔ route สนอ. ตาม `car_flow`, ส่วนที่ใช้ร่วมเปิดทั้งคู่
- [ ] หน้าเลือกระบบแสดงเฉพาะ module ที่เปิด, เปิดอันเดียว → redirect เข้าเลย, sidebar รถตาม flow
- [ ] การ์ด "ระบบที่เปิดใช้" ในหน้าแก้ org ของ admin ระบบ (checkbox + radio flow), ห้ามเปลี่ยน flow เมื่อมีคำขอค้าง, audit การเปลี่ยน
- [ ] org ใหม่เริ่มที่ `[]`
- [ ] `CarFlowPosition` + หน้า `/settings/positions` (เลือกผู้ใช้ต่อตำแหน่ง, เลขา, ห้าม พขร.)
- [x] `business_days_between()` (จันทร์-ศุกร์) · ~~`CarHoliday` + หน้า `/settings/holidays`~~ ถอดออก 2569-12-01
- [ ] `Car.seat_count` ในฟอร์มรถ

### Phase 2: ยื่นและอนุมัติ (3 วัน) — แกนหลัก
- [ ] `SNOR_ROUTES` + engine `approve/deny/current_approver/step_progress` (unit test ทุก route ทั้ง 5 แบบ)
- [ ] ฟอร์มยื่น 4 ประเภท, เตือนเร่งด่วน < 3 วันทำการ, ห้าม > 30 วัน, เลือกผู้บังคับบัญชา, ยื่นในนามชมรม
- [ ] คำขอของฉัน (R1), detail + stepper + audit log, inbox ต่อผู้อนุมัติ
- [ ] ขั้นผู้จัดรถ: เลือกรถ/พขร., ตรวจรถ/พขร. ไม่ชนเวลา
- [ ] ยกเลิก (R4) รวม `cancel_requested`
- [ ] ปฏิทินแสดงคำขอ `snor` ทุกสถานะที่ยังไม่ปิด, modal ใช้ stepper
- [ ] อีเมลทุกเหตุการณ์ในข้อ 9 ของ spec (sandboxed jinja)
- [ ] ACL test: คนนอกขั้นปัจจุบัน approve ไม่ได้, คนต่าง org ไม่เห็น, ผู้ขอเห็นแค่ของตัวเอง

### Phase 3: งานผู้จัดรถ (2 วัน)
- [ ] เปลี่ยนรถ/พขร. หลังจัดแล้ว (D3)
- [ ] แก้เวลา + อีเมลยืนยันด้วย token (D2)
- [ ] เพิ่มงานแทรก (D2, รอ Q8)
- [ ] แนะนำรถ/พขร. (D5): ที่นั่งพอ, ว่าง, งานน้อยสุดในสัปดาห์
- [ ] สถิติสัปดาห์ (D4)

### Phase 4: พขร. และแบบประเมิน (1 วัน)
- [ ] car_tasks: เลขไมล์บังคับ, น้ำมัน (ลิตร), กรณีค่าใช้จ่าย (P1) เฉพาะ org `snor`
- [ ] seed แบบประเมินความพึงพอใจ 10 ข้อ, ลิงก์จากหน้าคำขอ + อีเมลหลังปิดงาน, เติมวันที่/รถ/พขร. ให้

### Phase 5: เอกสาร (2 วัน, F1 blocked by Q7)
- [ ] copy PDF ต้นฉบับ 4 แบบจาก `~/Documents/ขอใช้รถ/` ไป `kampan/static/car_papers/` (ชื่อไฟล์ ASCII: `domestic.pdf`, `airport.pdf`, `welfare.pdf`, `abroad.pdf`)
- [ ] ใบขอใช้รถ PDF 4 แบบ (D1) พร้อมชื่อ/ตำแหน่ง/เวลาอนุมัติแต่ละขั้น เทียบผลกับ `ตัวอย่างการกรอก/ตัวอย่าง_ขอใช้รถยนต์ไปปฏิบัติงานต่างประเทศ.pdf`
- [ ] เอกสารเบิก .docx 5 แบบด้วย `docxtpl` (F1), role การเงิน
- [ ] (ระยะ 2) ภาพลายเซ็นผู้อนุมัติ

### Phase 6: สถิติและ deploy (1.5 วัน)
- [ ] หน้าสถิติ สัปดาห์/เดือน/ปี (S1): จำนวนงาน, งานต่อ พขร., ไมล์ต่อรถ (aggregation pipeline)
- [ ] index ตาม spec ข้อ 7.3
- [ ] staging: สร้าง org สนอ. (`car_flow="snor"`), ตั้งตำแหน่ง 6 ตำแหน่ง, รถ + ที่นั่ง, pilot กับกอง
- [ ] backup ก่อน deploy (staging ไม่มี NTP นาฬิกาอาจเพี้ยน)

รวมประมาณ **12–13 วันทำงาน** ไม่รวมเวลารอคำตอบ Q1–Q10

## 4.1 เปลี่ยนแผน 2569-11-07: แยกเป็นโมดูล `snor_car`

ผู้ใช้ตัดสินใจแยกระบบรถ สนอ. ออกจากระบบรถ DIIS ทั้ง UI และ model (กลัวสำนักขอ UI ต่างกัน)
- ตัด `Organization.car_flow`, ตัวเลือก flow ในหน้าแก้ org, gate `CAR_FLOW_OF_ENDPOINT`, เงื่อนไข `car_flow` ใน sidebar/ปฏิทิน DIIS
- เพิ่ม module key `snor_car` ("ระบบจองรถออนไลน์"), package `views/snor_car/`, `templates/snor_car/`, model `SnorCarRequest` (collection `snor_car_requests`)
- ย้ายสิ่งที่ทำใน slice 7, 9–11 (ตำแหน่งผู้อนุมัติ, ยื่น/อนุมัติ/ไม่อนุมัติ) เข้าโมดูลใหม่ และเอา field ที่เพิ่มใน `CarApplication` ออก
- ปฏิทิน, งานคนขับ, ประวัติ, จัดการรถ ของ สนอ. ทำแยก (copy UI แล้วปรับ) เพิ่มราว 2 วัน

## 5. ความเสี่ยง

| ความเสี่ยง | รับมือ |
|---|---|
| cherry-pick UI แล้วชนกับโค้ด template | ทำทีละ commit, ถ้าชนมากให้ copy ไฟล์ template HTML จาก tag แล้วลบส่วน template ทีหลัง |
| ผู้ขอข้ามคณะไม่มี role ใน org (Q1) | ต้องตอบก่อน Phase 2 เพราะกระทบ ACL ทุก route |
| ไม่มีไฟล์ต้นฉบับ PDF/Word (Q7) | Phase 5 ทำท้ายสุด, ระหว่างนั้นพิมพ์เป็น HTML ชั่วคราว |
| หน้าที่คล้ายกันมี 2 ชุด (DIIS / สนอ.) | แก้ bug อาจต้องแก้สองที่ ยอมรับเพื่อให้ UI แยกกันได้ ส่วนที่ไม่มี UI (`Car`, อีเมล, ACL, business_days) ยังใช้ร่วม |
| ผู้บังคับบัญชาเป็นคนที่ผู้ขอเลือกเอง (เลือกผิดคน/เลือกตัวเอง) | ห้ามเลือกตัวเอง, ผู้จัดรถเห็นชื่อผู้บังคับบัญชาและตีกลับได้ |
