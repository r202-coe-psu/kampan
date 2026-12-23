# ระบบจองรถ สนอ.: ส่งเบิก และ role finance (implementation plan)

- Issues: [#119 ปุ่มส่งเบิก](https://github.com/r202-coe-psu/kampan/issues/119), [#120 role finance](https://github.com/r202-coe-psu/kampan/issues/120) (parent #106 ข้อ 14–15)
- วันที่ตกลง spec: 23/12/2569
- ส่งงาน: PR เดียวเข้า `develop` ปิดทั้งสอง issue ทำ role finance ก่อนปุ่ม
- วิธีทำ: TDD ทีละ slice (red → green) ตามลำดับในหัวข้อ "Slices"

## 1. พฤติกรรมที่ตกลงกัน

สถานะเบิกของใบ: **ยังไม่ส่ง** → **ส่งเบิกแล้ว (รอเบิก)** → **เบิกแล้ว**

| การกระทำ | ใครทำได้ | เงื่อนไข | ผลต่อข้อมูล | แจ้งใคร |
|---|---|---|---|---|
| ส่งเบิก | dispatcher, admin | `status == "completed"` และยังไม่ส่ง ทุกประเภทใบ รวมสนามบินและงานแทรก | ตั้ง `reimbursement_sent_at/by` | finance ทุกคน ในระบบ + เมล |
| ยกเลิกการส่ง | dispatcher, admin | ส่งแล้วและยังไม่ "เบิกแล้ว" ต้องใส่เหตุผล | ล้าง `reimbursement_sent_at/by` | finance ทุกคน ในระบบอย่างเดียว พร้อมเหตุผล |
| เบิกแล้ว | finance, admin | ส่งแล้วและยังไม่ "เบิกแล้ว" | ตั้ง `reimbursed_at/by` | คนที่กดส่งเบิก ในระบบอย่างเดียว |
| แก้กลับเป็นรอเบิก | finance, admin | "เบิกแล้ว" | ล้าง `reimbursed_at/by` | ไม่แจ้ง |

- ผู้ขอโต้แย้งเวลาปิดงานหลังใบถูกส่งเบิก: แจ้ง finance ทุกคนในระบบเพิ่มจากผู้จัดรถ (อีเมลถึงผู้จัดรถอย่างเดียวเหมือนเดิม)

- ทุกการกระทำบันทึก audit log
- ใบที่ปิดแล้วแต่ไม่ต้องเบิก รวมถึงใบเก่า ปล่อยเป็น "ยังไม่ส่ง" ไม่มีปุ่ม "ไม่ต้องเบิก" และไม่ต้อง migrate
- ยกเลิกแล้วส่งใหม่ได้ ตัวเลขใน `CarReservationFinanceDocument` ไม่ถูกลบ

### คำเตือนใน modal ส่งเบิก (เตือนอย่างเดียว ไม่บล็อก)

- มีรถอย่างน้อยหนึ่งคันที่ `close_confirmation_status()` เป็น `pending` หรือ `disputed`
- หน่วยงานยังไม่มีสมาชิก active ที่ถือ role finance: "ยังไม่มีเจ้าหน้าที่การเงิน จะไม่มีใครได้รับแจ้ง"

### สิทธิ์เอกสารการเงิน (เปลี่ยนจากเดิม)

- กรอก/บันทึก/ดาวน์โหลดได้เฉพาะ **finance กับ admin** และ **หลังส่งเบิกแล้ว** (รอเบิกหรือเบิกแล้ว)
- dispatcher, head และผู้อนุมัติทุกขั้น **เสียสิทธิ์นี้**
- ใบเก่าที่เคยกรอกไว้ต้องกดส่งเบิกก่อน แล้วค่าที่บันทึกไว้จะกลับมาแสดง
- ใบสนามบินส่งเบิกได้ แต่ไม่มีเอกสาร ให้แสดง "ไม่มีแบบฟอร์มเบิกในระบบ"
- finance พิมพ์ PDF ใบขอใช้รถได้เฉพาะใบที่ส่งเบิกแล้ว สิทธิ์พิมพ์ของคนกลุ่มเดิมไม่เปลี่ยน

### admin

"admin" คือ admin ของ org และ admin ของระบบ (`"admin" in user.roles`) ตามที่ `acl.organization_roles_required` ปล่อยผ่านอยู่แล้ว เมนู ปุ่ม และ route ต้องใช้ helper ตัวเดียวกัน เพื่อไม่ให้มีลิงก์ที่กดแล้วเจอ 403

## 2. หน้าจอ

### งานทั้งหมด (ใหม่) — dispatcher, admin

- แสดงใบ `active` และ `completed` ของ org เรียงตามวันที่ยื่นใหม่ไปเก่า (เลือกเรียงตามวันออกเดินทางได้) แบ่งหน้า
- ตัวกรอง: สถานะเบิก (ยังไม่ส่ง/รอเบิก/เบิกแล้ว), ประเภทใบ, ช่วงวันเดินทาง, ค้นหาข้อความ
  - ตัวกรอง "ยังไม่ส่ง" หมายถึงใบ `completed` ที่ยังไม่ส่ง ไม่รวมใบที่ยังไม่ปิดงาน
- ช่องเบิกของแต่ละแถว
  - ยังไม่ปิดงาน: ปุ่ม "ส่งเบิก" กดไม่ได้ พร้อม tooltip "ต้องปิดงานก่อน" (tooltip ต้องขึ้นแม้ปุ่ม disabled และใช้คีย์บอร์ดเข้าถึงได้)
  - ปิดแล้ว: ปุ่ม "ส่งเบิก" เปิด modal ยืนยัน
  - ส่งแล้ว: ป้าย "ส่งเบิกแล้ว" + วันที่ และทางยกเลิกการส่ง
  - เบิกแล้ว: ป้าย "เบิกแล้ว" + วันที่

### งานรอเบิก (ใหม่) — finance, admin

- แท็บ "รอเบิก" (ค่าเริ่มต้น) และ "เบิกแล้ว" เรียงตาม `reimbursement_sent_at` ใหม่ไปเก่า แบ่งหน้า
- แต่ละแถวเปิดใบขอและเอกสารการเงินได้ มีปุ่ม "เบิกแล้ว" หรือ "แก้กลับเป็นรอเบิก" ตามแท็บ
- เมนู sidebar มี badge จำนวนใบที่รอเบิก คนที่ไม่มีสิทธิ์ไม่เห็นเมนู

### หน้ารายละเอียดใบขอ

- dispatcher/admin: ปุ่มส่งเบิก/ยกเลิกการส่ง กติกาเดียวกับหน้างานทั้งหมด
- finance/admin: ปุ่มเบิกแล้ว/แก้กลับ และการ์ดเอกสารการเงิน
- สถานะเบิกและ audit log ชนิด `reimbursement_*` เห็นเฉพาะ dispatcher, admin, finance คนอื่น (รวมผู้ขอและคนขับ) ต้องไม่เห็นทั้งป้ายและประวัติ
- log `document_issued` ของใบขอใช้รถแสดงเหมือนเดิม ส่วนของใบเบิกซ่อนจากคนกลุ่มเดียวกัน เพราะออกได้หลังส่งเบิกเท่านั้น จึงบอกสถานะเบิก

## 3. การเปลี่ยนแปลงในโค้ด

### Model

`kampan/models/organizations.py`
- เพิ่ม `("finance", "เจ้าหน้าที่การเงิน")` ใน `ORGANIZATION_ROLES`
- **ไม่**เพิ่มใน `RESERVATION_APPROVER_ROLE_KEYS` และ `DEFAULT_ENABLED_ROLE_KEYS` ผู้ดูแลระบบเปิด role ให้ สนอ. เองในหน้าตั้งค่าหน่วยงาน
- เพิ่มสี badge `.role-finance` ใน `kampan/web/static/css/setup.css` แล้ว build `app.css` ตามวิธีของโปรเจกต์

`kampan/models/car_reservations.py`
- `CarReservation`: `reimbursement_sent_at`, `reimbursement_sent_by`, `reimbursed_at`, `reimbursed_by`
- `AUDIT_ACTIONS`: `reimbursement_sent` ส่งเบิก, `reimbursement_cancelled` ยกเลิกการส่งเบิก, `reimbursement_completed` เบิกแล้ว, `reimbursement_reopened` แก้กลับเป็นรอเบิก
- index สำหรับรายการและ badge ของ finance: `("organization", "reimbursed_at", "-reimbursement_sent_at", "-id")`

### กติกา: module ใหม่ `kampan/utils/car_reservation_reimbursement.py`

`car_reservation_flow.py` ยาวกว่า 2,000 บรรทัดแล้ว จึงแยก module ใหม่ interface ที่คาดไว้:

```python
can_send(app, user)          # รวมเงื่อนไขสถานะ
can_cancel_send(app, user)
can_complete(app, user)
can_reopen(app, user)
send(app, user)              # ผิดเงื่อนไข -> flow.FlowError, ชนกัน -> flow.ConcurrentChangeError
cancel_send(app, user, reason)
complete(app, user)
reopen(app, user)
send_warnings(app)           # ข้อความเตือนของ modal
can_manage(organization, user)       # dispatcher/admin: เมนูงานทั้งหมด
can_view_queue(organization, user)   # finance/admin: เมนูงานรอเบิก
can_view_status(organization, user)  # dispatcher/admin/finance: ป้ายและประวัติ
```

- เปลี่ยนสถานะแบบ atomic ตามแบบ `flow._update_if`: เงื่อนไข `$set` และ `$push` log อยู่ใน update เดียว ห้าม `save()` ทั้งเอกสาร เพราะผู้ขออาจยืนยันเวลาปิดงานพร้อมกัน
- เงื่อนไข "ยังไม่ส่ง" ใช้ `reimbursement_sent_at: None` ซึ่ง match ทั้งค่า null และใบเก่าที่ไม่มี field
- หน้ารายการห้าม query สิทธิ์หรือสมาชิกซ้ำทีละแถว ให้โหลดสิทธิ์ครั้งเดียวต่อ request

`kampan/utils/car_reservation_finance.py`
- `FINANCE_ROLES = ("admin", "finance")`
- `documents_for_reservation` คืนรายการเฉพาะใบที่ส่งเบิกแล้ว และ route `finance_document` ตรวจเงื่อนไขเดียวกันฝั่ง server (403)

`kampan/utils/car_reservation_flow.py`
- `can_print_paper`: เพิ่มกรณี finance กับใบที่ส่งเบิกแล้ว
- ระวัง `REQUEST_ROW_FIELDS` (โหลดด้วย `.only()`): ถ้ากฎใหม่อ่าน field เบิก ต้องเพิ่ม field ในนี้ ไม่อย่างนั้นเมนูออกเอกสารใน "คำขอของฉัน" จะเห็นเป็นยังไม่ส่ง

### Routes

| Method | Path | สิทธิ์ |
|---|---|---|
| GET | `/car_reservation/requests/all` | dispatcher, admin |
| GET | `/car_reservation/requests/reimbursements` | finance, admin |
| POST | `/car_reservation/requests/<id>/reimbursement/send` | dispatcher, admin |
| POST | `/car_reservation/requests/<id>/reimbursement/cancel` | dispatcher, admin |
| POST | `/car_reservation/requests/<id>/reimbursement/complete` | finance, admin |
| POST | `/car_reservation/requests/<id>/reimbursement/reopen` | finance, admin |

- อยู่ในไฟล์ view ใหม่ได้ เพราะ `requests.py` ยาวแล้ว แต่ path แบบคงที่ต้องไม่ถูก `/<request_id>` จับก่อน
- ทุก POST ตรวจ CSRF และหาใบด้วย `organization=g.organization` (ใบของ org อื่น = 404)
- ไม่มีสิทธิ์ = 403, สถานะเปลี่ยนไปแล้ว = flash `ALREADY_HANDLED` แล้ว redirect
- กลับไปหน้าเดิมด้วย whitelist แบบ `inbox_url_if_requested` ห้ามรับ URL อิสระ

### แจ้งเตือนและเมล (`kampan/utils/car_reservation_email.py`)

- `reimbursement_sent`: เพิ่มใน `EVENTS`, `people_for` (สมาชิก active ที่ถือ role finance), `IN_APP_TITLES` เรียกผ่าน `notify()`
- `reimbursement_cancelled`, `reimbursement_completed`: ใช้ `notify_in_app()` เท่านั้น ห้ามมีเมล
- **กับดัก:** `recipients_for` เพิ่ม `contact_email` เมื่อผู้ขออยู่ในรายชื่อผู้รับ ถ้าผู้ขอถือ role finance ด้วย ผู้ติดต่อจะได้เมลส่งเบิก ต้องกันกรณีนี้
- ข้อความแจ้งยกเลิกมีสถานที่และเหตุผล รวมกันต้องไม่เกิน `Notification.message` (1024)
- template ไฟล์ `kampan/web/templates/email/car_reservation/reimbursement_sent.html`
- ลงทะเบียน `car_reservation_reimbursement_sent` ใน `kampan/models/email_templates.py` ให้แก้ข้อความในหน้า email template ได้
- เพิ่มไอคอนของเหตุการณ์ใหม่ใน `notifications/_item.html`

## 4. Seams ของ test

| Seam | จับอะไรได้ | พลาดอะไร |
|---|---|---|
| HTTP routes ผ่าน Flask test client | สิทธิ์, org scoping, เงื่อนไขสถานะ, สิ่งที่แต่ละ role เห็น | หน้าตาและ JS ของ modal |
| `car_reservation_reimbursement` (`send`, `cancel_send`, `complete`, `reopen`) | สองคนกดชนกัน, การแก้ไขพร้อมกันไม่ทับกัน | การต่อกับหน้าเว็บ |
| `recipients_for` และแจ้งเตือนที่ผู้รับเห็นในหน้า notifications | ผู้รับถูกคน, ช่องทางถูก | การส่ง SMTP จริง |

- mock เฉพาะขอบระบบ คือคิว Redis ตาม fixture `mock_redis_queue` ที่มีอยู่
- `tests/` ใช้ mongomock ถ้าพฤติกรรม update ต่างจาก MongoDB จริงให้บันทึกไว้ใน PR

## 5. Slices (ทำทีละข้อ red → green → commit)

1. **role finance**: org ที่เปิด role เลือก finance ให้สมาชิกได้ org ที่ไม่เคยตั้งยังเห็น 8 role เดิม ถือร่วมกับ role อื่นได้ ไม่อยู่ในสายอนุมัติ มีสี badge
2. **ส่งเบิก**: dispatcher ส่งใบที่ปิดแล้วได้ มี audit log ใบที่ยังไม่ปิดส่งไม่ได้
3. **สิทธิ์และ org**: role อื่นส่งไม่ได้ ใบของ org อื่น 404 ทุกประเภทใบส่งได้
4. **ส่งซ้ำ/ชนกัน**: คนที่สองได้ข้อความว่าถูกดำเนินการแล้ว มี log และแจ้งเตือนครั้งเดียว
5. **แจ้ง finance**: ทุกคนที่ถือ role ได้แจ้งในระบบและเมล สมาชิกที่ไม่ active ไม่ได้ `contact_email` ไม่ได้ ไม่มี finance ก็ส่งเบิกสำเร็จ แก้ข้อความเมลราย org ได้
6. **ยกเลิกการส่ง**: ต้องมีเหตุผล ใบที่เบิกแล้วยกเลิกไม่ได้ แจ้งในระบบ ไม่มีเมล ส่งใหม่ได้ ตัวเลขเดิมยังอยู่
7. **เบิกแล้ว/แก้กลับ**: finance และ admin ทำได้ dispatcher ทำไม่ได้ แจ้งคนที่กดส่ง แก้กลับไม่แจ้ง
8. **สิทธิ์เอกสารการเงิน**: finance/admin เปิดได้หลังส่งเท่านั้น กลุ่มเดิม 403 ใบเก่าส่งแล้วเห็นค่าเดิม finance พิมพ์ใบขอได้เฉพาะใบที่ส่งแล้ว
9. **หน้างานรอเบิก**: สองแท็บ ลำดับ ใบสนามบิน แบ่งหน้า เมนูและ badge
10. **หน้างานทั้งหมด**: ขอบเขตใบ ตัวกรอง ปุ่มแต่ละสถานะ tooltip เมนู
11. **หน้ารายละเอียด**: ปุ่ม คำเตือนใน modal และการซ่อนสถานะ/ประวัติจากคนอื่น

### Test เดิมที่ต้องเปลี่ยนตาม spec

- `tests/test_car_reservation_finance.py`: head/dispatcher เคยออกเอกสารได้ และใบ fixture เป็น `completed` ที่ยังไม่ส่งเบิก แก้ fixture ให้ส่งเบิกแล้ว และกลับความคาดหวังของกลุ่มเดิมเป็น 403
- `tests/test_car_reservation_sidebar.py` (`ROLE_CASES`): เพิ่ม finance และเมนูใหม่ของ dispatcher/admin
- `tests/test_email_templates_views.py`: รายการ template เพิ่มหนึ่งรายการ

test เดิมอื่นที่พังถือเป็น regression ให้แก้โค้ด ไม่ใช่แก้ test

## 6. ถือว่าเสร็จเมื่อ

- [ ] #119: ใบที่ปิดแล้วกดส่งเบิกได้ ใบที่ยังไม่ปิดกดไม่ได้ และ finance ได้รับแจ้ง
- [ ] #120: finance เห็นใบที่ส่งเบิกและได้รับเมล คนที่ไม่มีสิทธิ์ไม่เห็นเมนู
- [ ] พฤติกรรมในหัวข้อ 1–2 มี test ครบ และ `pytest` ผ่านทั้งชุด
- [ ] เปิดหน้าจริงใน browser แล้วกดครบเส้นทาง ส่ง → เบิกแล้ว → แก้กลับ → ยกเลิก ทั้งจอปกติและมือถือ

## 7. ตอนขึ้นระบบ

1. แจ้ง สนอ. ว่าผู้จัดรถ หัวหน้าฝ่าย และผู้อนุมัติจะเปิดเอกสารการเงินไม่ได้อีก
2. ผู้ดูแลระบบเปิด role finance ให้ สนอ. ในหน้าตั้งค่าหน่วยงาน
3. ตั้งสมาชิกอย่างน้อยหนึ่งคนให้ถือ role finance

ต้อง restart web และ RQ worker เป็นโค้ดใหม่พร้อมกัน โค้ดเดิมเปิดใบที่ส่งเบิกแล้วไม่ได้ (`FieldDoesNotExist`)

### ถอยกลับ (rollback) หลังมีคนใช้แล้ว

หยุด web และ worker, สำรองฐานข้อมูล (ข้อมูลการเบิกจะหายจากระบบ), รันคำสั่งนี้ใน `mongosh` แล้วจึงเปิดโค้ดเดิม

```javascript
db.car_reservations.updateMany({}, {
  $unset: { reimbursement_sent_at: "", reimbursement_sent_by: "", reimbursed_at: "", reimbursed_by: "" },
  $pull: { audit_logs: { action: /^reimbursement_/ } },
});
for (const name of ["organization_user_roles", "temporary_users"]) {
  // คนที่ถือ finance อย่างเดียวต้องเหลืออย่างน้อยหนึ่ง role ไม่อย่างนั้นบันทึกสมาชิกไม่ได้
  db[name].updateMany({ roles: ["finance"] }, { $set: { roles: ["staff"] } });
  db[name].updateMany({ roles: "finance" }, { $pull: { roles: "finance" } });
}
db.organization_user_roles.updateMany({ acting_roles: "finance" }, { $pull: { acting_roles: "finance" } });
db.organizations.updateMany({ enabled_roles: "finance" }, { $pull: { enabled_roles: "finance" } });
db.email_templates.deleteMany({ type: "car_reservation_reimbursement_sent" });
```

## 8. ไม่อยู่ในขอบเขต

- แบบฟอร์มเบิกของใบสนามบินและการคำนวณค่าสนามบิน
- ปุ่ม "ไม่ต้องเบิก" และการส่งเบิกหลายใบพร้อมกัน
- การแจ้งผู้ขอหรือคนขับเรื่องการเบิก
