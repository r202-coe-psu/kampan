"""งานของพนักงานขับรถ: เห็นเฉพาะงานที่ถูกจัดให้ตัวเอง"""

import datetime
from functools import wraps

from flask import (
    Blueprint,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user
from flask_wtf import FlaskForm

from kampan import models, utils
from kampan.web import forms
from kampan.web.views.car_reservation.assignment_helpers import get_assignment_or_404

module = Blueprint("tasks", __name__, url_prefix="/tasks")

flow = utils.car_reservation_flow

RECENT_COMPLETED_LIMIT = 10


def driver_required(func):
    """เฉพาะสมาชิก role driver ของ org ที่ดูอยู่ (admin ของ org หรือของระบบก็ไม่ผ่าน)"""

    @wraps(func)
    def wrapped(*args, **kwargs):
        organization = getattr(g, "organization", None)
        if (
            not current_user.is_authenticated
            or organization is None
            or getattr(g, "organization_denied", False)
            or not flow.has_role(
                organization, current_user._get_current_object(), "driver"
            )
        ):
            abort(403)
        return func(*args, **kwargs)

    return wrapped


def my_tasks(statuses, closed, limit=None):
    """งาน (DriverJob) ของ พขร. ที่ล็อกอินอยู่ เฉพาะชุดของตัวเอง

    คำขอหนึ่งใบมีได้หลายชุดและหลาย พขร. จึงเลือกทีละชุด (assignment) ไม่ใช่ทีละคำขอ:
    closed=False ได้ชุดของตัวเองที่ยังไม่ปิด (ชุดที่ปิดแล้วไม่ใช่งานค้างแม้คำขอยัง active เพราะอีกคันยังไม่ปิด)
    closed=True ได้ชุดของตัวเองที่ปิดแล้ว

    เงื่อนไขชุดของตัวเองกับสถานะปิด/ยังไม่ปิดอยู่ใน query เดียว ($elemMatch) จึงเรียงจากงานล่าสุดแล้วตัดที่ DB ได้
    (limit = จำนวนคำขอ; พขร. หนึ่งคนมีได้ชุดเดียวต่อคำขอ จึงเท่ากับจำนวนงาน)
    """
    me = current_user._get_current_object()
    reservations = models.CarReservation.objects(
        organization=g.organization,
        status__in=statuses,
        assignments__match={
            "driver": me.to_dbref(),
            "completed_at__ne" if closed else "completed_at": None,
        },
    ).order_by("-departure_datetime")
    if limit is not None:
        reservations = reservations.limit(limit)
    return [
        flow.DriverJob(reservation, assignment)
        for reservation in reservations
        for assignment in reservation.assignments
        if assignment.driver is not None
        and assignment.driver.id == me.id
        and assignment.is_closed == closed
    ]


@module.route("/")
@driver_required
def index():
    active_tasks = sorted(
        my_tasks(["active"], closed=False), key=lambda task: task.departure_datetime
    )
    # ชุดของตัวเองที่ปิดแล้วแต่คำขอยัง active: ถ้าทุกชุดปิดหมดแล้วคือค้างจากการปิดที่ล้มกลางทาง ซ่อมตอนเปิดหน้า
    # (เฉพาะคำขอ active เท่านั้น จึงมีไม่กี่ใบ) ซ่อมก่อนดึงรายการล่าสุด สถานะที่แสดงจะได้เป็นค่าหลังซ่อม
    for task in my_tasks(["active"], closed=True):
        utils.car_reservation_email.settle_stuck_completion(task.reservation)
    completed_tasks = my_tasks(
        ["active", "completed"], closed=True, limit=RECENT_COMPLETED_LIMIT
    )
    return render_template(
        "/car_reservation/tasks/index.html",
        organization=g.organization,
        active_tasks=active_tasks,
        completed_tasks=completed_tasks,
    )


@module.route("/summary")
@driver_required
def summary():
    """สรุปงานของ พขร. เองในเดือนปัจจุบัน (ตั้งแต่วันที่ 1 ถึงตอนนี้)"""
    now = datetime.datetime.now()
    me = current_user._get_current_object()
    mine = next(
        row
        for row in flow.driver_workload(
            g.organization,
            now=now,
            window_start=now,
            window_end=now,
            since=now.replace(day=1, hour=0, minute=0, second=0, microsecond=0),
        )
        if row.driver == me
    )
    return render_template(
        "/car_reservation/tasks/summary.html",
        organization=g.organization,
        month=now,
        mine=mine,
    )


def get_task_or_404(task_id):
    try:
        task = models.CarReservation.objects(
            id=task_id, organization=g.organization
        ).first()
    except Exception:
        task = None
    if task is None:
        abort(404)
    return task


@module.route("/<task_id>/start/<assignment_id>", methods=["POST"])
@driver_required
def start(task_id, assignment_id):
    task = get_task_or_404(task_id)
    assignment = get_assignment_or_404(task, assignment_id)
    if not FlaskForm().validate_on_submit():
        abort(400)
    user = current_user._get_current_object()
    if not flow.can_start(task, user, assignment):
        abort(403)
    flow.start_trip(task, user, assignment)
    flash(f"เริ่มงาน {task.location} แล้ว", "success")
    return redirect(
        url_for("car_reservation.tasks.index", organization_id=g.organization.id)
    )


@module.route("/<task_id>/close/<assignment_id>", methods=["GET", "POST"])
@driver_required
def close(task_id, assignment_id):
    task = get_task_or_404(task_id)
    assignment = get_assignment_or_404(task, assignment_id)
    user = current_user._get_current_object()
    if not flow.can_close(task, user, assignment):
        abort(403)

    form = forms.car_reservation.TripCloseForm()
    if request.method == "GET" and assignment.car is not None:
        # เลขไมล์สูงสุดของรถ (งานอื่นอาจปิดไปก่อน) คนขับแก้ได้ถ้าเลขออกจริงต่ำกว่า
        form.mileage_out.data = assignment.car.last_mileage
    if form.validate_on_submit():
        try:
            completed = flow.close_trip(
                task,
                user,
                assignment,
                mileage_out=form.mileage_out.data,
                mileage_in=form.mileage_in.data,
                expense_case=form.expense_case.data,
                fuel_liters=form.fuel_liters.data,
                cost_baht=form.cost_baht.data,
                client_ip=request.remote_addr,
                photo_in=form.mileage_photo_in.data,
            )
        except flow.MileageError as error:
            form.mileage_in.errors = [*form.mileage_in.errors, str(error)]
        except flow.FlowError as error:
            flash(str(error), "error")
        else:
            if completed:
                # ชุดสุดท้ายที่ปิดเป็นคนปิดคำขอ: แจ้งผู้ขอ (และขอให้ประเมิน) ครั้งเดียว
                utils.car_reservation_email.notify(task, "completed")
            flash("ปิดงานเรียบร้อยแล้ว", "success")
            return redirect(
                url_for(
                    "car_reservation.tasks.index", organization_id=g.organization.id
                )
            )
    return render_template(
        "/car_reservation/tasks/close.html",
        organization=g.organization,
        task=task,
        assignment=assignment,
        form=form,
    )
