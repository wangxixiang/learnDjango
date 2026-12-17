"""Read-only FBA document pages and their explicit Excel import workflow."""
import hashlib
import secrets

from collections import defaultdict

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError
from django.db.models import Exists, OuterRef, Q
from django.db.models.functions import Trim
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe

from hello.fba_return_import import confirm_fba, precheck_fba
from hello.fba_return_parser import FBAFileError
from hello.models import FBABoxContent, FBABoxGroup, FBAReturnDocument, FBAReturnItem
from hello.services.warehouse_access import require_current_warehouse
from hello.services.wms_permissions import has_wms_permission, require_wms_permission
from hello.snapshot_uploads import discard_staged_upload, stage_uploaded_file, staged_upload_path

TITLES = {"OUT": ("出库单", "fba_outbound"), "LABEL": ("换标单", "fba_relabel")}


def _context(request, kind, warehouse):
    title, base = TITLES[kind]
    flag = "?wms_tab=1" if request.GET.get("wms_tab") else ""
    return dict(title=title, kind=kind, warehouse=warehouse,
                list_url=reverse(base + "_list") + flag, import_url=reverse(base + "_import") + flag,
                detail_route=base + "_detail", flag=flag)


def _relabel_barcode_rows():
    # Box-based dispatch already used the new FNSKU and is not a relabel request.
    return (
        FBAReturnItem.objects.filter(document__method="FNSKU").annotate(barcode=Trim("new_fnsku")).exclude(barcode=""),
        FBABoxContent.objects.filter(box__document__method="FNSKU").annotate(barcode=Trim("new_fnsku")).exclude(barcode=""),
    )


@never_cache
@require_safe
def document_list(request, kind):
    require_wms_permission(request.user, "view_outbound_orders")
    warehouse = require_current_warehouse(request)
    context = _context(request, kind, warehouse)
    qs = FBAReturnDocument.objects.filter(kind=kind, warehouse=warehouse).select_related("customer")
    keyword = request.GET.get("q", "").strip()[:100]
    status = request.GET.get("status", "").strip()[:30]
    statuses = list(qs.order_by("source_status").values_list("source_status", flat=True).distinct())
    if keyword:
        qs = qs.filter(Q(code__icontains=keyword) | Q(source_customer__icontains=keyword)
                       | Q(customer__name__icontains=keyword) | Q(items__sku__icontains=keyword)
                       | Q(items__fnsku__icontains=keyword) | Q(items__new_fnsku__icontains=keyword)
                       | Q(tracking_no__icontains=keyword) | Q(shipment_id__icontains=keyword)).distinct()
    if status:
        qs = qs.filter(source_status=status)
    relabel = request.GET.get("relabel", "") if kind == "OUT" else ""
    if relabel not in ("yes", "no"):
        relabel = ""
    if relabel:
        order_rows, box_rows = _relabel_barcode_rows()
        needs_relabel = Q(Exists(order_rows.filter(document_id=OuterRef("pk")))) | Q(
            Exists(box_rows.filter(box__document_id=OuterRef("pk")))
        )
        qs = qs.filter(needs_relabel if relabel == "yes" else ~needs_relabel)
    page = Paginator(qs.order_by("-source_created_at", "-pk"), 25).get_page(request.GET.get("page"))
    if kind == "OUT":
        documents = list(page.object_list)
        skus = defaultdict(set)
        for document_id, sku in FBAReturnItem.objects.filter(
            document_id__in=[doc.pk for doc in documents]
        ).exclude(sku="").values_list("document_id", "sku"):
            skus[document_id].add(sku)
        for doc in documents:
            doc.skus = sorted(skus.get(doc.pk, ()), key=lambda sku: (sku.casefold(), sku))
        # For box-based dispatch, new_fnsku is the existing label on the packed goods.
        fnsku_ids = [doc.pk for doc in documents if doc.method == "FNSKU"]
        if fnsku_ids:
            barcodes = defaultdict(set)
            order_rows, box_rows = _relabel_barcode_rows()
            for rows in (order_rows.filter(document_id__in=fnsku_ids).values_list("document_id", "barcode"),
                         box_rows.filter(box__document_id__in=fnsku_ids).values_list("box__document_id", "barcode")):
                for document_id, barcode in rows:
                    barcodes[document_id].add(barcode)
            for doc in documents:
                doc.new_barcodes = sorted(barcodes.get(doc.pk, ()))
        page.object_list = documents
    query = request.GET.copy()
    query.pop("page", None)
    return render(request, "hello/fba_document_list.html", {
        **context, "page_obj": page, "statuses": statuses, "status": status, "q": keyword, "relabel": relabel,
        "params": query.urlencode(), "can_import": has_wms_permission(request.user, "edit_outbound_orders"),
    })


@never_cache
@require_safe
def document_detail(request, kind, pk):
    require_wms_permission(request.user, "view_outbound_orders")
    warehouse = require_current_warehouse(request)
    document = get_object_or_404(FBAReturnDocument.objects.select_related("customer", "last_batch"),
                                 pk=pk, kind=kind, warehouse=warehouse)
    boxes = list(document.boxes.prefetch_related("items").order_by("code"))
    by_code = {}
    if document.method in ("BOX", "RELABEL") and boxes:
        other = "LABEL" if kind == "OUT" else "OUT"
        other_qs = FBABoxGroup.objects.filter(
            code__in=[b.code for b in boxes], document__kind=other,
            document__warehouse=warehouse, document__customer_id=document.customer_id,
            document__source_system=document.source_system,
        ).select_related("document").order_by("document__code", "pk")
        for group in other_qs:
            if other == "OUT" and group.document.method != "BOX":
                continue
            by_code.setdefault(group.code, []).append(group)
    context = _context(request, kind, warehouse)
    link_base = "fba_relabel_detail" if kind == "OUT" else "fba_outbound_detail"
    for box in boxes:
        matches = by_code.get(box.code, [])
        box.has_ambiguous_source = kind == "OUT" and len(matches) > 1
        box.links = [] if box.has_ambiguous_source else [
            {"code": g.document.code, "count": g.count, "status": g.document.source_status,
             "url": reverse(link_base, args=(g.document_id,)) + context["flag"]}
            for g in matches
        ]
    totals = {"boxes": sum(box.count for box in boxes),
              "items": sum(box.count * line.per_box for box in boxes for line in box.items.all())}
    return render(request, "hello/fba_document_detail.html", {
        **context, "doc": document, "boxes": boxes, "totals": totals,
        "items": document.items.order_by("sku", "pk"),
    })


def _file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


@never_cache
@require_http_methods(["GET", "POST"])
def document_import(request, kind):
    require_wms_permission(request.user, "edit_outbound_orders")
    warehouse = require_current_warehouse(request, write=True)
    context = _context(request, kind, warehouse)
    key = "fba_import_" + kind
    pending = request.session.get(key, {})
    preview, error = None, ""
    if request.method == "POST":
        action = request.POST.get("action", "preview")
        if action == "confirm":
            token = request.POST.get("token", "")
            if not (token.isascii() and len(token) == 32
                    and secrets.compare_digest(pending.get("token", ""), token)
                    and pending.get("warehouse") == warehouse.pk and pending.get("user") == request.user.pk
                    and pending.get("signature")):
                error = "预检查已失效或仓库已切换，请重新上传。"
            else:
                try:
                    path = staged_upload_path(token, pending["filename"])
                    sha = _file_digest(path)
                    if sha != pending.get("sha"):
                        raise FBAFileError("文件内容已变，请重新上传。")
                    result = confirm_fba(path, pending["filename"], kind, warehouse, request.user,
                                         pending["signature"], sha)
                except (FBAFileError, ValidationError, IntegrityError, OperationalError, OSError):
                    error = "未导入：预检查已过期、数据已变化或数据库暂时忙，请重新上传。"
                else:
                    request.session.pop(key, None)
                    discard_staged_upload(token)
                    messages.success(request, f"导入完成：新增 {result['created']}，更新 {result['updated']}，无变化 {result['unchanged']}，跳过 {result['skipped']}。未改库存。")
                    return redirect(context["list_url"])
        elif action == "preview":
            upload = request.FILES.get("file")
            if upload is None:
                error = "请选择领星导出的 .xlsx 文件。"
            else:
                request.session.pop(key, None)
                discard_staged_upload(pending.get("token"))
                token = None
                pending = {}
                try:
                    token, filename = stage_uploaded_file(upload)
                    path = staged_upload_path(token, filename)
                    preview = precheck_fba(path, kind, warehouse)
                    if not preview["error_count"] and preview["created"] + preview["updated"]:
                        pending = {"token": token, "filename": filename, "warehouse": warehouse.pk, "user": request.user.pk,
                                   "sha": _file_digest(path), "signature": preview["signature"]}
                        request.session[key] = pending
                    else:
                        discard_staged_upload(token)
                except (FBAFileError, ValidationError) as exc:
                    discard_staged_upload(token)
                    error = str(exc)
                except OSError:
                    discard_staged_upload(token)
                    error = "无法暂存 Excel，请稍后重新上传。"
        else:
            error = "不支持的导入操作。"
    return render(request, "hello/fba_document_import.html", {**context, "preview": preview,
                  "error": error, "token": pending.get("token", "") if preview else ""})
