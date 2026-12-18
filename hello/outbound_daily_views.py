"""Read-only operational report for imported Lingxing outbound orders."""

from datetime import date, datetime, time, timedelta

from django.db.models import Count, Q, Sum
from django.db.models.functions import Coalesce
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from hello.fba_return_parser import BERLIN
from hello.fba_return_views import SHIPPING_ALIASES, _channel_key, attach_outbound_product_codes
from hello.models import FBAImportBatch, FBAReturnDocument
from hello.services.warehouse_access import require_current_warehouse
from hello.services.wms_permissions import require_wms_permission

QUEUE_SECTIONS = (
    ("待处理", "待处理", "processing"),
    ("待拣货", "待拣货", "picking"),
    ("待贴箱标", "待贴箱标", "waiting-labels"),
    ("待出库", "待出库", "dispatch"),
)
SHIPPED_SECTION = "shipped"
METHODS = [(x.value, x.label) for x in (FBAReturnDocument.Method.FNSKU, FBAReturnDocument.Method.BOX)]
PROCESS_METRICS = dict(orders=Count("pk"), pieces=Sum("item_count", default=0))
METRICS = dict(
    **PROCESS_METRICS, boxes=Sum("box_count"),
    missing_boxes=Count("pk", filter=Q(box_count__isnull=True)),
)


def _date(value, default):
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return None


def _midnight(day):
    return datetime.combine(day, time.min, tzinfo=BERLIN)


def _in_days(rows, field, start, end):
    return rows.filter(**{field + "__gte": _midnight(start),
                          field + "__lt": _midnight(end + timedelta(days=1))})


@never_cache
@require_safe
def outbound_daily_report(request):
    require_wms_permission(request.user, "view_outbound_orders")
    warehouse = require_current_warehouse(request)
    params = request.GET
    today = timezone.localdate(timezone=BERLIN)
    start, end = _date(params.get("start"), today), _date(params.get("end"), today)
    date_error = ""
    if not start or not end or not date(1900, 1, 1) <= start <= end < date.max or (end - start).days > 365:
        date_error = "请选择有效的日期范围，最多查询 366 天。"
        start = end = today
    base = reverse("fba_outbound_daily")
    frame = params.get("wms_tab") == "1"
    base_rows = FBAReturnDocument.objects.filter(
        kind=FBAReturnDocument.Kind.OUTBOUND, source_system="LINGXING", warehouse=warehouse,
    )
    customers = [(str(pk), name, code) for pk, name, code in base_rows.order_by(
        "customer__name", "customer__code", "customer_id",
    ).values_list("customer_id", "customer__name", "customer__code").distinct()]
    channel_names, channel_raw = {}, {}
    for raw in base_rows.exclude(shipping_service="").order_by("shipping_service").values_list("shipping_service", flat=True).distinct():
        key = _channel_key(raw)
        code, name = SHIPPING_ALIASES.get(key, (key, raw.strip()))
        channel_names.setdefault(code, name)
        channel_raw.setdefault(code, []).append(raw)
    customer = params.get("customer", "")
    method = params.get("method", "")
    channel = params.get("channel", "")
    rows = base_rows
    if customer:
        rows = rows.filter(customer_id=customer) if customer in {pk for pk, _, _ in customers} else rows.none()
    if method:
        rows = rows.filter(method=method) if method in dict(METHODS) else rows.none()
    if channel:
        rows = rows.filter(shipping_service__in=channel_raw.get(channel, []))
    done = rows.filter(source_status="已出库")
    shipped = _in_days(done, "shipped_at", start, end)
    started = _in_days(rows, "submitted_at", start, end)
    labeled = _in_days(rows, "carton_labeled_at", start, end)

    def documents(qs):
        orders = list(qs.defer("recipient_info", "parcels", "remark"))
        for order in orders:
            order.shipping_display = SHIPPING_ALIASES.get(_channel_key(order.shipping_service), ("", order.shipping_service))[1]
        return orders

    def section(title, key, mode, qs):
        orders = documents(qs)
        return {"title": title, "id": key, "mode": mode, "orders": orders,
                "copy_codes": "\n".join(order.code for order in orders)}

    queued = rows.annotate(queue_date=Coalesce("submitted_at", "source_created_at")).order_by("queue_date", "pk")
    sections = [
        section("当日开始处理", "started", "started", started.order_by("-submitted_at", "-pk")),
        section("当日贴箱标", "carton-labels", "labels", labeled.order_by("-carton_labeled_at", "-pk")),
        section("当日已出库", SHIPPED_SECTION, "shipped", shipped.order_by("-shipped_at", "-pk")),
        *(section(title, key, "labels_pending" if status == "待贴箱标" else "pending",
                  queued.filter(FBAReturnDocument.outbound_status_filter(status)))
          for status, title, key in QUEUE_SECTIONS),
    ]
    attach_outbound_product_codes([order for block in sections for order in block["orders"]])
    report = {
        "base": base, "reset_url": base + ("?wms_tab=1" if frame else ""), "flag": "?wms_tab=1" if frame else "",
        "start": start.isoformat(), "end": end.isoformat(), "date_error": date_error,
        "customers": customers, "methods": METHODS, "channels": sorted(channel_names.items(), key=lambda p: p[1].casefold()),
        "customer": customer, "method": method, "channel": channel,
        "started": started.aggregate(**PROCESS_METRICS), "shipped": shipped.aggregate(**METRICS),
        "sections": sections, "labeled": labeled.aggregate(**METRICS),
        "last_import": FBAImportBatch.objects.filter(kind="OUT", warehouse=warehouse)
        .order_by("-created_at").values_list("created_at", flat=True).first(),
    }
    return render(request, "hello/outbound_daily_report.html", report)
