"""ตัวช่วยกลางของ view ที่หยิบชุด (assignment) จาก URL"""

from flask import abort


def get_assignment_or_404(reservation, assignment_id):
    """ชุดของคำขอที่ assignment_id ตรงกัน ไม่มีหรือ id ผิดรูปแบบตอบ 404"""
    assignment = reservation.get_assignment(assignment_id)
    if assignment is None:
        abort(404)
    return assignment
