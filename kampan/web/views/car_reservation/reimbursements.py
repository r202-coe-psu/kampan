"""ส่งเบิก: งานทั้งหมดของผู้จัดรถ งานรอเบิกของการเงิน และปุ่มเปลี่ยนสถานะเบิก

อยู่ใต้ /requests เหมือนหน้าคำขอ (path คงที่ของ blueprint นี้ชนะ /requests/<request_id> เสมอ)
"""

from urllib.parse import parse_qsl, urlsplit

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from flask_login import current_user
from flask_mongoengine import Pagination

from kampan import models, utils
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


# หน้าที่ปุ่มพากลับไปได้: {endpoint: query string ที่คงไว้} (whitelist ไม่รับ URL อิสระ)
RETURN_PAGES = {
    "car_reservation.reimbursements.all_jobs": (
        "q", "request_type", "reimbursement", "date_from", "date_to", "page",
    ),
    "car_reservation.reimbursements.index": ("tab", "page"),
}


def back(reservation):
    """กลับหน้ารายการที่กดมา (แท็บ ตัวกรอง และหน้าเดิม) ไม่รู้จักหน้านั้นกลับไปหน้ารายละเอียดของคำขอ

    ใช้ next แค่เทียบ path กับ RETURN_PAGES แล้วสร้าง URL ใหม่เอง จึงพาออกนอกระบบไม่ได้
    """
    target = urlsplit(request.form.get("next", ""))
    for endpoint, keys in RETURN_PAGES.items():
        if not target.netloc and target.path == url_for(endpoint):
            kept = {key: value for key, value in parse_qsl(target.query) if key in keys}
            return redirect(url_for(endpoint, organization_id=g.organization.id, **kept))
    return redirect(
        url_for(
            "car_reservation.requests.detail",
            request_id=reservation.id,
            organization_id=g.organization.id,
        )
    )


def paginate(reservations):
    """หน้าของรายการ เลขหน้าเกิน (เช่นใบสุดท้ายของหน้าเพิ่งถูกกดออกจากรายการ) ได้หน้าสุดท้ายแทน 404"""
    last_page = max(1, -(-reservations.count() // request_views.REQUESTS_PER_PAGE))
    page = min(max(request.args.get("page", default=1, type=int), 1), last_page)
    return Pagination(reservations, page=page, per_page=request_views.REQUESTS_PER_PAGE)


def modal_context():
    """ค่าที่ปุ่มและ modal ส่งเบิก/ยกเลิกการส่งต้องใช้ (โหลดครั้งเดียวต่อหน้า ใช้ได้ทุกแถว)"""
    has_finance = reimbursement.has_finance_officer(g.organization)
    return {
        "send_warnings": lambda app: reimbursement.send_warnings(app, has_finance),
        "cancel_send_form": lambda app: forms.car_reservation.with_id_suffix(
            forms.car_reservation.ReimbursementCancelForm(formdata=None), app.id
        ),
    }


@module.route("/all")
@acl.organization_roles_required(*request_views.ANY_ORGANIZATION_ROLE)
def all_jobs():
    """งานทั้งหมดของ org ที่อนุมัติแล้วหรือเสร็จสิ้น ผู้จัดรถเลือกใบที่ต้องเบิกจากหน้านี้"""
    _, access = viewer()
    if not access.can_manage:
        abort(403)
    filters = request_views.request_filters(request.args)
    filters.status = ""  # หน้านี้กรองด้วยสถานะเบิก ไม่ใช่สถานะคำขอ
    state = request.args.get("reimbursement", "")
    state = state if state in reimbursement.STATE_QUERIES else ""
    pagination = paginate(
        reimbursement.all_jobs(g.organization, state).filter(**filters.query)
    )
    return render_template(
        "/car_reservation/reimbursements/all_jobs.html",
        organization=g.organization,
        reservations=pagination.items,
        pagination=pagination,
        filters=filters,
        state=state,
        states=reimbursement.STATES,
        request_types=models.car_reservations.RESERVATION_TYPES,
        post_form=forms.post_action.PostActionForm(),
        next_url=request.full_path,
        **modal_context(),
    )


@module.route("/reimbursements")
@acl.organization_roles_required(*request_views.ANY_ORGANIZATION_ROLE)
def index():
    """งานรอเบิกของการเงิน: แท็บรอเบิก (ค่าเริ่มต้น) และเบิกแล้ว"""
    _, access = viewer()
    if not access.can_view_queue:
        abort(403)
    done = request.args.get("tab") == "done"
    pagination = paginate(reimbursement.queue(g.organization, done=done))
    return render_template(
        "/car_reservation/reimbursements/index.html",
        organization=g.organization,
        reservations=pagination.items,
        pagination=pagination,
        done=done,
        documents_for=utils.car_reservation_finance.documents_for_reservation,
        post_form=forms.post_action.PostActionForm(),
        next_url=request.full_path,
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
