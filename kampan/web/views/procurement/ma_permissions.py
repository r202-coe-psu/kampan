"""สิทธิ์ของระบบ MA ที่ใช้ร่วมกันทุกหน้า

- ``edit_checker`` / ``can_edit_procurement``: กติกา "ผู้แก้ไข MA ได้" ใช้กับแก้ไข,
  บันทึกจ่ายงวด และเพิ่ม log การแจ้งเตือนเอง (admin ของหน่วยงาน, ผู้สร้าง MA หรือผู้รับผิดชอบรายการย่อยใดก็ได้)
  ส่วนขอต่ออายุ (``can_request_renewal``: ผู้รับผิดชอบรายการย่อยเท่านั้น รวม admin ที่เป็นผู้รับผิดชอบ) และอนุมัติ (``can_approve_renewal``: admin) แยกต่างหาก
- ``visible_procurements``: MA ที่ผู้ใช้มองเห็น (#31) ใช้กับทุกหน้าที่แสดง MA
- ``get_visible_procurement_or_404``: MA ตัวเดียวสำหรับหน้ารายละเอียด / หน้าที่ทำงานกับ MA ตัวเดียว

ทุกฟังก์ชันรับ organization ที่ ACL ตรวจสมาชิกภาพแล้ว (g.organization) ไม่รับจาก input
"""

import datetime
from collections.abc import Callable

from bson import ObjectId
from flask import abort
from flask_login import current_user
from mongoengine.queryset.visitor import Q

from kampan import models
from kampan.models.procurement import procurement_ids_of

# role ที่เห็น MA ทั้งหน่วยงาน (มี role ใดในนี้ก็พอ แม้จะมี staff ด้วย)
WHOLE_ORGANIZATION_ROLES = ("admin", "head", "manager", "supervisor supplier", "director")


def _reference_id(document, field_name):
    value = document._data.get(field_name)
    return getattr(value, "id", value)


def _resolve_user(user):
    if user is None:
        return current_user._get_current_object()
    return user


def get_member(organization, user=None):
    """OrganizationUserRole ที่ active ของผู้ใช้ในหน่วยงานนี้"""
    user = _resolve_user(user)
    if not organization or not getattr(user, "is_authenticated", False):
        return None
    return models.OrganizationUserRole.objects(user=user, organization=organization, status="active").first()


def edit_checker(organization, user=None) -> Callable[[models.Procurement], bool]:
    """คืนฟังก์ชันตรวจว่าแก้ MA ได้ไหม (ค้นหา role/สมาชิกครั้งเดียว ใช้ซ้ำได้ทั้งหน้ารายการ)"""
    user = _resolve_user(user)
    if not organization or not getattr(user, "is_authenticated", False):
        return lambda procurement: False

    if user.has_organization_roles("admin", organization=organization):
        return lambda procurement: True

    member = get_member(organization, user)
    member_id = member.id if member else None

    def _can_edit(procurement) -> bool:
        if _reference_id(procurement, "organization") != organization.id:
            return False
        if _reference_id(procurement, "created_by") == user.id:
            return True
        if member_id is None:
            return False
        return any(member_id in item.get_responsible_ids() for item in procurement.get_items())

    return _can_edit


def can_edit_procurement(procurement, organization, user=None) -> bool:
    return edit_checker(organization, user)(procurement)


def detail_edit_checker(organization, user=None) -> Callable[[models.Procurement], bool]:
    """แก้ข้อมูล MA (หัว / รายการย่อย / ลบรายการย่อย) ได้ไหม: admin ของหน่วยงาน หรือผู้สร้าง MA นั้นเท่านั้น
    (ผู้รับผิดชอบรายการย่อยแก้ข้อมูลไม่ได้ · ตัดสินใจ 2026-12-02) และ MA ต้องยังไม่ถูกอนุมัติไม่ต่ออายุ (disactive)
    ซึ่งล็อกทุกคนรวม admin · บันทึกจ่ายงวด / log แจ้งเตือนยังใช้ ``edit_checker`` (ผู้รับผิดชอบทำได้)"""
    user = _resolve_user(user)
    if not organization or not getattr(user, "is_authenticated", False):
        return lambda procurement: False
    is_admin = user.has_organization_roles("admin", organization=organization)

    def _can_edit_details(procurement) -> bool:
        if procurement.status == "disactive" or _reference_id(procurement, "organization") != organization.id:
            return False
        return is_admin or _reference_id(procurement, "created_by") == user.id

    return _can_edit_details


def can_edit_procurement_details(procurement, organization, user=None) -> bool:
    return detail_edit_checker(organization, user)(procurement)


def is_expired(procurement, today=None) -> bool:
    """MA หมดอายุแล้ว = วันสิ้นสุด (ของรายการย่อยที่หมดก่อน) ผ่านมาแล้ว · ไม่มีวันสิ้นสุด = ยังไม่หมดอายุ"""
    end_date = procurement.get_end_date()
    return bool(end_date and end_date.date() < (today or datetime.date.today()))


def renewal_request_checker(organization, user=None) -> Callable[[models.Procurement], bool]:
    """คืนฟังก์ชันตรวจว่าขอต่ออายุ / ไม่ต่ออายุได้ไหม (ค้นสมาชิกครั้งเดียว ใช้ซ้ำได้ทั้งหน้ารายการ)
    ผู้รับผิดชอบรายการย่อยของ MA นี้เท่านั้นที่ทำได้ (ผู้สร้าง, คนอื่นที่แก้ได้ไม่ใช่ · admin ที่เป็นผู้รับผิดชอบรายการทำได้
    แต่ admin ที่ไม่ได้เป็นผู้รับผิดชอบทำแทนไม่ได้) · "ไม่ต่ออายุ" มีผลทันที ไม่ต้องรอเจ้าหน้าที่พัสดุยืนยัน
    ส่วน "ขอต่ออายุ" รอ admin อนุมัติ · เปลี่ยนระหว่างต่ออายุ <-> ไม่ต่ออายุได้ตราบที่ MA ยังไม่หมดอายุ
    (รอตรวจสอบ / รอต่ออายุ / ไม่ต่ออายุ) ไม่ใช่แบบร่าง / ต่ออายุแล้ว / สัญญาหลักที่แยกสัญญาย่อย (อ้างอิงอย่างเดียว)"""
    member = get_member(organization, user) if organization else None
    if member is None:
        return lambda procurement: False
    today = datetime.date.today()

    def _can_request(procurement) -> bool:
        if procurement.get_renewal_status() not in ("review", "renewal-requested", "disactive") or procurement.is_renewed():
            return False
        if _reference_id(procurement, "organization") != organization.id or procurement.has_child_procurements():
            return False
        if is_expired(procurement, today):
            return False
        return any(member.id in item.get_responsible_ids() for item in procurement.get_items())

    return _can_request


def can_request_renewal(procurement, organization, user=None) -> bool:
    return renewal_request_checker(organization, user)(procurement)


def can_create_procurement(organization, user=None) -> bool:
    """สร้าง MA ใหม่: admin (เจ้าหน้าที่พัสดุ) ของหน่วยงานเท่านั้น (รวม global admin) · ตัดสินใจ 2026-12-02"""
    user = _resolve_user(user)
    if not organization or not getattr(user, "is_authenticated", False):
        return False
    return user.has_organization_roles("admin", organization=organization)


def can_pay_procurement(organization, user=None) -> bool:
    """บันทึก / ยกเลิกการจ่ายงวด: admin (เจ้าหน้าที่พัสดุ) เท่านั้น (ผู้รับผิดชอบ / ผู้สร้างบันทึกจ่ายไม่ได้) · ตัดสินใจ 2026-12-02
    ไม่ผูกกับสถานะ MA: MA ที่ไม่ต่ออายุแล้วยังบันทึกจ่ายงวดที่เหลือได้"""
    return can_create_procurement(organization, user)


def can_approve_renewal(organization, user=None) -> bool:
    """ผู้อนุมัติการต่ออายุ / ไม่ต่ออายุ: admin ของหน่วยงาน (รวม global admin)"""
    user = _resolve_user(user)
    if not organization or not getattr(user, "is_authenticated", False):
        return False
    return user.has_organization_roles("admin", organization=organization)


def renewal_requested_as(procurement, request_value: str) -> bool:
    """MA อยู่ในสถานะ "รอต่ออายุ" และสิ่งที่ผู้รับผิดชอบขอตรงกับ ``request_value`` (renew / stop)
    และไม่ใช่สัญญาหลักที่แยกสัญญาย่อย (อ้างอิงอย่างเดียว) · admin ข้ามขั้นตอนขอไม่ได้"""
    return (
        procurement.status == "renewal-requested"
        and procurement.renewal_request == request_value
        and not procurement.has_child_procurements()
    )


def _sees_whole_organization(user, member) -> bool:
    if "admin" in (user.roles or []):
        return True
    return bool(member and set(member.roles or []) & set(WHOLE_ORGANIZATION_ROLES))


def my_division_filter(organization, user=None):
    """ฝ่ายที่ใช้กับ checkbox "เฉพาะฝ่ายของฉัน" (เฉพาะกลุ่มเห็นทั้งหน่วยงานที่มีฝ่าย) ไม่มีคืน None"""
    user = _resolve_user(user)
    member = get_member(organization, user)
    if not member or not member.division or not _sees_whole_organization(user, member):
        return None
    return member.division


def visible_procurements(organization, user=None, only_my_division: bool = False):
    """queryset ของ MA ที่ผู้ใช้มองเห็น (#31) ใช้กับทุกหน้าที่แสดง MA ทั้งหน้ารายการและหน้ารายละเอียด

    - กลุ่มเห็นทั้งหน่วยงาน (admin, head, manager, supervisor supplier, director และ global admin):
      เห็นทุก MA ถ้า ``only_my_division`` เห็นเฉพาะ MA ที่มีรายการย่อยซึ่งฝ่ายของตัวเองรับผิดชอบ
    - role อื่น: เห็น MA ที่ตัวเองเป็นผู้รับผิดชอบรายการย่อยอย่างน้อย 1 รายการ หรือเป็นผู้สร้าง
      (ผู้แก้ไข MA ได้ต้องมองเห็น MA นั้นเสมอ) ``only_my_division`` ไม่มีผล
    - ไม่ใช่สมาชิกของหน่วยงาน: ไม่เห็นอะไรเลย
    """
    user = _resolve_user(user)
    procurements = models.Procurement.objects(organization=organization)
    if not organization or not getattr(user, "is_authenticated", False):
        return procurements.filter(id__in=[])

    member = get_member(organization, user)
    items = models.ProcurementItem.objects(organization=organization)
    if _sees_whole_organization(user, member):
        if only_my_division and member and member.division:
            return procurements.filter(id__in=procurement_ids_of(items.filter(responsible_divisions=member.division)))
        return procurements

    if not member:
        return procurements.filter(id__in=[])
    responsible_ids = procurement_ids_of(items.filter(responsible_by=member))
    return procurements.filter(Q(id__in=responsible_ids) | Q(created_by=user))


def get_visible_procurement_or_404(procurement_id, organization, user=None) -> models.Procurement:
    """MA ตัวเดียวที่ผู้ใช้มองเห็นในหน่วยงานนี้ ไม่พบ / หน่วยงานอื่น / มองไม่เห็น = 404 (ไม่ใช้ 403 เพราะ ACL แปลงเป็น redirect)"""
    if not organization or not ObjectId.is_valid(str(procurement_id)):
        abort(404)
    procurement = visible_procurements(organization, user).filter(id=procurement_id).first()
    if not procurement:
        abort(404)
    return procurement
