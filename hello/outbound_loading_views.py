import json
from datetime import date
from uuid import uuid4

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import F, Prefetch, Q, Sum, prefetch_related_objects
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe
from django.utils import timezone

from hello.models import OutboundLoading, OutboundLoadingLine, OutboundLoadingPhoto
from hello.services.loading_photo_storage import (
    LoadingPhotoStorage, LoadingPhotoStorageError, MAX_PHOTO_BYTES,
    PHOTO_CONTENT_TYPES, upload_headers,
)
from hello.services.outbound_loading import (
    LoadingError, create_loading, historical_full_load, loading_carton_totals, match_orders,
)
from hello.services.warehouse_access import require_current_warehouse
from hello.services.wms_permissions import has_wms_permission, require_wms_permission


VIEW = "view_outbound_orders"
MANAGE = "manage_outbound_loading"
PHOTO_SUFFIXES = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}
PHOTO_WARN_BYTES = 5 * 10**9
PHOTO_LIMIT_BYTES = 9 * 10**9


def _photo_reserved_bytes():
    # Pending rows may already have an object in R2; count them until reconciled.
    return OutboundLoadingPhoto.objects.aggregate(total=Sum("size_bytes", default=0))["total"]


def _photo_quota_notice(total):
    if total >= PHOTO_LIMIT_BYTES:
        return "装车照片容量已达 9 GB，已暂停上传。已有照片仍可查看和下载。"
    if total >= PHOTO_WARN_BYTES:
        return "装车照片容量已达 5 GB；上传上限为 9 GB。"
    return ""


def _warehouse(request, write=False):
    require_wms_permission(request.user, MANAGE if write else VIEW)
    return require_current_warehouse(request, write=write)


def _body(request):
    if request.content_type != "application/json" or len(request.body) > 40000:
        raise ValueError
    value = json.loads(request.body)
    if not isinstance(value, dict):
        raise ValueError
    return value


def _error(message, status=400):
    return JsonResponse({"error": message}, status=status)


def _tab(request):
    return "?wms_tab=1" if request.GET.get("wms_tab") else ""


@never_cache
@require_safe
def loading_list(request):
    warehouse = _warehouse(request)
    q = request.GET.get("q", "").strip()[:100]
    qs = OutboundLoading.objects.filter(warehouse=warehouse)
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(plate__icontains=q) | Q(carrier__icontains=q))
    qs = qs.annotate(total_boxes=F("box_count"), total_pieces=F("pieces")).order_by("-pk")
    pending_lines = OutboundLoadingLine.objects.filter(
        Q(is_full_load=False) | Q(is_full_load__isnull=True)
    ).select_related("order").order_by("pk")
    page = Paginator(qs.prefetch_related(
        Prefetch("lines", queryset=pending_lines, to_attr="possible_partial_lines"),
    ), 20).get_page(request.GET.get("page"))
    rows = list(page.object_list)
    historical_orders = [line.order for row in rows for line in row.possible_partial_lines
                         if line.is_full_load is None]
    prefetch_related_objects(historical_orders, "boxes__items")
    for row in rows:
        row.partial_lines = [line for line in row.possible_partial_lines if historical_full_load(line) is False]
    return render(request, "hello/loading_list.html", {
        "warehouse": warehouse, "page_obj": page, "rows": rows,
        "can_manage": has_wms_permission(request.user, MANAGE), "q": q, "filters": {"q": q},
        "flag": _tab(request),
    })


@never_cache
@require_POST
def loading_match(request):
    warehouse = _warehouse(request, write=True)
    try:
        payload = _body(request)
        numbers = payload.get("order_numbers")
        if not isinstance(numbers, list) or not numbers or len(numbers) > 250 or any(
            not isinstance(number, str) or len(number) > 100 for number in numbers
        ):
            raise ValueError
    except (ValueError, UnicodeError):
        return _error("请输入有效的出库单号，每批最多 250 个。")
    try:
        return JsonResponse(match_orders(warehouse, numbers))
    except LoadingError as exc:
        return _error(str(exc), 409)


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def loading_create(request):
    warehouse = _warehouse(request, write=True)
    fields = ("ship_date", "carrier", "plate", "driver")
    values = {name: request.POST.get(name, "").strip()[:300] for name in fields}
    values["remark"] = request.POST.get("remark", "")
    request_id = request.POST.get("request_id") or str(uuid4())
    context = {"warehouse": warehouse, "values": values, "request_id": request_id, "flag": _tab(request)}
    if request.method != "POST":
        return render(request, "hello/loading_create.html", context)
    try:
        ship_date = date.fromisoformat(values["ship_date"])
        selection = json.loads(request.POST.get("selection", "[]"))
        if not isinstance(selection, list) or not 1 <= len(selection) <= 250:
            raise LoadingError("请先添加有效的出库单。")
        loading = create_loading(
            warehouse=warehouse, actor=request.user, ship_date=ship_date,
            carrier=values["carrier"], plate=values["plate"], driver=values["driver"],
            selection=selection, request_id=request_id, remark=values["remark"],
        )
    except LoadingError as exc:
        context["error"] = str(exc)
    except (ValueError, TypeError):
        context["error"] = "请选择有效的出库日期，并核对出库单明细。"
    else:
        return redirect(reverse("loading_detail", args=[loading.pk]) + _tab(request))
    # Rebuild the eligible rows from current stock; keep valid submitted selections for correction.
    if isinstance(locals().get("selection"), list):
        from hello.models import FBAReturnDocument
        ids = [row["order_id"] for row in selection if isinstance(row, dict)
               and type(row.get("order_id")) is int and 0 < row["order_id"] < 2**63]
        numbers = list(FBAReturnDocument.objects.filter(
            warehouse=warehouse, kind=FBAReturnDocument.Kind.OUTBOUND, pk__in=ids[:250],
        ).values_list("code", flat=True))
        if numbers:
            try:
                context["initial_orders"] = match_orders(warehouse, numbers)["orders"]
                context["initial_selection"] = selection[:250]
            except LoadingError:
                pass
    return render(request, "hello/loading_create.html", context, status=400)


def _record(request, pk, write=False):
    return get_object_or_404(OutboundLoading, warehouse=_warehouse(request, write=write), pk=pk)


def _storage_available():
    try:
        LoadingPhotoStorage.from_settings()
    except LoadingPhotoStorageError:
        return False
    return True


@never_cache
@require_safe
def loading_detail(request, pk):
    loading = _record(request, pk)
    lines = list(loading.lines.select_related("order").prefetch_related("cartons", "order__boxes__items").order_by("pk"))
    for line in lines:
        line.display_full_load = historical_full_load(line)
        line.display_cartons = loading_carton_totals(line)
    copy_columns = [
        {"id": target, "label": label, "text": "\n".join(value.strip() for value in values if value.strip())}
        for target, label, values in (
            ("loading-copy-orders", "复制出库单号", (line.order_number for line in lines)),
            ("loading-copy-shipments", "复制 FBA 货件号", (line.order.shipment_id for line in lines)),
            ("loading-copy-references", "复制参考号", (line.order.reference_no for line in lines)),
        )
    ]
    can_manage = has_wms_permission(request.user, MANAGE)
    photos_enabled = _storage_available()
    return render(request, "hello/loading_detail.html", {
        "photo_quota_notice": _photo_quota_notice(_photo_reserved_bytes()) if can_manage and photos_enabled else "",
        "loading": loading, "warehouse": loading.warehouse, "flag": _tab(request),
        "lines": lines, "copy_columns": copy_columns,
        "photos": loading.photos.filter(confirmed_at__isnull=False).order_by("pk"),
        "photos_enabled": photos_enabled,
        "can_manage": can_manage,
    })


@never_cache
@require_POST
def loading_photo_begin(request, pk):
    loading = _record(request, pk, write=True)
    try:
        payload = _body(request)
        mime, size = (payload.get(key) for key in ("content_type", "size_bytes"))
        if (
            not isinstance(mime, str) or mime not in PHOTO_CONTENT_TYPES or mime not in PHOTO_SUFFIXES
            or type(size) is not int or not 0 < size <= MAX_PHOTO_BYTES
        ):
            raise ValueError
    except (ValueError, UnicodeError):
        return _error("照片类型无效。请上传不超过 5 MiB 的 JPG、PNG 或 WebP。")
    key = f"outbound-loading/{loading.warehouse_id}/{uuid4().hex}.{PHOTO_SUFFIXES[mime]}"
    with transaction.atomic():
        # This first write acquires SQLite's database-wide writer lock before
        # reading the shared quota, even for requests on different loadings.
        OutboundLoading.objects.filter(pk=loading.pk).update(plate=F("plate"))
        if loading.photos.count() >= 30:
            return _error("每张装车单最多申请上传 30 张照片。")
        total = _photo_reserved_bytes() + size
        if total > PHOTO_LIMIT_BYTES:
            return _error("这张照片会超过 9 GB 容量上限，未上传。已有照片仍可查看和下载。", 409)
        try:
            url = LoadingPhotoStorage.from_settings().upload_url(key, mime, size)
        except LoadingPhotoStorageError:
            return _error("照片存储暂不可用，装车记录已保留。", 503)
        # Existing category metadata is retained, but new photos are deliberately unclassified.
        photo = loading.photos.create(category="", content_type=mime, size_bytes=size, object_key=key)
    return JsonResponse({
        "id": photo.pk, "url": url, "headers": upload_headers(mime),
        "quota_notice": _photo_quota_notice(total),
    }, status=201)


@never_cache
@require_POST
def loading_photo_complete(request, pk, photo_id):
    loading = _record(request, pk, write=True)
    photo = get_object_or_404(loading.photos, pk=photo_id)
    if not photo.confirmed_at:
        try:
            LoadingPhotoStorage.from_settings().verify_upload(photo.object_key, photo.content_type, photo.size_bytes)
        except LoadingPhotoStorageError:
            return _error("未能验证照片。请确认上传成功后重试。", 409)
        loading.photos.filter(pk=photo.pk, confirmed_at__isnull=True).update(confirmed_at=timezone.now())
    return JsonResponse({"id": photo.pk, "view_url": reverse("loading_photo_view", args=[pk, photo.pk])})


@never_cache
@require_safe
def loading_photo_view(request, pk, photo_id):
    loading = _record(request, pk)
    photo = get_object_or_404(loading.photos.filter(confirmed_at__isnull=False), pk=photo_id)
    try:
        response = redirect(LoadingPhotoStorage.from_settings().download_url(photo.object_key))
    except LoadingPhotoStorageError:
        return _error("照片存储暂不可用。", 503)
    response["Referrer-Policy"] = "no-referrer"
    return response
