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


@module.route("/<request_id>/reimbursement/send", methods=["POST"])
@acl.organization_roles_required(*request_views.ANY_ORGANIZATION_ROLE)
def send(request_id):
    user, access = viewer()
    if not access.can_manage:
        abort(403)
    reservation = request_views.get_request_or_404(request_id)
    if not forms.post_action.PostActionForm().validate_on_submit():
        abort(400)
    try:
        reimbursement.send(reservation, user)
    except flow.ConcurrentChangeError as error:
        flash(str(error), "warning")
        return back(reservation)
    except flow.FlowError as error:
        flash(str(error), "error")
        return back(reservation)
    utils.car_reservation_email.notify(reservation, "reimbursement_sent")
    flash("ส่งเบิกเรียบร้อยแล้ว", "success")
    return back(reservation)
