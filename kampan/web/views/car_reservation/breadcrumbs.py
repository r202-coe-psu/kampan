from flask import g, url_for
from flask_login import current_user

from kampan import utils


def reservation_list(reservation):
    """(ชื่อเมนู, endpoint) ของรายการที่คนดูใช้เปิดคำขอนี้

    หน้ารายละเอียดเข้าได้จากหลายเมนู จึงเลือกตามบทบาทของคนดูต่อคำขอ ไม่ใช่หน้าที่เพิ่งกดมา
    ลิงก์จึงเหมือนเดิมหลังรีเฟรชหรือกดอนุมัติ และเป็นเมนูที่คนนั้นเปิดได้เสมอ
    """
    flow = utils.car_reservation_flow
    organization, user = g.organization, current_user._get_current_object()
    inbox = ("คำขอรออนุมัติ", "car_reservation.requests.inbox")
    tasks = ("งานขับรถของฉัน", "car_reservation.tasks.index")
    # พขร. ล้วนไม่มีเมนูคำขอของฉัน
    own = (
        tasks
        if flow.is_driver_only(organization, user)
        else ("คำขอของฉัน", "car_reservation.requests.index")
    )
    if flow.can_act(reservation, user):
        return inbox
    if reservation.creator == user:
        return own
    if flow.has_role(organization, user, "driver") and any(
        assignment.driver == user for assignment in reservation.assignments
    ):
        return tasks
    access = utils.car_reservation_reimbursement.access_for(organization, user)
    if access.can_manage and reservation.status in ("active", "completed"):
        return "คำขอทั้งหมด", "car_reservation.reimbursements.all_jobs"
    if access.can_view_queue and reservation.reimbursement_sent_at:
        return "คำขอรอเบิก", "car_reservation.reimbursements.index"
    if flow.is_approver(organization, user):
        return inbox
    return own


def reservation_crumbs(reservation):
    """breadcrumb ถึงหน้ารายละเอียดของคำขอ: [(รายการ, url), (เรื่อง, url)]"""
    label, endpoint = reservation_list(reservation)
    return [
        (label, url_for(endpoint, organization_id=g.organization.id)),
        (
            reservation.request_reason or reservation.get_request_type_display(),
            url_for(
                "car_reservation.requests.detail",
                request_id=reservation.id,
                organization_id=g.organization.id,
            ),
        ),
    ]
