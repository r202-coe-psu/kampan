"""ส่งเบิกของระบบจองรถ: ยังไม่ส่ง -> ส่งเบิกแล้ว (รอเบิก) -> เบิกแล้ว

ทุกการเปลี่ยนสถานะเป็น update เดียว (เงื่อนไข, $set, $push ประวัติ) ไม่ save ทั้งเอกสาร เพราะผู้ขออาจกำลังยืนยัน
เวลาปิดงานของคำขอเดียวกันพร้อมกัน สองคนกดพร้อมกัน คนที่สองได้ ConcurrentChangeError
"""

import dataclasses
import datetime

import mongoengine as me

from kampan import models
from kampan.utils import car_reservation_finance as finance
from kampan.utils import car_reservation_flow as flow

NOT_ALLOWED = "ไม่มีสิทธิ์ดำเนินการเรื่องส่งเบิก"
MUST_CLOSE_FIRST = "ต้องปิดงานก่อน"
REASON_REQUIRED = "กรุณาระบุเหตุผลที่ยกเลิกการส่งเบิก"
DOCUMENT_REQUIRED = "ต้องบันทึกใบเบิกก่อนกดเบิกแล้ว"
AMOUNT_REQUIRED = "ยอดรวมในใบเบิกเป็น 0 บาท กรอกยอดเงินแล้วบันทึกก่อนกดเบิกแล้ว"
LOCKED = "ใบนี้เบิกแล้ว แก้ไขไม่ได้ ถ้าต้องแก้ตัวเลขให้แก้กลับเป็นรอเบิกก่อน"
STALE = "มีการบันทึกใบเบิกนี้หลังจากที่คุณเปิดหน้า รายการที่เพิ่งทำจึงไม่สำเร็จ กรุณาตรวจค่าล่าสุดแล้วทำใหม่"

CLOSE_PENDING_WARNING = "ผู้ขอยังไม่ยืนยันเวลาปิดงานครบทุกคัน"
CLOSE_DISPUTED_WARNING = "ผู้ขอแจ้งว่าเวลาปิดงานไม่ถูกต้อง"
NO_FINANCE_WARNING = "ยังไม่มีเจ้าหน้าที่การเงิน จะไม่มีใครได้รับแจ้ง"

# ผู้ส่งเบิกและยกเลิกการส่ง (admin ของระบบผ่านด้วย ดู access_for)
MANAGER_ROLES = frozenset({"dispatcher", "admin"})
# ผู้เห็นคำขอรอเบิก กดเบิกแล้ว/แก้กลับ และออกเอกสารการเงิน
FINANCE_ROLES = frozenset(finance.FINANCE_ROLES)
# เงื่อนไขใน DB ของใบที่ส่งแล้วและการเงินยังไม่ปิด
WAITING = {"reimbursement_sent_at": {"$ne": None}, "reimbursed_at": None}


def is_waiting(app):
    """ส่งเบิกแล้วและการเงินยังไม่ปิด (เงื่อนไขเดียวกับ WAITING)"""
    return app.reimbursement_sent_at is not None and app.reimbursed_at is None


@dataclasses.dataclass(frozen=True)
class Access:
    """สิทธิ์เรื่องเบิกของผู้ดูใน org หนึ่ง หน้าที่วนหลายคำขอโหลดครั้งเดียวด้วย access_for แล้วส่งต่อ"""

    can_manage: bool = False
    can_view_queue: bool = False

    @property
    def can_view_status(self):
        """เห็นป้ายสถานะเบิกและประวัติเรื่องเบิก (ผู้ขอ พขร. และผู้อนุมัติไม่เห็น)"""
        return self.can_manage or self.can_view_queue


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


# ตัวกรองสถานะเบิกของหน้าคำขอทั้งหมด ("ยังไม่ส่ง" นับเฉพาะใบที่ปิดงานแล้ว)
STATES = [("unsent", "ยังไม่ส่ง"), ("waiting", "รอเบิก"), ("done", "เบิกแล้ว")]
STATE_QUERIES = {
    "unsent": {"status": "completed", "reimbursement_sent_at": None},
    "waiting": {"reimbursement_sent_at__ne": None, "reimbursed_at": None},
    "done": {"reimbursed_at__ne": None},
}


# การเรียงของหน้าคำขอทั้งหมด ตัวแรกเป็นค่าเริ่มต้น (-id กันลำดับสลับข้ามหน้าเมื่อเวลาเท่ากัน)
SORTS = [
    ("newest", "คำขอล่าสุด"),
    ("departure_desc", "วันออกเดินทางล่าสุด"),
    ("departure_asc", "วันออกเดินทางเก่าสุด"),
]
DEFAULT_SORT = SORTS[0][0]
SORT_FIELDS = {
    "newest": ("-created_date", "-id"),
    "departure_desc": ("-departure_datetime", "-id"),
    "departure_asc": ("departure_datetime", "id"),
}


def all_jobs(organization, state="", sort=DEFAULT_SORT):
    """งานที่อนุมัติแล้วและที่เสร็จสิ้นของ org กรองตาม STATES และเรียงตาม SORTS ได้"""
    jobs = models.CarReservation.objects(
        organization=organization, status__in=["active", "completed"]
    ).order_by(*SORT_FIELDS[sort])
    return jobs.filter(**STATE_QUERIES[state]) if state else jobs


def has_finance_officer(organization):
    """มีคนได้รับแจ้งเมื่อส่งเบิกไหม (สมาชิก active ที่ถือ role finance)"""
    return bool(flow.members_with_role(organization, "finance"))


def send_warnings(app, has_finance):
    """คำเตือนใน modal ส่งเบิก (เตือนอย่างเดียว ไม่บล็อก) has_finance โหลดครั้งเดียวต่อหน้า"""
    closings = {assignment.close_confirmation_status() for assignment in app.assignments}
    warnings = []
    if "pending" in closings:
        warnings.append(CLOSE_PENDING_WARNING)
    if "disputed" in closings:
        warnings.append(CLOSE_DISPUTED_WARNING)
    if not has_finance:
        warnings.append(NO_FINANCE_WARNING)
    return warnings


def queue(organization, done=False):
    """งานของการเงินใน org: รอเบิก หรือเบิกแล้ว (done) ส่งล่าสุดขึ้นก่อน"""
    return models.CarReservation.objects(
        organization=organization,
        reimbursement_sent_at__ne=None,
        **({"reimbursed_at__ne": None} if done else {"reimbursed_at": None}),
    ).order_by("-reimbursement_sent_at", "-id")


def _tells_reimbursement(log):
    """log นี้บอกว่าใบถูกส่งเบิก: การกดเรื่องเบิก หรือการออกใบเบิก (ซึ่งออกได้หลังส่งเบิกเท่านั้น)"""
    return log.action.startswith("reimbursement_") or (
        log.action == "document_issued"
        and log.comment.startswith(
            (*finance.DOCUMENT_LABELS.values(), *finance.RETIRED_DOCUMENTS.values())
        )
    )


def without_reimbursement_logs(logs):
    """ประวัติสำหรับผู้ที่ไม่มีสิทธิ์เห็นเรื่องเบิก (การออกใบขอใช้รถยังเห็นเหมือนเดิม)"""
    return [log for log in logs if not _tells_reimbursement(log)]


def reimbursement_logs(logs):
    """ประวัติที่แสดงในหน้าเบิก: เฉพาะเรื่องเบิก ไม่รวมขั้นตอนขอและจัดรถ"""
    return [log for log in logs if _tells_reimbursement(log)]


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


def complete(app, user, version):
    """การเงินเบิกแล้ว: หลังจากนี้ผู้จัดรถยกเลิกการส่งไม่ได้ และเอกสารเบิกล็อกจนกว่าจะแก้กลับ

    version: รุ่นของใบเบิก (finance.version_of) ที่ผู้กดเห็นยอดตอนยืนยัน
    """
    if not can_view_queue(app.organization, user):
        raise flow.FlowError(NOT_ALLOWED)
    if is_waiting(app):
        record = finance.saved_claim(app)
        if record is None:
            raise flow.FlowError(DOCUMENT_REQUIRED)
        if finance.version_of(record) != version:
            raise flow.ConcurrentChangeError(STALE)
        if not finance.FinanceData.from_record(record).total:
            raise flow.FlowError(AMOUNT_REQUIRED)
    now = finance.stored_now()
    _change(
        app,
        user,
        "reimbursement_completed",
        expected=WAITING,
        values={"reimbursed_at": now, "reimbursed_by": user.to_dbref()},
    )
    if finance.version_of(finance.saved_claim(app)) != version:
        _undo_complete(app, now)
        raise flow.ConcurrentChangeError(STALE)


def _undo_complete(app, completed_at):
    """มีคนบันทึกใบเบิกระหว่างที่ complete() ตรวจรุ่นกับล็อกใบ: ถอนเฉพาะการกดครั้งนี้พร้อมประวัติของมัน"""
    models.CarReservation._get_collection().update_one(
        {"_id": app.id, "reimbursed_at": completed_at},
        {
            "$set": {"reimbursed_at": None, "reimbursed_by": None},
            "$pull": {
                "audit_logs": {"action": "reimbursement_completed", "created_date": {"$gte": completed_at}}
            },
        },
    )
    app.reload()


def save_document(app, form, user, log_unchanged=True):
    """บันทึกใบเบิกของคำขอที่ยังไม่ "เบิกแล้ว" พร้อมลงประวัติ คืนเอกสารตามที่ฐานข้อมูลเก็บ

    log_unchanged=False: ไม่ลงประวัติเมื่อไม่มีค่าใดเปลี่ยน (ดาวน์โหลดซ้ำ มีประวัติการออกเอกสารอยู่แล้ว)

    ยอดอยู่คนละ collection กับสถานะ จึงเขียนแบบมีเงื่อนไขใน update เดียวไม่ได้: เขียนแล้วตรวจสถานะซ้ำ
    ถ้ามีคนกดเบิกแล้วคั่นกลาง คืนค่าเดิมที่เขาเห็นตอนยืนยัน แล้วแจ้งว่าไม่ได้บันทึก

    ฟอร์มที่เปิดไว้ก่อนการบันทึกของคนอื่นไม่ถูกเขียนทับลงไป ยกเว้นค่าตรงกันอยู่แล้ว (กดซ้ำสองครั้ง)
    """
    if app.reimbursed_at is not None:
        raise flow.FlowError(LOCKED)
    documents = models.CarReservationFinanceDocument._get_collection()
    record = finance.saved_claim(app)
    if finance.version_of(record) != form.version.data and not finance.has_same_values(record, form):
        raise flow.ConcurrentChangeError(STALE)
    previous = documents.find_one({"_id": record.id}) if record else None
    before = finance.history_snapshot(record)
    try:
        record = finance.save_document(app, form, user, record)
    except (me.NotUniqueError, me.errors.SaveConditionError):
        record = finance.saved_claim(app)
        if finance.has_same_values(record, form):
            return record
        raise flow.ConcurrentChangeError(STALE)
    app.reload()
    if app.reimbursed_at is not None:
        # updated_date: แตะเฉพาะฉบับที่การเรียกนี้เขียน
        mine = {"_id": record.id, "updated_date": record.updated_date}
        if previous:
            documents.replace_one(mine, previous)
            raise flow.FlowError(LOCKED)
        # ใบเบิกใบแรกของคำขอ: complete() ผ่านได้เพราะเห็นใบนี้แล้ว การบันทึกนี้จึงมาก่อน เก็บไว้
    record.reload()
    changes = flow.diff_fields(before, finance.history_snapshot(record), finance.HISTORY_LABELS)
    if changes or log_unchanged:
        flow.push_log(
            app,
            "reimbursement_saved",
            user,
            comment="" if changes else flow.NO_CHANGES_COMMENT,
            changes=changes,
        )
    return record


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
