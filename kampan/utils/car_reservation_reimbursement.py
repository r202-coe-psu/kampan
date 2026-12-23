"""ส่งเบิกของระบบจองรถ: ยังไม่ส่ง -> ส่งเบิกแล้ว (รอเบิก) -> เบิกแล้ว

ทุกการเปลี่ยนสถานะเป็น update เดียว (เงื่อนไข, $set, $push ประวัติ) ไม่ save ทั้งเอกสาร เพราะผู้ขออาจกำลังยืนยัน
เวลาปิดงานของคำขอเดียวกันพร้อมกัน สองคนกดพร้อมกัน คนที่สองได้ ConcurrentChangeError
"""

import dataclasses
import datetime

from kampan import models
from kampan.utils import car_reservation_finance as finance
from kampan.utils import car_reservation_flow as flow

NOT_ALLOWED = "ไม่มีสิทธิ์ดำเนินการเรื่องส่งเบิก"
MUST_CLOSE_FIRST = "ต้องปิดงานก่อน"
REASON_REQUIRED = "กรุณาระบุเหตุผลที่ยกเลิกการส่งเบิก"

# ผู้ส่งเบิกและยกเลิกการส่ง (admin ของระบบผ่านด้วย ดู access_for)
MANAGER_ROLES = frozenset({"dispatcher", "admin"})
# ผู้เห็นงานรอเบิก กดเบิกแล้ว/แก้กลับ และออกเอกสารการเงิน
FINANCE_ROLES = frozenset(finance.FINANCE_ROLES)
# เงื่อนไขใน DB ของใบที่ส่งแล้วและการเงินยังไม่ปิด
WAITING = {"reimbursement_sent_at": {"$ne": None}, "reimbursed_at": None}


@dataclasses.dataclass(frozen=True)
class Access:
    """สิทธิ์เรื่องเบิกของผู้ดูใน org หนึ่ง หน้าที่วนหลายคำขอโหลดครั้งเดียวด้วย access_for แล้วส่งต่อ"""

    can_manage: bool = False
    can_view_queue: bool = False


def access_for(organization, user) -> Access:
    """สิทธิ์ของ user ด้วย query เดียว เมนู ปุ่ม และ route ใช้ตัวนี้ร่วมกัน ลิงก์ที่เห็นจึงกดแล้วไม่เจอ 403"""
    if organization is None or user is None:
        return Access()
    keys = flow.held_roles(organization, user).keys
    is_system_admin = "admin" in user.roles
    return Access(
        can_manage=is_system_admin or bool(keys & MANAGER_ROLES),
        can_view_queue=is_system_admin or bool(keys & FINANCE_ROLES),
    )


def can_manage(organization, user):
    return access_for(organization, user).can_manage


def can_view_queue(organization, user):
    return access_for(organization, user).can_view_queue


def queue(organization, done=False):
    """งานของการเงินใน org: รอเบิก หรือเบิกแล้ว (done) ส่งล่าสุดขึ้นก่อน"""
    return models.CarReservation.objects(
        organization=organization,
        reimbursement_sent_at__ne=None,
        **({"reimbursed_at__ne": None} if done else {"reimbursed_at": None}),
    ).order_by("-reimbursement_sent_at", "-id")


def _change(app, user, action, *, expected, values, comment=""):
    flow._update_if(app, expected, values, flow._new_log(action, user, comment=comment))


def send(app, user):
    """ส่งเบิกใบที่เสร็จสิ้นแล้วและยังไม่ส่ง"""
    if not can_manage(app.organization, user):
        raise flow.FlowError(NOT_ALLOWED)
    if app.status != "completed":
        raise flow.FlowError(MUST_CLOSE_FIRST)
    _change(
        app,
        user,
        "reimbursement_sent",
        # None match ทั้งค่า null และใบเก่าที่ไม่มีฟิลด์
        expected={"status": "completed", "reimbursement_sent_at": None},
        values={
            "reimbursement_sent_at": datetime.datetime.now(),
            "reimbursement_sent_by": user.to_dbref(),
        },
    )


def cancel_send(app, user, reason):
    """ดึงใบกลับเป็นยังไม่ส่ง ตัวเลขในเอกสารการเงินที่บันทึกไว้ไม่ถูกลบ"""
    if not can_manage(app.organization, user):
        raise flow.FlowError(NOT_ALLOWED)
    reason = (reason or "").strip()
    if not reason:
        raise flow.FlowError(REASON_REQUIRED)
    _change(
        app,
        user,
        "reimbursement_cancelled",
        expected=WAITING,
        values={"reimbursement_sent_at": None, "reimbursement_sent_by": None},
        comment=reason,
    )


def complete(app, user):
    """การเงินเบิกแล้ว: หลังจากนี้ผู้จัดรถยกเลิกการส่งไม่ได้"""
    if not can_view_queue(app.organization, user):
        raise flow.FlowError(NOT_ALLOWED)
    _change(
        app,
        user,
        "reimbursement_completed",
        expected=WAITING,
        values={"reimbursed_at": datetime.datetime.now(), "reimbursed_by": user.to_dbref()},
    )


def reopen(app, user):
    """แก้ "เบิกแล้ว" กลับเป็นรอเบิก"""
    if not can_view_queue(app.organization, user):
        raise flow.FlowError(NOT_ALLOWED)
    _change(
        app,
        user,
        "reimbursement_reopened",
        expected={"reimbursed_at": {"$ne": None}},
        values={"reimbursed_at": None, "reimbursed_by": None},
    )
