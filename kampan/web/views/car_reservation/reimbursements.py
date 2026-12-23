"""ส่งเบิก: งานทั้งหมดของผู้จัดรถ งานรอเบิกของการเงิน และปุ่มเปลี่ยนสถานะเบิก

อยู่ใต้ /requests เหมือนหน้าคำขอ (path คงที่ของ blueprint นี้ชนะ /requests/<request_id> เสมอ)
"""

from flask import Blueprint, abort, flash, g, redirect, url_for
from flask_login import current_user

from kampan import utils
from kampan.web import acl, forms
from kampan.web.views.car_reservation import requests as request_views

module = Blueprint("reimbursements", __name__, url_prefix="/requests")

flow = utils.car_reservation_flow
reimbursement = utils.car_reservation_reimbursement
email = utils.car_reservation_email


def viewer():
    """(ผู้ใช้, สิทธิ์เรื่องเบิกใน org ที่ดูอยู่)"""
    user = current_user._get_current_object()
    return user, reimbursement.access_for(g.organization, user)


def back(reservation):
    return redirect(
        url_for(
            "car_reservation.requests.detail",
            request_id=reservation.id,
            organization_id=g.organization.id,
        )
    )


def change(action):
    """เปลี่ยนสถานะเบิกด้วย action() คืน True เมื่อสำเร็จ ไม่สำเร็จ flash เหตุผลให้"""
    try:
        action()
    except flow.ConcurrentChangeError as error:
        flash(str(error), "warning")
        return False
    except flow.FlowError as error:
        flash(str(error), "error")
        return False
    return True


@module.route("/<request_id>/reimbursement/send", methods=["POST"])
@acl.organization_roles_required(*request_views.ANY_ORGANIZATION_ROLE)
def send(request_id):
    user, access = viewer()
    if not access.can_manage:
        abort(403)
    reservation = request_views.get_request_or_404(request_id)
    if not forms.post_action.PostActionForm().validate_on_submit():
        abort(400)
    if change(lambda: reimbursement.send(reservation, user)):
        email.notify(reservation, "reimbursement_sent")
        flash("ส่งเบิกเรียบร้อยแล้ว", "success")
    return back(reservation)


@module.route("/<request_id>/reimbursement/cancel", methods=["POST"])
@acl.organization_roles_required(*request_views.ANY_ORGANIZATION_ROLE)
def cancel(request_id):
    user, access = viewer()
    if not access.can_manage:
        abort(403)
    reservation = request_views.get_request_or_404(request_id)
    form = forms.car_reservation.ReimbursementCancelForm()
    if not form.validate_on_submit():
        if "csrf_token" in form.errors:
            abort(400)
        flash(f"ยกเลิกการส่งเบิกไม่สำเร็จ: {form.reason.label.text} {form.reason.errors[0]}", "error")
        return back(reservation)
    reason = form.reason.data.strip()
    if change(lambda: reimbursement.cancel_send(reservation, user, reason)):
        email.notify_in_app(reservation, "reimbursement_cancelled", reason=reason)
        flash("ยกเลิกการส่งเบิกแล้ว", "success")
    return back(reservation)


@module.route("/<request_id>/reimbursement/complete", methods=["POST"])
@acl.organization_roles_required(*request_views.ANY_ORGANIZATION_ROLE)
def complete(request_id):
    user, access = viewer()
    if not access.can_view_queue:
        abort(403)
    reservation = request_views.get_request_or_404(request_id)
    if not forms.post_action.PostActionForm().validate_on_submit():
        abort(400)
    if change(lambda: reimbursement.complete(reservation, user)):
        email.notify_in_app(reservation, "reimbursement_completed")
        flash("บันทึกว่าเบิกแล้ว", "success")
    return back(reservation)


@module.route("/<request_id>/reimbursement/reopen", methods=["POST"])
@acl.organization_roles_required(*request_views.ANY_ORGANIZATION_ROLE)
def reopen(request_id):
    user, access = viewer()
    if not access.can_view_queue:
        abort(403)
    reservation = request_views.get_request_or_404(request_id)
    if not forms.post_action.PostActionForm().validate_on_submit():
        abort(400)
    if change(lambda: reimbursement.reopen(reservation, user)):
        flash("แก้กลับเป็นรอเบิกแล้ว", "success")
    return back(reservation)
