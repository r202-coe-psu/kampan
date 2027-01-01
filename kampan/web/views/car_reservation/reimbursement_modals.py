"""ค่าของ modal ส่งเบิก/ยกเลิกการส่ง ใช้ร่วมกันในหน้าคำขอทั้งหมดและหน้ารายละเอียดคำขอ"""

from flask import g

from kampan import utils
from kampan.web import forms

reimbursement = utils.car_reservation_reimbursement


def modal_context():
    """ค่าที่ปุ่มและ modal ส่งเบิก/ยกเลิกการส่งต้องใช้ (โหลดครั้งเดียวต่อหน้า ใช้ได้ทุกแถว)"""
    has_finance = reimbursement.has_finance_officer(g.organization)
    return {
        "send_warnings": lambda app: reimbursement.send_warnings(app, has_finance),
        "cancel_send_form": lambda app: forms.car_reservation.with_id_suffix(
            forms.car_reservation.ReimbursementCancelForm(formdata=None), app.id
        ),
    }
