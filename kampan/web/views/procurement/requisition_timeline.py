from flask import (
    Blueprint,
    render_template,
    redirect,
    url_for,
    request,
    send_file,
    abort,
    Response,
    current_app,
    g,
)
from io import BytesIO
from PyPDF2 import PdfMerger
from flask_login import login_required, current_user
from flask_mongoengine import Pagination
from kampan.web import acl, feature_flags, forms
from kampan import models, utils
from kampan.utils.hash import hash_mongo_metadata
from kampan.utils.money import MONEY_PLACES_ERROR, has_money_places, money_sum, to_money
from ... import redis_rq
import datetime
import json
import hashlib
from bson.objectid import ObjectId

module = Blueprint("requisition_timeline", __name__, url_prefix="/requisition_timeline")
module.before_request(feature_flags.abort_if_requisition_disabled)

PROGRESS_STATUS_ORDER = [
    "request_created",
    "vendor_contacted",
    "details_specified",
    "order_confirmed",
    "awaiting_delivery",
    "inspection",
    "payment_processed",
    "completed",
]


def get_next_status(progress_list):
    if progress_list == []:
        return "request_created"
    else:
        last_status = progress_list[-1].progress_status
        last_index = PROGRESS_STATUS_ORDER.index(last_status)
        if last_index + 1 < len(PROGRESS_STATUS_ORDER):
            return f"{PROGRESS_STATUS_ORDER[last_index + 1]}"
        else:
            return None


# สําหรับกรอง id ของ requisition สําหรับ progress ล่าสุด
def filtered_requisition_timeline_by_progress(requisition_timeline, progress):
    filtered_timelines = []
    for timeline in requisition_timeline:
        if timeline.progress and len(timeline.progress) > 0:
            latest_status = timeline.progress[-1].progress_status
            if latest_status == progress:
                filtered_timelines.append(timeline)
    return filtered_timelines


# return ตําเเหน่งของ progress_status ใน progress_list
def get_progress_index(progress_list, progress_status):
    if not progress_list:
        return 0
    progress_index = None
    # หา index ของ progress_status ที่กําลังจะเพิ่ม
    order_index = PROGRESS_STATUS_ORDER.index(progress_status)
    # หา index ของ progress_status ที่มีอยู่ใน progress_list
    for i, progress in enumerate(progress_list):
        current_index = PROGRESS_STATUS_ORDER.index(progress.progress_status)
        if current_index >= order_index:
            progress_index = i
            break
    # สําหรับกรณีที่ progress_status ที่จะเพิ่มอยู่ท้ายสุด
    if progress_index is None:
        progress_index = len(progress_list)

    return progress_index


def add_progress_in_order(
    requisition_timeline,
    new_progress_status,
    current_user,
    request,
):
    progress_index = get_progress_index(
        requisition_timeline.progress,
        new_progress_status,
    )
    if progress_index < len(requisition_timeline.progress):
        requisition_timeline.progress = requisition_timeline.progress[:progress_index]

    new_progress = models.Progress(
        progress_status=new_progress_status,
        created_by=current_user._get_current_object(),
        last_ip_address=request.remote_addr,
        user_agent=request.headers.get("User-Agent"),
        timestamp=datetime.datetime.now(),
    )

    # ช็คว่า step ต่อไปเป็น payment_processed ไหม (step ปัจจุบันคือ inspection)
    if new_progress_status == "payment_processed":
        inspection_date_str = request.form.get("inspection_date")
        if inspection_date_str:
            try:
                requisition_timeline.inspection_date = datetime.datetime.strptime(
                    inspection_date_str, "%Y-%m-%d"
                )
            except ValueError:
                pass

    # เช็คว่า step ต่อไปเป็น inspection ไหม (step ปัจจุบันคือ awaiting_delivery)
    if new_progress_status == "inspection":
        delivery_date_str = request.form.get("delivery_date")
        if delivery_date_str:
            try:
                requisition_timeline.delivery_date = datetime.datetime.strptime(
                    delivery_date_str, "%Y-%m-%d"
                )
            except ValueError:
                pass

    requisition_timeline.progress.append(new_progress)

    # อัปเดตข้อมูลอื่นๆ
    requisition_timeline.last_updated_by = current_user._get_current_object()
    requisition_timeline.updated_date = datetime.datetime.now()

    requisition_timeline.save()

    return requisition_timeline


def generate_requisition_items(requisition_timeline):
    """For each RequisitionItem, ensure `quantity` RequisitionTimelineItem docs exist.
    Returns dict: { str(item._id) -> [RequisitionTimelineItem, ...] }
    """
    items_by_type = {}
    requisition = requisition_timeline.requisition

    for req_item in requisition.items:
        item_id = req_item._id
        existing = list(
            models.RequisitionTimelineItem.objects(
                requisition_timeline=requisition_timeline,
                requisition_item_id=item_id,
            ).order_by("created_date")
        )

        # Create missing items up to the quantity only if none exist yet
        if not existing:
            while len(existing) < req_item.quantity:
                new_item = models.RequisitionTimelineItem(
                    organization=requisition_timeline.organization,
                    requisition_timeline=requisition_timeline,
                    requisition=requisition,
                    requisition_item_id=item_id,
                    requisition_item=req_item.product_name,
                    running_number=len(existing) + 1,
                    insurance_start_date="",
                    seller="",
                    insurance_end_date="",
                    serial_number="",
                    requisition_item_code="",
                    location="",
                    created_by=requisition_timeline.created_by,
                )
                new_item.save()
                existing.append(new_item)

        items_by_type[str(item_id)] = existing

    return items_by_type


@module.route("", methods=["GET", "POST"])
@login_required
def index():
    page = request.args.get("page", default=1, type=int)
    per_page = request.args.get("per_page", default=10, type=int)
    progress = request.args.get("progress", default=None, type=str)
    requisition_code = request.args.get("requisition_code", default=None, type=str)
    form = forms.requisition_timeline.RequisitionTimelineFilterForm(request.args)
    inspection_form = forms.requisition_timeline.RequisitionInspectionForm()
    delivery_form = forms.requisition_timeline.RequisitionDeliveryForm()

    # query zone
    progress_choices = models.requisition_timeline.PROGRESS_STATUS_CHOICES
    organization = g.organization
    org_user_role = models.OrganizationUserRole.objects(
        user=current_user._get_current_object(),
        organization=organization,
        status="active",
    ).first()
    # query เเรกของ requisition timeline
    requisition_timeline = models.RequisitionTimeline.objects(
        organization=organization
    ).order_by("-updated_date")
    is_admin = current_user.has_organization_roles("admin")

    if progress:
        # กรองโดยตรวจสอบ progress ล่าสุด
        filtered_timelines = [
            rt.id
            for rt in filtered_requisition_timeline_by_progress(
                requisition_timeline, progress
            )
        ]
        # สร้าง query ใหม่จาก IDs ที่กรองแล้ว
        requisition_timeline = models.RequisitionTimeline.objects(
            id__in=filtered_timelines
        ).order_by("-updated_date")

    if requisition_code:
        # ดึง requisitions ที่มี requisition_code ตรงกับเงื่อนไข
        requisitions = models.Requisition.objects(
            requisition_code__icontains=requisition_code
        ).only("id")
        # กรอง requisition_timeline โดยใช้ requisition IDs
        requisition_ids = [req.id for req in requisitions]
        requisition_timeline = requisition_timeline.filter(
            requisition__in=requisition_ids
        )

    # เช็คสิทธิ์ถ้าไม่ใช่ admin ให้กรองเฉพาะรายการของผู้ใช้คนนั้น
    if not is_admin:
        requisition_timeline = requisition_timeline.filter(purchaser=org_user_role)

    paginated_requisition_timeline = Pagination(
        requisition_timeline,
        page=page,
        per_page=per_page,
    )

    page_requisition_ids = [
        item.requisition.id
        for item in paginated_requisition_timeline.items
        if item.requisition
    ]
    page_reservations = models.Reservation.objects(requisition__in=page_requisition_ids)
    reservations_map = {}
    for res in page_reservations:
        key = str(res.requisition.id)
        reservations_map.setdefault(key, []).append(res)

    return render_template(
        "/procurement/requisitions/requisition_timeline.html",
        paginated_requisition_timeline=paginated_requisition_timeline,
        requisition_timeline_list=requisition_timeline,
        organization=organization,
        form=form,
        progress_choices=progress_choices,
        is_admin=is_admin,
        PROGRESS_STATUS_ORDER=PROGRESS_STATUS_ORDER,
        reservations_map=reservations_map,
        inspection_form=inspection_form,
        delivery_form=delivery_form,
    )


@module.route("/<requisition_timeline_id>/add_progress", methods=["GET", "POST"])
@acl.organization_roles_required("admin")
def add_progress(requisition_timeline_id):
    organization_id = request.args.get("organization_id")
    organization = models.Organization.objects(
        id=organization_id, status="active"
    ).first()

    requisition_timeline = models.RequisitionTimeline.objects.get(
        id=requisition_timeline_id, organization=organization
    )
    new_progress_status = request.form.get("progress")

    if new_progress_status:
        add_progress_in_order(
            requisition_timeline,
            new_progress_status,
            current_user,
            request,
        )
        requisition_timeline_logs = models.RequisitionTimelineLogs(
            organization=organization,
            requisition_timeline=requisition_timeline,
            metadata=requisition_timeline.to_mongo().to_dict(),
            hashed_metadata=hash_mongo_metadata(requisition_timeline),
            progress_status=new_progress_status,
            created_by=current_user._get_current_object(),
            last_ip_address=request.remote_addr,
            user_agent=request.headers.get("User-Agent"),
        )
        requisition_timeline_logs.save()

    return redirect(
        url_for(
            "procurement.requisition_timeline.index",
            organization_id=organization.id,
        )
    )


@module.route("/<requisition_timeline_id>/cancel", methods=["GET", "POST"])
@acl.organization_roles_required("admin")
def cancel(requisition_timeline_id):
    form = forms.requisition_timeline.RequisitionCancelForm()
    organization_id = request.args.get("organization_id")
    organization = models.Organization.objects(
        id=organization_id, status="active"
    ).first()
    requisition_timeline = models.RequisitionTimeline.objects.get(
        id=requisition_timeline_id, organization=organization
    )
    note = form.note.data
    if not note:
        return redirect(
            url_for(
                "procurement.requisition_timeline.index",
                organization_id=organization.id,
            )
        )
    # บันทึกเหตุผลการยกเลิกs
    requisition_timeline.note = note
    requisition_timeline.status = "cancelled"
    requisition_timeline.save()

    requisition = models.Requisition.objects(
        id=requisition_timeline.requisition.id
    ).first()

    if requisition:
        requisition.status = "cancelled"
        requisition.save()
    job = redis_rq.redis_queue.queue.enqueue(
        utils.send_cancellation_email_to_relevant.send_cancellation_email_to_relevant,
        args=(
            requisition,
            requisition_timeline,
            current_user._get_current_object(),
            current_app.config,
        ),
        timeout=600,
        job_timeout=600,
    )
    if job:
        print("=====> Cancellation email job submitted", job.get_id())

    return redirect(
        url_for(
            "procurement.requisition_timeline.index",
            organization_id=organization.id,
        )
    )


@module.route("/<requisition_timeline_id>/billing_modal", methods=["GET", "POST"])
@acl.organization_roles_required(
    "admin", "manager", "staff", "head", "endorser", "supervisor supplier"
)
def billing_modal(requisition_timeline_id):
    def _to_object_id(value):
        if value is None:
            return None
        if isinstance(value, ObjectId):
            return value
        try:
            return ObjectId(str(value))
        except Exception:
            return value

    def _normalize_saved_allocations(allocations):
        normalized = []
        for alloc in allocations or []:
            alloc_id = getattr(alloc, "item_id", None)
            if alloc_id is None and isinstance(alloc, dict):
                alloc_id = alloc.get("item_id")
            # Backward compatibility for previously saved rows.
            if alloc_id is None:
                alloc_id = getattr(alloc, "_id", None)
            if alloc_id is None and isinstance(alloc, dict):
                alloc_id = alloc.get("_id")

            source_allocations = getattr(alloc, "allocations", None)
            if source_allocations is None and isinstance(alloc, dict):
                source_allocations = alloc.get("allocations", [])

            normalized_allocations = []
            for source in source_allocations or []:
                reservation_id = getattr(source, "reservation_id", None)
                if reservation_id is None and isinstance(source, dict):
                    reservation_id = source.get("reservation_id")

                amount = getattr(source, "amount", None)
                if amount is None and isinstance(source, dict):
                    amount = source.get("amount")

                item_amount = getattr(source, "item_amount", None)
                if item_amount is None and isinstance(source, dict):
                    item_amount = source.get("item_amount")

                normalized_allocations.append(
                    {
                        "reservation_id": _to_object_id(reservation_id),
                        "amount": to_money(amount),
                        "item_amount": int(item_amount or 0),
                    }
                )

            normalized.append(
                (
                    str(alloc_id) if alloc_id is not None else "",
                    normalized_allocations,
                )
            )

        return normalized

    organization_id = request.args.get("organization_id")
    organization = models.Organization.objects(
        id=organization_id, status="active"
    ).first()
    requisition_timeline = models.RequisitionTimeline.objects.get(
        id=requisition_timeline_id, organization=organization
    )

    is_admin = current_user.has_organization_roles("admin")
    is_manager = current_user.has_organization_roles("manager")
    is_head = current_user.has_organization_roles("head")
    is_owner = (
        requisition_timeline.requisition.purchaser
        and requisition_timeline.requisition.purchaser.user
        and requisition_timeline.requisition.purchaser.user.id == current_user.id
    )

    is_same_division = False
    if is_head:
        org_user_role = models.OrganizationUserRole.objects(
            user=current_user._get_current_object(),
            organization=organization,
            status="active",
        ).first()
        purchaser = requisition_timeline.requisition.purchaser
        if (
            org_user_role
            and org_user_role.division
            and purchaser
            and purchaser.division
        ):
            if purchaser.division.id == org_user_role.division.id:
                is_same_division = True

    if not (is_admin or is_manager or is_owner or is_same_division):
        from flask import abort

        abort(403)

    reservations = list(
        models.Reservation.objects(requisition=requisition_timeline.requisition)
    )
    reservation_map = {str(reservation.id): reservation for reservation in reservations}
    reservation_payloads = []
    for reservation in reservations:
        reservation_payloads.append(
            {
                "id": str(reservation.id),
                "mas_code": reservation.mas.mas_code if reservation.mas else "-",
                "mas_name": reservation.mas.description if reservation.mas else "-",
                "reserved_amount": to_money(reservation.amount),
                "used_amount": to_money(
                    (requisition_timeline.fund_usage_amounts or {}).get(
                        str(reservation.id), 0
                    )
                ),
            }
        )

    form = forms.requisition_timeline.BillingForm(
        request.form if request.method == "POST" else None
    )

    if request.method == "GET":
        item_source_map = {}
        if requisition_timeline.fund_allocations:
            for alloc_id, alloc_sources in _normalize_saved_allocations(
                requisition_timeline.fund_allocations
            ):
                if alloc_id:
                    item_source_map[alloc_id] = alloc_sources

        for item in requisition_timeline.requisition.items:
            item_id = str(item._id)
            sources = item_source_map.get(item_id, [])

            # Find the saved single source info (if any)
            is_multi = False
            if requisition_timeline.fund_allocations:
                for alloc in requisition_timeline.fund_allocations:
                    if (
                        str(getattr(alloc, "item_id", getattr(alloc, "_id", None)))
                        == item_id
                    ):
                        is_multi = getattr(alloc, "multi_source", False)
                        break

            single_amount = 0
            single_qty = 0
            source_id = ""
            if not is_multi and sources:
                source_id = str(sources[0].get("reservation_id", ""))
                single_amount = sources[0].get("amount", 0)
                single_qty = sources[0].get("item_amount", 0)

            form.items.append_entry(
                {
                    "item_id": item_id,
                    "is_multi_source": is_multi,
                    "source_id": source_id,
                    "single_amount": single_amount,
                    "single_qty": single_qty,
                }
            )
            item_form = form.items[-1]
            for reservation in reservations:
                found_source = next(
                    (
                        s
                        for s in sources
                        if str(s["reservation_id"]) == str(reservation.id)
                    ),
                    None,
                )
                item_form.multi_sources.append_entry(
                    {
                        "reservation_id": str(reservation.id),
                        "is_selected": bool(found_source),
                        "amount": found_source["amount"] if found_source else 0,
                        "item_amount": (
                            found_source["item_amount"] if found_source else 0
                        ),
                    }
                )

    target_idx = PROGRESS_STATUS_ORDER.index("order_confirmed")
    last_idx = (
        PROGRESS_STATUS_ORDER.index(requisition_timeline.progress[-1].progress_status)
        if requisition_timeline.progress
        else -1
    )
    is_readonly = (last_idx != target_idx) or (not is_admin)

    def _render_page(errors=None):
        item_source_map = {}
        if requisition_timeline.fund_allocations:
            for alloc_id, alloc_sources in _normalize_saved_allocations(
                requisition_timeline.fund_allocations
            ):
                if alloc_id:
                    item_source_map[alloc_id] = alloc_sources

        # Generate JSON payloads for JavaScript to avoid Jinja/formatter issues
        reservation_limits_dict = {}
        for reservation in reservations:
            # ส่งเป็นข้อความทศนิยม 2 ตำแหน่ง ไม่ใช้ float เพื่อไม่ให้เงินคลาดเคลื่อน
            reservation_limits_dict[str(reservation.id)] = str(
                to_money(reservation.amount)
            )
        reservation_limits_json = json.dumps(reservation_limits_dict)

        item_quantity_limits_dict = {}
        for item in requisition_timeline.requisition.items:
            item_quantity_limits_dict[str(item._id)] = int(item.quantity or 0)
        item_quantity_limits_json = json.dumps(item_quantity_limits_dict)

        return render_template(
            "procurement/requisitions/billing.html",
            item=requisition_timeline,
            organization=organization,
            form=form,
            reservations=reservation_payloads,
            reservation_limits_json=reservation_limits_json,
            item_quantity_limits_json=item_quantity_limits_json,
            total_reserved=money_sum(reservation.amount for reservation in reservations),
            total_used=money_sum(
                (requisition_timeline.fund_usage_amounts or {}).get(str(reservation.id))
                for reservation in reservations
            ),
            item_source_map=item_source_map,
            errors=errors or [],
            selected_purchase_method=requisition_timeline.purchase_method or "",
            readonly=is_readonly,
        )

    if request.method == "GET":
        form.purchase_method.data = requisition_timeline.purchase_method or ""
        form.quotation_winner.data = requisition_timeline.quotation_winner or ""
        return _render_page()

    if is_readonly:
        return _render_page()
    errors = []
    purchase_method = form.purchase_method.data
    quotation_winner = (form.quotation_winner.data or "").strip()
    usage_amounts = {}
    item_allocations = []
    total_amount = to_money(0)

    if not purchase_method:
        errors.append("กรุณาเลือกวิธีการจัดซื้อ")

    for item_form in form.items:
        item_id = item_form.item_id.data
        item = next(
            (
                i
                for i in requisition_timeline.requisition.items
                if str(i._id) == item_id
            ),
            None,
        )
        if not item:
            continue

        item_reserved_qty = int(item.quantity or 0)
        is_multi_source = item_form.is_multi_source.data
        allocations = []
        item_total = to_money(0)
        item_qty_total = 0

        if is_multi_source:
            selected_sources = [
                s for s in item_form.multi_sources if s.is_selected.data
            ]
            if not selected_sources:
                errors.append(
                    f"กรุณาเลือกแหล่งเงินอย่างน้อย 1 รายการสำหรับ {item.product_name}"
                )
            for source_form in selected_sources:
                source_id = source_form.reservation_id.data
                reservation = reservation_map.get(source_id)
                amount = source_form.amount.data or 0
                item_amount = source_form.item_amount.data or 0

                if amount <= 0:
                    errors.append(
                        f"กรุณากรอกจำนวนเงินของแหล่งเงินที่เลือกสำหรับ {item.product_name}"
                    )
                    continue
                if not has_money_places(amount):
                    errors.append(f"{MONEY_PLACES_ERROR} ({item.product_name})")
                    continue
                amount = to_money(amount)
                if not reservation:
                    errors.append(
                        f"ไม่พบข้อมูลแหล่งเงินที่เลือกสำหรับ {item.product_name}"
                    )
                    continue
                reserved_money = to_money(reservation.amount)
                if amount > reserved_money:
                    errors.append(
                        f"จำนวนเงินของ {item.product_name} ต้องไม่เกินยอดจองของแหล่งเงิน ({reservation.mas.mas_code if reservation.mas else source_id})"
                    )
                    continue
                if item_amount < 0:
                    errors.append(
                        f"กรุณากรอกจำนวนสิ่งของของแหล่งเงินที่เลือกสำหรับ {item.product_name}"
                    )
                    continue
                if item_amount > item_reserved_qty:
                    errors.append(
                        f"จำนวนสิ่งของของ {item.product_name} ต้องไม่เกินจำนวนที่จองไว้ ({item_reserved_qty})"
                    )
                    continue
                allocations.append(
                    models.FundAllocationSource(
                        reservation_id=ObjectId(source_id),
                        amount=amount,
                        item_amount=int(item_amount),
                    )
                )
                usage_amounts[source_id] = (
                    usage_amounts.get(source_id, to_money(0)) + amount
                )
                item_total += amount
                item_qty_total += int(item_amount)
        else:
            source_id = item_form.source_id.data
            reservation = reservation_map.get(source_id) if source_id else None
            amount = item_form.single_amount.data or 0
            item_amount = item_form.single_qty.data or 0

            if not source_id:
                errors.append(f"กรุณาเลือกแหล่งเงินสำหรับ {item.product_name}")
            else:
                if amount <= 0:
                    errors.append(
                        f"กรุณากรอกจำนวนเงินที่ใช้จริงของ {item.product_name}"
                    )
                elif not has_money_places(amount):
                    errors.append(f"{MONEY_PLACES_ERROR} ({item.product_name})")
                else:
                    amount = to_money(amount)
                    if not reservation:
                        errors.append(
                            f"ไม่พบข้อมูลแหล่งเงินที่เลือกสำหรับ {item.product_name}"
                        )
                        continue
                    reserved_money = to_money(reservation.amount)
                    if amount > reserved_money:
                        errors.append(
                            f"จำนวนเงินของ {item.product_name} ต้องไม่เกินยอดจองของแหล่งเงิน ({reservation.mas.mas_code if reservation.mas else source_id})"
                        )
                        continue
                    if item_amount < 0:
                        errors.append(
                            f"กรุณากรอกจำนวนสิ่งของสำหรับ {item.product_name}"
                        )
                    if item_amount > item_reserved_qty:
                        errors.append(
                            f"จำนวนสิ่งของของ {item.product_name} ต้องไม่เกินจำนวนที่จองไว้ ({item_reserved_qty})"
                        )
                    allocations.append(
                        models.FundAllocationSource(
                            reservation_id=ObjectId(source_id),
                            amount=amount,
                            item_amount=int(item_amount) if item_amount >= 0 else 0,
                        )
                    )
                    usage_amounts[source_id] = (
                        usage_amounts.get(source_id, to_money(0)) + amount
                    )
                    item_total += amount
                    item_qty_total += int(item_amount) if item_amount >= 0 else 0

        item_allocations.append(
            models.FundAllocation(
                item_id=item._id,
                multi_source=is_multi_source,
                allocations=allocations,
                account_code=request.form.get(
                    f"item-{item_id}-account_code", ""
                ).strip(),
                item_total=item_total,
            )
        )
        total_amount += item_total

    if errors:
        form.purchase_method.data = purchase_method
        form.quotation_winner.data = quotation_winner
        return _render_page(errors=errors)

    for reservation_id, used_amount in usage_amounts.items():
        reservation = reservation_map.get(reservation_id)
        if not reservation:
            continue
        reserved_money = to_money(reservation.amount)
        if used_amount > reserved_money:
            errors.append(
                f"ยอดใช้จริงรวมของแหล่งเงิน ({reservation.mas.mas_code if reservation.mas else reservation_id}) ต้องไม่เกินยอดจอง"
            )

    if errors:
        form.purchase_method.data = purchase_method
        form.quotation_winner.data = quotation_winner
        return _render_page(errors=errors)

    for reservation_id, actual in usage_amounts.items():
        res = reservation_map.get(reservation_id)
        if not res:
            continue
        unused = to_money(res.amount) - actual
        res.actual_amount = actual
        res.reservation_status = "finished"
        res.save()
        if res.mas:
            new_remaining = to_money(res.mas.remaining_amount) - actual
            models.MAS.objects(id=res.mas.id).update_one(
                set__remaining_amount=max(to_money(0), new_remaining),
                set__reservable_amount=to_money(res.mas.reservable_amount) + unused,
            )

            for fund_item in requisition_timeline.requisition.fund:
                if fund_item.mas and str(fund_item.mas.id) == str(res.mas.id):
                    fund_item.reservation = res
                    fund_item.amount = actual

    requisition_timeline.requisition.save()
    requisition_timeline.purchase_method = purchase_method
    requisition_timeline.quotation_winner = (
        quotation_winner or requisition_timeline.quotation_winner
    )
    requisition_timeline.fund_usage_amounts = usage_amounts
    requisition_timeline.fund_allocations = item_allocations
    requisition_timeline.payment_amount = total_amount
    add_progress_in_order(
        requisition_timeline, "awaiting_delivery", current_user, request
    )
    requisition_timeline.save()

    return redirect(
        url_for(
            "procurement.requisition_timeline.index", organization_id=organization.id
        )
    )


@module.route("/<requisition_timeline_id>/completed_submit", methods=["GET", "POST"])
@acl.organization_roles_required(
    "admin", "manager", "staff", "head", "endorser", "supervisor supplier"
)
def completed_submit(requisition_timeline_id):
    organization_id = request.args.get("organization_id")
    organization = models.Organization.objects(
        id=organization_id, status="active"
    ).first()

    requisition_timeline = models.RequisitionTimeline.objects.get(
        id=requisition_timeline_id, organization=organization
    )

    is_admin = current_user.has_organization_roles("admin")
    is_manager = current_user.has_organization_roles("manager")
    is_head = current_user.has_organization_roles("head")
    is_owner = (
        requisition_timeline.requisition.purchaser
        and requisition_timeline.requisition.purchaser.user
        and requisition_timeline.requisition.purchaser.user.id == current_user.id
    )

    is_same_division = False
    if is_head:
        org_user_role = models.OrganizationUserRole.objects(
            user=current_user._get_current_object(),
            organization=organization,
            status="active",
        ).first()
        purchaser = requisition_timeline.requisition.purchaser
        if (
            org_user_role
            and org_user_role.division
            and purchaser
            and purchaser.division
        ):
            if purchaser.division.id == org_user_role.division.id:
                is_same_division = True

    if not (is_admin or is_manager or is_owner or is_same_division):
        from flask import abort

        abort(403)

    responder_user_choices = []
    seen_user_ids = set()
    for member in organization.get_organization_users():
        user = getattr(member, "user", None)
        if not user:
            continue
        user_id = str(user.id)
        if user_id in seen_user_ids:
            continue
        seen_user_ids.add(user_id)
        responder_user_choices.append((user_id, member.display_user_fullname()))

    form = forms.requisition_timeline.CompletedForm()
    is_view_only = (requisition_timeline.status == "completed")
    if request.args.get("edit") == "true":
        is_view_only = False
    items_by_type = generate_requisition_items(requisition_timeline)

    def _parse_date(value):
        if not value:
            return None
        if isinstance(value, datetime.date):
            return value
        try:
            return datetime.datetime.strptime(str(value), "%Y-%m-%d").date()
        except Exception:
            return None

    shared_forms_by_type = {}
    row_forms_by_type = {}
    for item_id, timeline_items in items_by_type.items():
        shared_form = forms.requisition_timeline.RequisitionTimelineItemSharedForm(
            prefix=f"shared_{item_id}"
        )
        if timeline_items:
            shared_form.seller.data = timeline_items[0].seller
            start_date = _parse_date(timeline_items[0].insurance_start_date)
            end_date = _parse_date(timeline_items[0].insurance_end_date)
            shared_form.insurance_start_date.data = start_date
            shared_form.insurance_end_date.data = end_date
            shared_form.insurance_duration.data = timeline_items[
                0
            ].get_format_insurance_duration()
        else:
            shared_form.insurance_duration.data = "-"
        shared_forms_by_type[item_id] = shared_form

        row_forms = []
        for idx, ti in enumerate(timeline_items):
            row_form = forms.requisition_timeline.RequisitionTimelineItemForm(
                prefix=f"row_{item_id}_{idx}"
            )
            row_form.responder_user.choices = responder_user_choices
            row_form.responder_user.data = (
                str(ti.responder_user.id) if ti.responder_user else ""
            )
            row_form.serial_number.data = ti.serial_number
            row_form.requisition_item_code.data = ti.requisition_item_code
            row_form.location.data = ti.location
            row_forms.append(row_form)
        row_forms_by_type[item_id] = row_forms

    if request.method == "GET":
        years = []
        mas_codes = []
        for fund in requisition_timeline.requisition.fund:
            if fund.mas:
                if fund.mas.year:
                    y = str(fund.mas.year).strip()
                    if y not in years:
                        years.append(y)
                if fund.mas.mas_code:
                    code = fund.mas.mas_code.strip()
                    if code not in mas_codes:
                        mas_codes.append(code)
        form.year.data = ", ".join(years) if years else "-"
        form.mas_code.data = ", ".join(mas_codes) if mas_codes else "-"

        form.requisition_creator.data = (
            requisition_timeline.requisition.created_by.get_resources_fullname_th()
            if requisition_timeline.requisition.created_by
            else "-"
        )
        form.product_name.data = (
            requisition_timeline.requisition.items[0].product_name
            if requisition_timeline.requisition.items
            else "-"
        )

        form.delivered_date.data = requisition_timeline.delivery_date
        form.inspection_date.data = requisition_timeline.inspection_date
        if requisition_timeline.completed_progress_detail:
            form.payment_number.data = requisition_timeline.completed_progress_detail.payment_number
        else:
            form.payment_number.data = ""
        form.total_amount.data = to_money(requisition_timeline.payment_amount)

        payment_processed_p = requisition_timeline.find_progress("payment_processed")
        if payment_processed_p:
            form.paid_date.data = (
                payment_processed_p.created_date.date()
                if isinstance(payment_processed_p.created_date, datetime.datetime)
                else payment_processed_p.created_date
            )
        else:
            order_confirmed_p = requisition_timeline.find_progress("order_confirmed")
            form.paid_date.data = (
                order_confirmed_p.created_date.date()
                if order_confirmed_p
                and isinstance(order_confirmed_p.created_date, datetime.datetime)
                else (order_confirmed_p.created_date if order_confirmed_p else None)
            )

        account_codes = []
        for alloc in requisition_timeline.fund_allocations:
            if alloc.account_code:
                code = alloc.account_code.strip()
                if code not in account_codes:
                    account_codes.append(code)
        form.account_code.data = ", ".join(account_codes) if account_codes else "-"

        if requisition_timeline.completed_progress_detail:
            cpd = requisition_timeline.completed_progress_detail
            form.contract_number.data = cpd.contract_number
            form.delivery_period.data = cpd.delivery_period
            form.delivery_due_date.data = cpd.delivery_due_date
            form.receipt_number.data = cpd.receipt_number

        return render_template(
            "/procurement/requisitions/completed_submit.html",
            item=requisition_timeline,
            organization=organization,
            form=form,
            readonly=is_view_only,
            items_by_type=items_by_type,
            responder_user_choices=responder_user_choices,
            shared_forms_by_type=shared_forms_by_type,
            row_forms_by_type=row_forms_by_type,
        )

    if request.method == "POST":
        for item_id, timeline_items in items_by_type.items():
            shared_form = shared_forms_by_type[item_id]
            insurance_start = request.form.get(
                shared_form.insurance_start_date.name, ""
            )
            seller = request.form.get(shared_form.seller.name, "")
            insurance_end = request.form.get(shared_form.insurance_end_date.name, "")

            for idx, ti in enumerate(timeline_items):
                row_form = row_forms_by_type[item_id][idx]
                ti.insurance_start_date = insurance_start
                ti.seller = seller
                ti.insurance_end_date = insurance_end
                responder_user_id = request.form.get(row_form.responder_user.name, "")
                ti.responder_user = (
                    models.User.objects(id=responder_user_id).first()
                    if responder_user_id
                    else None
                )
                ti.serial_number = request.form.get(row_form.serial_number.name, "")
                ti.requisition_item_code = request.form.get(
                    row_form.requisition_item_code.name, ""
                )
                ti.location = request.form.get(row_form.location.name, "")
                ti.save()

        cpd = models.CompletedProgressDetail()
        cpd.contract_number = request.form.get("contract_number", "")
        cpd.receipt_number = request.form.get("receipt_number", "")
        cpd.payment_number = request.form.get("payment_number", "")

        delivery_period_str = request.form.get("delivery_period", "")
        if delivery_period_str:
            try:
                cpd.delivery_period = int(delivery_period_str)
            except ValueError:
                cpd.delivery_period = None
        else:
            cpd.delivery_period = None

        delivery_due_date_str = request.form.get("delivery_due_date", "")
        if delivery_due_date_str:
            try:
                cpd.delivery_due_date = datetime.datetime.strptime(
                    delivery_due_date_str, "%Y-%m-%d"
                ).date()
            except ValueError:
                cpd.delivery_due_date = None
        else:
            cpd.delivery_due_date = None

        if requisition_timeline.completed_progress_detail:
            old_cpd = requisition_timeline.completed_progress_detail
            cpd.seller_name = old_cpd.seller_name
            cpd.money_type = old_cpd.money_type
            cpd.purchase_method = old_cpd.purchase_method
            cpd.start_warranty_date = old_cpd.start_warranty_date
            cpd.end_warranty_date = old_cpd.end_warranty_date
            cpd.warranty_period = old_cpd.warranty_period
            cpd.product_number = old_cpd.product_number
            cpd.asset_code = old_cpd.asset_code
            cpd.usage_location = old_cpd.usage_location
            cpd.account_code = old_cpd.account_code
            cpd.requisition_creator = old_cpd.requisition_creator
            cpd.invoice_number = old_cpd.invoice_number

        requisition_timeline.completed_progress_detail = cpd

        # Determine the action
        action = request.args.get("action") or request.form.get("action")

        if action == "add_item":
            requisition_timeline.save()
            req_item_id = request.args.get("requisition_item_id") or request.form.get(
                "requisition_item_id"
            )
            if req_item_id:
                req_item_name = ""
                for req_item in requisition_timeline.requisition.items:
                    if str(req_item._id) == str(req_item_id):
                        req_item_name = req_item.product_name
                        break

                existing_count = models.RequisitionTimelineItem.objects(
                    requisition_timeline=requisition_timeline,
                    requisition_item_id=req_item_id,
                ).count()

                new_item = models.RequisitionTimelineItem(
                    organization=requisition_timeline.organization,
                    requisition_timeline=requisition_timeline,
                    requisition=requisition_timeline.requisition,
                    requisition_item_id=req_item_id,
                    requisition_item=req_item_name,
                    running_number=existing_count + 1,
                    insurance_start_date="",
                    seller="",
                    insurance_end_date="",
                    serial_number="",
                    requisition_item_code="",
                    location="",
                    created_by=current_user._get_current_object(),
                )
                new_item.save()

            return redirect(
                url_for(
                    "procurement.requisition_timeline.completed_submit",
                    requisition_timeline_id=requisition_timeline.id,
                    organization_id=organization.id,
                )
            )

        if action == "delete_item":
            requisition_timeline.save()
            ti_id = request.args.get("timeline_item_id") or request.form.get(
                "timeline_item_id"
            )
            if ti_id:
                ti_to_delete = models.RequisitionTimelineItem.objects(
                    id=ti_id,
                    requisition_timeline=requisition_timeline,
                ).first()
                if ti_to_delete:
                    req_item_id = ti_to_delete.requisition_item_id
                    ti_to_delete.delete()

                    # Re-number remaining items
                    remaining = models.RequisitionTimelineItem.objects(
                        requisition_timeline=requisition_timeline,
                        requisition_item_id=req_item_id,
                    ).order_by("created_date")
                    for r_idx, r_item in enumerate(remaining):
                        r_item.running_number = r_idx + 1
                        r_item.save()

            return redirect(
                url_for(
                    "procurement.requisition_timeline.completed_submit",
                    requisition_timeline_id=requisition_timeline.id,
                    organization_id=organization.id,
                )
            )

        if is_view_only:
            requisition_timeline.save()
            requisition = models.Requisition.objects(
                id=requisition_timeline.requisition.id
            ).first()
            if requisition:
                new_payment = request.form.get("payment_number")
                if new_payment is not None:
                    if not requisition_timeline.completed_progress_detail:
                        requisition_timeline.completed_progress_detail = models.CompletedProgressDetail()
                    requisition_timeline.completed_progress_detail.payment_number = new_payment
                    requisition_timeline.save()

            paid_date_str = request.form.get("paid_date")
            if paid_date_str:
                try:
                    paid_date_val = datetime.datetime.strptime(
                        paid_date_str, "%Y-%m-%d"
                    )
                    p = requisition_timeline.find_progress("payment_processed")
                    if p:
                        p.created_date = paid_date_val
                    p_completed = requisition_timeline.find_progress("completed")
                    if p_completed:
                        p_completed.created_date = paid_date_val
                    requisition_timeline.save()
                except ValueError:
                    pass

            return redirect(
                url_for(
                    "procurement.requisition_timeline.completed_submit",
                    requisition_timeline_id=requisition_timeline.id,
                    organization_id=organization.id,
                )
            )

        requisition_timeline.status = "completed"
        requisition_timeline.save()

        add_progress_in_order(
            requisition_timeline, "payment_processed", current_user, request
        )
        add_progress_in_order(requisition_timeline, "completed", current_user, request)

        requisition = models.Requisition.objects(
            id=requisition_timeline.requisition.id
        ).first()
        if requisition:
            requisition.status = "completed"
            requisition.save()

        paid_date_str = request.form.get("paid_date")
        if paid_date_str:
            try:
                paid_date_val = datetime.datetime.strptime(paid_date_str, "%Y-%m-%d")
                p = requisition_timeline.find_progress("payment_processed")
                if p:
                    p.created_date = paid_date_val
                p_completed = requisition_timeline.find_progress("completed")
                if p_completed:
                    p_completed.created_date = paid_date_val
                requisition_timeline.save()
            except ValueError:
                pass

        return redirect(
            url_for(
                "procurement.requisition_timeline.index",
                organization_id=organization.id,
            )
        )


@module.route("/<requisition_timeline_id>/details_specified", methods=["GET", "POST"])
@acl.organization_roles_required(
    "admin", "manager", "staff", "head", "endorser", "supervisor supplier"
)
def details_specified(requisition_timeline_id):
    organization = g.organization
    if not organization:
        abort(404)

    requisition_timeline = models.RequisitionTimeline.objects(
        id=requisition_timeline_id, organization=organization
    ).first()
    if not requisition_timeline:
        abort(404)

    is_admin = current_user.has_organization_roles("admin")
    is_manager = current_user.has_organization_roles("manager")
    is_head = current_user.has_organization_roles("head")
    is_owner = (
        requisition_timeline.requisition.purchaser
        and requisition_timeline.requisition.purchaser.user
        and requisition_timeline.requisition.purchaser.user.id == current_user.id
    )

    is_same_division = False
    if is_head:
        org_user_role = models.OrganizationUserRole.objects(
            user=current_user._get_current_object(),
            organization=organization,
            status="active",
        ).first()
        purchaser = requisition_timeline.requisition.purchaser
        if (
            org_user_role
            and org_user_role.division
            and purchaser
            and purchaser.division
        ):
            if purchaser.division.id == org_user_role.division.id:
                is_same_division = True

    if not (is_admin or is_manager or is_owner or is_same_division):
        abort(403)

    requisition = requisition_timeline.requisition

    form = forms.requisition_timeline.DetailsSpecifiedForm()
    target_idx = PROGRESS_STATUS_ORDER.index("order_confirmed")
    last_idx = (
        PROGRESS_STATUS_ORDER.index(requisition_timeline.progress[-1].progress_status)
        if requisition_timeline.progress
        else -1
    )
    is_readonly = last_idx >= target_idx or (not is_admin)

    if request.method == "GET":
        form.project_name.data = requisition.project_name or ""

        # Populate items from requisition
        for item in requisition.items:
            form.items.append_entry(
                {
                    "item_id": str(item._id),
                    "product_name": item.product_name,
                    "brand": item.brand or "",
                    "model_name": item.model_name or "",
                    "quantity": item.quantity,
                    "amount": 0,
                    "winner": item.winner or "",
                    "account_code": item.account_code or "",
                    "note": item.note or "",
                }
            )

    if request.method == "POST" and not is_readonly:
        requisition.project_name = form.project_name.data

        # ราคาต่อหน่วยที่ผู้ใช้กรอกต้องมีทศนิยมไม่เกิน 2 ตำแหน่ง (ไม่ปัดให้เอง)
        if any(not has_money_places(entry.amount.data) for entry in form.items.entries):
            return render_template(
                "/procurement/requisitions/details_specified.html",
                item=requisition_timeline,
                organization=organization,
                form=form,
                readonly=is_readonly,
                error=MONEY_PLACES_ERROR,
            )

        # Check budget constraint
        total_fund = money_sum(f.amount for f in requisition.fund)
        total_price = to_money(0)
        for entry in form.items.entries:
            try:
                qty = int(entry.quantity.data or 0)
                total_price += qty * to_money(entry.amount.data)
            except Exception:
                pass

        if total_price > total_fund:
            return render_template(
                "/procurement/requisitions/details_specified.html",
                item=requisition_timeline,
                organization=organization,
                form=form,
                readonly=is_readonly,
                error=f"ยอดรวมทั้งหมด (฿{total_price:,.2f}) เกินกว่างบประมาณที่รองรับ (฿{total_fund:,.2f})",
            )

        # Update existing items and add new ones
        updated_items = []
        for entry in form.items.entries:
            item_id = entry.item_id.data

            # Find existing item
            existing_item = next(
                (i for i in requisition.items if str(i._id) == item_id), None
            )

            if existing_item:
                existing_item.product_name = entry.product_name.data
                existing_item.brand = entry.brand.data
                existing_item.model_name = entry.model_name.data
                existing_item.quantity = entry.quantity.data
                existing_item.amount = entry.amount.data
                existing_item.winner = entry.winner.data
                existing_item.account_code = entry.account_code.data
                existing_item.note = entry.note.data
                updated_items.append(existing_item)
            else:
                # If they duplicated/added manually with JS and we want to spawn a new item
                new_item = models.RequisitionItem(
                    product_name=entry.product_name.data,
                    company=(requisition.items[0].company if requisition.items else ""),
                    quantity=entry.quantity.data,
                    category=(
                        requisition.items[0].category if requisition.items else "-"
                    ),
                    amount=entry.amount.data,
                    currency=requisition.items[0].currency if requisition.items else "",
                    brand=entry.brand.data,
                    model_name=entry.model_name.data,
                    winner=entry.winner.data,
                    account_code=entry.account_code.data,
                    note=entry.note.data,
                )
                updated_items.append(new_item)

        requisition.items = updated_items
        requisition.save()
        add_progress_in_order(
            requisition_timeline, "order_confirmed", current_user, request
        )

        return redirect(
            url_for(
                "procurement.requisition_timeline.index",
                organization_id=organization.id,
            )
        )

    return render_template(
        "/procurement/requisitions/details_specified.html",
        item=requisition_timeline,
        organization=organization,
        form=form,
        readonly=is_readonly,
        error=None,
    )
