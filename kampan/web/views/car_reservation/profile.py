"""โปรไฟล์ของฉันในระบบจองรถ: ข้อมูลบัญชี บทบาทในหน่วยงาน ลายเซ็น และสรุปคำขอของตัวเอง"""

from flask import Blueprint, g, render_template
from flask_login import current_user

from kampan import models
from kampan.utils import car_reservation_flow as flow
from kampan.web import acl
from kampan.web.views.car_reservation.calendar import ANY_ORGANIZATION_ROLE

module = Blueprint("profile", __name__, url_prefix="/profile")


@module.route("")
@acl.organization_roles_required(*ANY_ORGANIZATION_ROLE)
def index():
    organization = g.organization
    user = current_user._get_current_object()
    # โหลดเฉพาะฟิลด์ที่นับและกฎการเห็นผลใช้ ไม่ dereference ทีละคำขอ
    mine = (
        models.CarReservation.objects(organization=organization, creator=user)
        .only("status", "departure_datetime", "division", "assignments")
        .no_dereference()
    )
    roles = flow.viewer_roles(organization, user)
    counts = {status: 0 for status, _ in models.car_reservations.RESERVATION_STATUS}
    # คำขอที่ยังไม่เห็นความคืบหน้านับรวมเป็นช่อง "รอผล" ไม่นับตามสถานะจริง
    counts["hidden"] = 0
    for reservation in mine:
        if flow.can_see_progress(reservation, user, roles=roles):
            counts[reservation.status] += 1
        else:
            counts["hidden"] += 1
    return render_template(
        "/car_reservation/profile/index.html",
        organization=organization,
        role_items=user.get_organization_role_items(organization),
        division=user.get_current_division(organization),
        total=mine.count(),
        counts=counts,
        status_labels=dict(models.car_reservations.RESERVATION_STATUS),
    )
