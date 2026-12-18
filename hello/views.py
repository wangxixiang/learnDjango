import re
import logging
from decimal import Decimal, InvalidOperation
from datetime import datetime as datetime_class, time as datetime_time, timedelta, timezone as datetime_timezone
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)
from django.contrib import messages
from django.shortcuts import render, redirect
from django.utils.timezone import datetime
from django.http import HttpResponse, JsonResponse, request
from django.db import transaction
from django.db.models import Count, Sum, Max, OuterRef, Subquery, IntegerField, DecimalField, CharField, Q, Prefetch, F, Value, Case, When, ExpressionWrapper
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.utils import timezone
from django.views.decorators.http import require_http_methods
from django.db.models.functions import Coalesce, TruncDate
from django.core.exceptions import ValidationError
from hello.snapshot_import import SnapshotImportError, import_inventory_snapshot
from hello.snapshot_uploads import (
    MAX_UPLOAD_BYTES, discard_staged_upload, precheck_snapshot_upload,
    stage_uploaded_file, staged_upload_path,
)
from hello.business_security import _authorize_business
from hello.services.inventory_snapshot_totals import add_snapshot_totals, snapshot_dimensions
from hello.services.wms_permissions import has_wms_permission
from hello.services.warehouse_visualization import (
    VisualizationConfigError,
    build_snapshot_payload,
    lockable_layout_codes,
    is_plan_floor_location,
    load_layout_config,
)

from hello.models import (
    Inventory,
    InventoryTransactionSource,
    InventoryTransactionType,
    Location,
    Warehouse,
    InventoryStatus,
    InboundStatus,
    InboundOrder,
    Customer,
    CustomerProduct,
    InboundItem,
    InventoryTransaction,
    InventorySnapshot,
    InventorySnapshotRow,
)
from hello.services.location_locks import lock_state, change_location_lock, unlock_all_locations
from hello.services.warehouse_access import accessible_warehouses
from hello.services.operation_log import create_operation_log
from hello.inbound_import import InboundImportError, precheck_inbound_import, confirm_inbound_import

print("http://127.0.0.1:8000/hello/VSCode")
print("http://127.0.0.1:8000/admin")


def home(request):
    print("home() called")
    return render(
        request,
        "hello/home.html",
        {},
    )


# 这个事务保护的是一整套收货操作：
# 1. 更新库存数量。
# 2. 创建库存流水。
# 3. 将入库单状态改为已收货。
def inbound_receive(request, order_id):
    """Legacy stock-mutating receipt endpoint is intentionally retired."""
    _authorize_business(request, "view_inbound_orders")
    order = get_object_or_404(InboundOrder.objects.filter(warehouse=request.current_warehouse), id=order_id)
    messages.warning(request, "?????????Excel ????????????????")
    return redirect("inbound_detail", order_id=order.id)


# List all inbound orders
def inbound_list(request):
    _authorize_business(request, "view_inbound_orders")
    inbound_number = request.GET.get("inbound_number", "")
    customer_id = request.GET.get("customer_id", "")
    status = request.GET.get("status", "")
    date_from = request.GET.get("date_from", "")
    date_to = request.GET.get("date_to", "")

    try:
        parsed_date_from = parse_date(date_from) if date_from else None
    except ValueError:
        parsed_date_from = None
    try:
        parsed_date_to = parse_date(date_to) if date_to else None
    except ValueError:
        parsed_date_to = None

    sort_field = request.GET.get("sort", "created_at")
    if sort_field not in {"created_at", "signed_at", "putaway_at"}:
        sort_field = "created_at"
    sort_direction = request.GET.get("direction", "desc")
    if sort_direction not in {"asc", "desc"}:
        sort_direction = "desc"
    order_by = sort_field if sort_direction == "asc" else f"-{sort_field}"

    inbound_orders = InboundOrder.objects.filter(warehouse=request.current_warehouse).select_related(
        "customer", "created_by", "created_by__wms_profile"
    ).prefetch_related(Prefetch(
        "items",
        queryset=InboundItem.objects.select_related("customer_product").order_by("pk"),
    )).order_by(order_by, "-pk")
    if inbound_number:
        inbound_orders = inbound_orders.filter(code__icontains=inbound_number)
    if customer_id:
        inbound_orders = inbound_orders.filter(customer_id=customer_id)
    if status:
        inbound_orders = inbound_orders.filter(status=status)
    if parsed_date_from:
        inbound_orders = inbound_orders.filter(created_at__date__gte=parsed_date_from)
    if parsed_date_to:
        inbound_orders = inbound_orders.filter(created_at__date__lte=parsed_date_to)

    allowed_page_sizes = (20, 50, 100, 200)
    try:
        page_size = int(request.GET.get("page_size", 50))
    except (TypeError, ValueError):
        page_size = 50
    if page_size not in allowed_page_sizes:
        page_size = 50

    paginator = Paginator(inbound_orders, page_size)
    page_obj = paginator.get_page(request.GET.get("page"))
    for order in page_obj.object_list:
        items = list(order.items.all())
        return_quantities = [item.expected_return_qty for item in items if item.expected_return_qty is not None]
        order.return_quantity_display = sum(return_quantities) if return_quantities else "—"
        fnsku_totals = {}
        for item in items:
            if not item.fnsku:
                continue
            total = fnsku_totals.setdefault(item.fnsku, {"quantity": 0, "has_quantity": False})
            if item.expected_return_qty is not None:
                total["quantity"] += item.expected_return_qty
                total["has_quantity"] = True
        fnsku_lines = [
            f"{fnsku} × {values['quantity'] if values['has_quantity'] else '—'}"
            for fnsku, values in sorted(fnsku_totals.items())
        ]
        order.fnsku_count = len(fnsku_lines)
        order.fnsku_display = fnsku_lines[0] if len(fnsku_lines) == 1 else (f"多个({len(fnsku_lines)})" if fnsku_lines else "—")
        order.fnsku_tooltip = "\n".join(fnsku_lines)
    query_params = request.GET.copy()
    query_params.pop("page", None)
    query_params["page_size"] = str(page_size)
    sort_links = {}
    for field in ("created_at", "signed_at", "putaway_at"):
        params = request.GET.copy()
        params.pop("page", None)
        params["sort"] = field
        params["direction"] = (
            "asc" if field == sort_field and sort_direction == "desc" else "desc"
        )
        sort_links[field] = f"?{params.urlencode()}"

    if paginator.num_pages <= 7:
        page_numbers = list(paginator.page_range)
    else:
        visible_pages = {1, paginator.num_pages}
        visible_pages.update(
            range(
                max(1, page_obj.number - 2),
                min(paginator.num_pages, page_obj.number + 2) + 1,
            )
        )
        page_numbers = []
        previous_page = None
        for page_number in sorted(visible_pages):
            if previous_page is not None:
                gap = page_number - previous_page - 1
                if gap == 1:
                    page_numbers.append(previous_page + 1)
                elif gap > 1:
                    page_numbers.append("ellipsis")
            page_numbers.append(page_number)
            previous_page = page_number

    return render(
        request,
        "hello/inbound_list.html",
        {
            "inbound_orders": page_obj,
            "filtered_order_codes": "\n".join(
                inbound_orders.prefetch_related(None).values_list("code", flat=True).iterator()
            ),
            "page_obj": page_obj,
            "paginator": paginator,
            "page_size": page_size,
            "page_size_choices": allowed_page_sizes,
            "page_numbers": page_numbers,
            "filter_query": query_params.urlencode(),
            "inbound_number": inbound_number,
            "customer_id": customer_id,
            "status": status,
            "date_from": date_from if parsed_date_from else "",
            "date_to": date_to if parsed_date_to else "",
            "customers": Customer.objects.all(),
            "status_choices": InboundStatus.choices,
            "sort_field": sort_field,
            "sort_direction": sort_direction,
            "sort_links": sort_links,
        },
    )


def inbound_daily_report(request):
    """Show inbound processing progress for orders signed in a Berlin date range."""
    _authorize_business(request, "view_inbound_orders")

    berlin = ZoneInfo("Europe/Berlin")
    today = timezone.localdate(timezone=berlin)
    raw_start = request.GET.get("start_date", "").strip()
    raw_end = request.GET.get("end_date", "").strip()
    date_error = ""
    start_date = parse_date(raw_start) if raw_start else None
    end_date = parse_date(raw_end) if raw_end else None

    if not raw_start and not raw_end:
        start_date = end_date = today
    elif (raw_start and start_date is None) or (raw_end and end_date is None):
        date_error = "日期格式无效，请选择有效的开始日期和结束日期。"
    else:
        start_date = start_date or end_date
        end_date = end_date or start_date
        if start_date > end_date:
            date_error = "开始日期不能晚于结束日期。"

    if date_error:
        start_date = end_date = today

    start_local = datetime_class.combine(start_date, datetime_time.min, tzinfo=berlin)
    end_local = datetime_class.combine(end_date + timedelta(days=1), datetime_time.min, tzinfo=berlin)
    start_utc = start_local.astimezone(datetime_timezone.utc)
    end_utc = end_local.astimezone(datetime_timezone.utc)

    # These are the signing-date metrics and exception tables; the forecast cards use created_at.
    base_orders = InboundOrder.objects.filter(
        warehouse=request.current_warehouse,
        signed_at__gte=start_utc,
        signed_at__lt=end_utc,
    ).exclude(status=InboundStatus.CANCELLED)

    signed_order_count = base_orders.count()
    counted_order_count = base_orders.filter(
        status__in=(InboundStatus.COUNTED, InboundStatus.PUTAWAYING, InboundStatus.PUTAWAYED)
    ).count()
    putaway_order_count = base_orders.filter(status=InboundStatus.PUTAWAYED).count()

    expected_per_order = InboundItem.objects.filter(
        inbound_order_id=OuterRef("pk")
    ).order_by().values("inbound_order_id").annotate(
        max_expected=Max("expected_return_qty")
    ).values("max_expected")[:1]
    expected_total = base_orders.annotate(
        _expected_qty=Coalesce(
            Subquery(expected_per_order, output_field=IntegerField()),
            Value(0),
            output_field=IntegerField(),
        )
    ).aggregate(total=Coalesce(Sum("_expected_qty"), Value(0), output_field=IntegerField()))["total"]

    forecast_start = today - timedelta(days=6)
    forecast_start_utc = datetime_class.combine(
        forecast_start, datetime_time.min, tzinfo=berlin
    ).astimezone(datetime_timezone.utc)
    forecast_end_utc = datetime_class.combine(
        today + timedelta(days=1), datetime_time.min, tzinfo=berlin
    ).astimezone(datetime_timezone.utc)
    # Imported orders retain their creation timestamp on re-import.
    forecast_orders = InboundOrder.objects.filter(
        warehouse=request.current_warehouse,
        created_at__gte=forecast_start_utc,
        created_at__lt=forecast_end_utc,
        status=InboundStatus.EXPECTED,
    )
    forecast = forecast_orders.annotate(
        _expected_qty=Coalesce(Subquery(expected_per_order, output_field=IntegerField()), Value(0))
    ).aggregate(
        order_count=Count("pk"),
        total=Coalesce(Sum("_expected_qty"), Value(0)),
    )

    report_items = InboundItem.objects.filter(inbound_order_id__in=base_orders.values("pk"))
    item_totals = report_items.aggregate(
        received=Coalesce(Sum("received_qty"), Value(0), output_field=IntegerField()),
        putaway=Coalesce(Sum("putaway_qty"), Value(0), output_field=IntegerField()),
    )

    missing_orders = base_orders.filter(
        status__in=(InboundStatus.SIGNED, InboundStatus.COUNTING, InboundStatus.COUNTED, InboundStatus.PUTAWAYING)
    ).select_related("customer").annotate(
        missing_operation=Case(
            When(status__in=(InboundStatus.SIGNED, InboundStatus.COUNTING), then=Value("已签收未清点")),
            When(status__in=(InboundStatus.COUNTED, InboundStatus.PUTAWAYING), then=Value("已清点未上架")),
            output_field=CharField(),
        )
    ).order_by("signed_at", "code", "pk")

    per_order_quantities = base_orders.select_related("customer").annotate(
        expected_qty=Coalesce(Max("items__expected_return_qty"), Value(0), output_field=IntegerField()),
        received_qty=Coalesce(Sum("items__received_qty"), Value(0), output_field=IntegerField()),
        putaway_qty=Coalesce(Sum("items__putaway_qty"), Value(0), output_field=IntegerField()),
    ).filter(~(
        Q(expected_qty=F("received_qty"))
        & Q(received_qty=F("putaway_qty"))
        & Q(expected_qty=F("putaway_qty"))
    )).order_by("signed_at", "code", "pk")

    # Load every exception once; the tables and the clipboard lists share the same rows.
    missing_orders = list(missing_orders)
    mismatch_orders = list(per_order_quantities)

    return render(request, "hello/inbound_daily_report.html", {
        "start_date": start_date.isoformat(),
        "end_date": end_date.isoformat(),
        "date_error": date_error,
        "signed_order_count": signed_order_count,
        "counted_order_count": counted_order_count,
        "putaway_order_count": putaway_order_count,
        "expected_total": expected_total,
        "received_total": item_totals["received"],
        "putaway_total": item_totals["putaway"],
        "forecast_order_count": forecast["order_count"],
        "forecast_total": forecast["total"],
        "forecast_start": forecast_start,
        "forecast_end": today,
        "missing_orders": missing_orders,
        "missing_count": len(missing_orders),
        "missing_order_codes": "\n".join(order.code for order in missing_orders),
        "mismatch_orders": mismatch_orders,
        "mismatch_count": len(mismatch_orders),
        "mismatch_order_codes": "\n".join(order.code for order in mismatch_orders),
    })


@transaction.atomic
def inbound_create(request):
    _authorize_business(request, "create_inbound_orders", write=True)
    customers = Customer.objects.all().order_by("name")
    products = CustomerProduct.objects.select_related("product", "customer").order_by("customer__name", "customer_sku")
    errors = []
    code = ""
    customer_id = ""
    item_rows = [{"customer_product": "", "quantity": "", "inventory_properties": InboundItem.InventoryProperty.GOOD}]

    if request.method == "POST":
        code = request.POST.get("code", "").strip()
        customer_id = request.POST.get("customer", "")
        product_ids = request.POST.getlist("customer_product")
        quantities = request.POST.getlist("quantity")
        properties = request.POST.getlist("inventory_properties")
        row_count = max(len(product_ids), len(quantities), len(properties), 1)
        item_rows = [
            {
                "customer_product": product_ids[index] if index < len(product_ids) else "",
                "quantity": quantities[index] if index < len(quantities) else "",
                "inventory_properties": properties[index] if index < len(properties) else InboundItem.InventoryProperty.GOOD,
            }
            for index in range(row_count)
        ]

        customer = Customer.objects.filter(pk=customer_id).first() if customer_id.isdecimal() else None
        if not code:
            errors.append("请输入入库单号。")
        elif len(code) > 100:
            errors.append("入库单号不能超过 100 个字符。")
        elif InboundOrder.objects.filter(code=code).exists():
            errors.append("该入库单号已存在。")
        if customer is None:
            errors.append("请选择有效客户。")
        if len(product_ids) != len(quantities):
            errors.append("商品和数量信息不完整，请检查明细。")

        customer_products = {
            str(product.pk): product
            for product in products.filter(customer_id=customer.pk)
        } if customer else {}
        selected_products = set()
        cleaned_items = []
        if len(product_ids) == len(quantities):
            for index, (product_id, quantity_text) in enumerate(zip(product_ids, quantities), start=1):
                if not product_id and not quantity_text:
                    continue
                if not product_id:
                    errors.append(f"第 {index} 行请选择商品。")
                    continue
                product = customer_products.get(product_id)
                if product is None:
                    errors.append(f"第 {index} 行商品不属于所选客户。")
                    continue
                inventory_properties = item_rows[index - 1]["inventory_properties"]
                if inventory_properties not in InboundItem.InventoryProperty.values:
                    errors.append(f"第 {index} 行库存属性无效，只允许正品或次品。")
                    continue
                item_key = (product.pk, inventory_properties)
                if item_key in selected_products:
                    errors.append(f"商品 {product.customer_sku} 的库存属性 {inventory_properties} 重复。")
                    continue
                try:
                    quantity = int(quantity_text)
                except (TypeError, ValueError):
                    errors.append(f"第 {index} 行数量必须是正整数。")
                    continue
                if quantity <= 0:
                    errors.append(f"第 {index} 行数量必须大于 0。")
                    continue
                selected_products.add(item_key)
                cleaned_items.append((product, quantity, inventory_properties))
        if not cleaned_items:
            errors.append("请至少添加一条有效商品明细。")

        if not errors:
            order = InboundOrder.objects.create(
                code=code,
                customer=customer,
                warehouse=request.current_warehouse,
            )
            InboundItem.objects.bulk_create([
                InboundItem(inbound_order=order, customer_product=product, quantity=quantity,
                            inventory_properties=inventory_properties)
                for product, quantity, inventory_properties in cleaned_items
            ])
            messages.success(request, f"入库单 {order.code} 已创建，包含 {len(cleaned_items)} 条商品明细。")
            list_url = reverse("inbound_list")
            if request.POST.get("wms_tab") == "1" or request.GET.get("wms_tab") == "1":
                list_url = f"{list_url}?wms_tab=1"
            return redirect(list_url)

    return render(
        request,
        "hello/inbound_create.html",
        {
            "customers": customers,
            "products": products,
            "selected_customer_id": customer_id,
            "code": code,
            "item_rows": item_rows,
            "errors": errors,
            "current_warehouse": request.current_warehouse,
            "inventory_property_choices": InboundItem.InventoryProperty.choices,
        },
    )


@transaction.atomic
def inbound_item_create(request, order_id):
    _authorize_business(request, "edit_inbound_orders", write=True)
    order = get_object_or_404(InboundOrder.objects.filter(warehouse=request.current_warehouse), id=order_id)

    print("进入此页面的方法: " + request.method)
    # 保存的逻辑
    if request.method == "POST":
        # 防止已收货的订单再次添加item
        if order.status == InboundStatus.SIGNED:
            messages.warning(request, "该入库单已收货，不能再添加新的入库明细。")
            return redirect("inbound_item_create", order_id=order.id)
        customer_product_id = request.POST.get("customer_product")
        quantity = request.POST.get("quantity")
        inventory_properties = request.POST.get(
            "inventory_properties", InboundItem.InventoryProperty.GOOD
        )
        if inventory_properties not in InboundItem.InventoryProperty.values:
            messages.warning(request, "库存属性只允许正品或次品。")
            return redirect("inbound_item_create", order_id=order.id)
        # 验证数量是否为大于 0 的整数
        try:
            quantity = int(quantity)
            if quantity <= 0:
                messages.warning(request, "数量必须大于 0。")
                return redirect("inbound_item_create", order_id=order.id)
        except ValueError:
            messages.warning(request, "数量必须是大于 0 的整数。")
            return redirect("inbound_item_create", order_id=order.id)

        # 防止添加别的客户的商品
        if not CustomerProduct.objects.filter(
            id=customer_product_id, customer_id=order.customer_id
        ).exists():
            messages.warning(request, "别的客户的产品，不能加到此客户的订单上")
            print("别的客户的产品，不能加到此客户的订单上")
            return redirect("inbound_item_create", order_id=order.id)
        # 防止重复添加同一个产品
        if InboundItem.objects.filter(
            inbound_order=order, customer_product_id=customer_product_id,
            inventory_properties=inventory_properties,
        ).exists():
            messages.warning(request, "该产品已存在，请勿重复添加。")
            print("该产品已存在，请勿重复添加。")
            return redirect("inbound_item_create", order_id=order.id)

        InboundItem.objects.create(
            inbound_order=order,
            customer_product_id=customer_product_id,
            quantity=quantity,
            inventory_properties=inventory_properties,
        )

        return redirect("inbound_list")
    # 加载新页面的逻辑
    customer_products = CustomerProduct.objects.filter(customer=order.customer)

    return render(
        request,
        "hello/inbound_item_create.html",
        {
            "order": order,
            "customer_products": customer_products,
            "inventory_property_choices": InboundItem.InventoryProperty.choices,
        },
    )


def inbound_detail(request, order_id):
    _authorize_business(request, "view_inbound_orders")
    order = get_object_or_404(
        InboundOrder.objects.select_related("warehouse", "customer", "created_by", "created_by__wms_profile")
        .filter(warehouse=request.current_warehouse),
        id=order_id,
    )

    item_queryset = order.items.select_related("customer_product").order_by("customer_product__customer_sku", "pk")
    paginator = Paginator(item_queryset, 50)
    items_page = paginator.get_page(request.GET.get("page"))
    items = items_page.object_list
    active_step = {
        InboundStatus.DRAFT: 1,
        InboundStatus.EXPECTED: 1,
        InboundStatus.RECEIVING: 2,
        InboundStatus.SIGNED: 2,
        InboundStatus.COUNTING: 3,
        InboundStatus.COUNTED: 3,
        InboundStatus.PUTAWAYING: 4,
        InboundStatus.PUTAWAYED: 4,
        InboundStatus.CANCELLED: 1,
    }.get(order.status, 1)
    timeline = [
        {"label": "创建", "at": order.created_at, "operator": order.created_by, "done": bool(order.created_at), "index": 1},
        {"label": "签收", "at": order.signed_at, "operator": None, "done": bool(order.signed_at), "index": 2},
        {"label": "清点", "at": order.counting_at, "operator": None, "done": bool(order.counting_at), "index": 3},
        {"label": "上架", "at": order.putaway_at, "operator": None, "done": bool(order.putaway_at), "index": 4},
    ]
    fnsku_count = order.items.exclude(fnsku="").values("fnsku").distinct().count()
    can_receive = False
    can_cancel = order.status in {InboundStatus.DRAFT, InboundStatus.EXPECTED, InboundStatus.RECEIVING} and has_wms_permission(request.user, "edit_inbound_orders")
    return render(
        request,
        "hello/inbound_detail.html",
        {
            "order": order,
            "items": items,
            "items_page": items_page,
            "active_step": active_step,
            "timeline": timeline,
            "fnsku_count": fnsku_count,
            "can_receive": can_receive,
            "can_cancel": can_cancel,
        },
    )


def inbound_import(request):
    from hello.services.wms_permissions import require_wms_permission
    require_wms_permission(request.user, "create_inbound_orders")
    token_key, name_key = "inbound_upload_token", "inbound_upload_filename"
    if request.method == "GET":
        return render(request, "hello/inbound_import.html", {"max_upload_bytes": MAX_UPLOAD_BYTES})
    action = request.POST.get("action", "upload")
    if action == "cancel":
        discard_staged_upload(request.session.pop(token_key, None))
        request.session.pop(name_key, None)
        return redirect("inbound_list")
    if action == "upload":
        discard_staged_upload(request.session.pop(token_key, None))
        request.session.pop(name_key, None)
        token = None
        try:
            upload = request.FILES.get("workbook")
            if not upload:
                raise ValidationError("??? .xlsx ???")
            token, filename = stage_uploaded_file(upload)
            request.session[token_key], request.session[name_key] = token, filename
            preview = precheck_inbound_import(staged_upload_path(token, filename), filename, request.user)
            return render(request, "hello/inbound_import.html", {"preview": preview, "token": token, "max_upload_bytes": MAX_UPLOAD_BYTES})
        except (ValidationError, InboundImportError) as error:
            if token:
                discard_staged_upload(token)
                request.session.pop(token_key, None)
                request.session.pop(name_key, None)
            return render(request, "hello/inbound_import.html", {"upload_error": str(error), "max_upload_bytes": MAX_UPLOAD_BYTES}, status=400)
        except Exception:
            logger.exception("Inbound Excel precheck failed")
            if token:
                discard_staged_upload(token)
                request.session.pop(token_key, None)
                request.session.pop(name_key, None)
            return render(request, "hello/inbound_import.html", {
                "upload_error": "预检查失败，未写入单据或明细；请重新上传或联系管理员查看服务日志。",
                "max_upload_bytes": MAX_UPLOAD_BYTES,
            }, status=400)
    token = request.POST.get("token", "")
    if action == "confirm":
        if not token or token != request.session.get(token_key):
            return render(request, "hello/inbound_import.html", {"upload_error": "?????????????????", "max_upload_bytes": MAX_UPLOAD_BYTES}, status=400)
        filename = request.session.get(name_key, "")
        try:
            preview = precheck_inbound_import(staged_upload_path(token, filename), filename, request.user)
            if preview["error_count"]:
                return render(request, "hello/inbound_import.html", {"preview": preview, "token": token, "max_upload_bytes": MAX_UPLOAD_BYTES}, status=400)
            imported_count = confirm_inbound_import(preview, request.user)
            discard_staged_upload(token)
            request.session.pop(token_key, None)
            request.session.pop(name_key, None)
            if request.GET.get("wms_tab") == "1":
                return render(request, "hello/inbound_import.html", {"success": True, "imported_count": imported_count})
            return redirect("inbound_list")
        except (ValidationError, InboundImportError) as error:
            discard_staged_upload(token)
            request.session.pop(token_key, None)
            request.session.pop(name_key, None)
            return render(request, "hello/inbound_import.html", {"upload_error": str(error), "max_upload_bytes": MAX_UPLOAD_BYTES}, status=400)
        except Exception:
            logger.exception("Inbound Excel import failed")
            discard_staged_upload(token)
            request.session.pop(token_key, None)
            request.session.pop(name_key, None)
            return render(request, "hello/inbound_import.html", {"upload_error": "导入失败，整批数据已回滚；请检查数据后重新预检。", "max_upload_bytes": MAX_UPLOAD_BYTES}, status=400)
    return redirect("inbound_import")


@transaction.atomic
def inbound_cancel(request, order_id):
    _authorize_business(request, "edit_inbound_orders", write=True)
    order = get_object_or_404(InboundOrder.objects.select_for_update().filter(warehouse=request.current_warehouse), pk=order_id)
    if request.method != "POST":
        return redirect("inbound_detail", order_id=order.pk)
    if order.status == InboundStatus.CANCELLED:
        messages.warning(request, "?????????")
    elif order.status not in {InboundStatus.DRAFT, InboundStatus.EXPECTED, InboundStatus.RECEIVING}:
        messages.error(request, "???????????????????")
    else:
        order.status = InboundStatus.CANCELLED
        order.save(update_fields=["status", "updated_at", "updated_by"])
        messages.success(request, "???????")
    return redirect("inbound_detail", order_id=order.pk)


def inventory_list(request):
    _authorize_business(request, "view_inventory_wms")
    custommer_sku = request.GET.get("customer_sku", "")
    product_name = request.GET.get("product_name", "")
    customer_id = request.GET.get("customer_id", "")
    warehouse_id = request.GET.get("warehouse_id", "")
    location_code = request.GET.get("location_code", "")
    status = request.GET.get("status", "")

    inventories = Inventory.objects.filter(location__warehouse=request.current_warehouse)
    customers = Customer.objects.all()
    warehouses = Warehouse.objects.filter(pk=request.current_warehouse.pk)

    if custommer_sku:
        inventories = inventories.filter(customer_product__customer_sku=custommer_sku)
    if product_name:
        inventories = inventories.filter(customer_product__name__icontains=product_name)
    if customer_id:
        inventories = inventories.filter(customer_product__customer=customer_id)
    if warehouse_id:
        inventories = inventories.filter(location__warehouse_id=warehouse_id)
    if location_code:
        inventories = inventories.filter(location__code=location_code)
    if status:
        inventories = inventories.filter(status=status)

    total_quantity = inventories.aggregate(total=Sum("quantity"))["total"] or 0
    paginator = Paginator(inventories.order_by("id"), 20)
    page_obj = paginator.get_page(request.GET.get("page"))
    query_params = request.GET.copy()
    query_params.pop("page", None)

    return render(
        request,
        "hello/inventory_list.html",
        {
            "inventories": page_obj,
            "page_obj": page_obj,
            "paginator": paginator,
            "filter_query": query_params.urlencode(),
            "customer_sku": custommer_sku,
            "product_name": product_name,
            "customer_id": customer_id,
            "customers": customers,
            "warehouse_id": warehouse_id,
            "warehouses": warehouses,
            "location_code": location_code,
            "status": status,
            "status_choices": InventoryStatus.choices,
            "total_quantity": total_quantity,
        },
    )


def _snapshot_warehouses(request):
    warehouses = accessible_warehouses(request.user, include_inactive=True)
    current = getattr(request, "current_warehouse", None)
    return warehouses.filter(pk=current.pk) if current else warehouses.none()


def _snapshot_row_scope(request):
    warehouses = list(_snapshot_warehouses(request))
    scope = Q(warehouse_id__in=[warehouse.pk for warehouse in warehouses])
    for warehouse in warehouses:
        scope |= Q(warehouse__isnull=True) & (
            Q(source_warehouse__iexact=warehouse.code)
            | Q(source_warehouse__iexact=warehouse.name)
            | Q(source_warehouse__iendswith=f"({warehouse.code})")
        )
    return scope


def _visible_snapshots(request):
    visible_rows = InventorySnapshotRow.objects.filter(_snapshot_row_scope(request))
    return InventorySnapshot.objects.filter(rows__in=visible_rows).distinct()


@require_http_methods(["GET", "POST"])
def warehouse_location_locks(request, warehouse_id):
    writing = request.method == "POST"
    warehouse = _authorize_business(
        request, "manage_location_locks" if writing else "view_inventory_wms", write=writing,
    )
    if warehouse.pk != warehouse_id:
        raise PermissionDenied
    if not writing:
        response = JsonResponse(lock_state(warehouse))
        response["Cache-Control"] = "private, no-store"
        return response
    action = request.POST.get("action")
    if action == "unlock_all":
        state = unlock_all_locations(warehouse, request.user, request.POST.get("revision"))
        if state is None:
            return JsonResponse(lock_state(warehouse), status=409)
        return JsonResponse(state)
    if action not in {"lock", "unlock"}:
        return JsonResponse({"error": "无效的库位操作。"}, status=400)
    code = request.POST.get("code", "")
    location = get_object_or_404(Location, warehouse=warehouse, code=code)
    if action == "lock":
        try:
            config = load_layout_config(warehouse.code)
        except VisualizationConfigError:
            return JsonResponse({"error": "当前仓库布局不可用。"}, status=400)
        if not config or (
            code not in lockable_layout_codes(config) and not is_plan_floor_location(config, location)
        ):
            return JsonResponse({"error": "该库位不可锁定。"}, status=400)
    return JsonResponse(change_location_lock(warehouse, location, request.user, action == "lock"))


def warehouse_visualization(request):
    _authorize_business(request, "view_inventory_wms")
    warehouse = request.current_warehouse
    raw_warehouse_match = (
        Q(source_warehouse__iexact=warehouse.code)
        | Q(source_warehouse__iexact=warehouse.name)
        | Q(source_warehouse__iendswith=f"({warehouse.code})")
    )
    visible_rows = InventorySnapshotRow.objects.filter(
        Q(warehouse=warehouse) | (Q(warehouse__isnull=True) & raw_warehouse_match)
    )
    snapshots = InventorySnapshot.objects.filter(rows__in=visible_rows).distinct().order_by("-snapshot_at", "-pk")
    snapshot_choices = list(snapshots.values("pk", "snapshot_no", "snapshot_at"))
    snapshot = None
    payload = None
    selected_id = request.GET.get("snapshot", "").strip()
    if snapshot_choices:
        snapshot = get_object_or_404(snapshots, pk=selected_id) if selected_id else snapshots.first()

    config = None
    layout_error = ""
    try:
        config = load_layout_config(warehouse.code)
        if config is None:
            layout_error = f"当前仓库 {warehouse.code} 尚未配置静态布局。"
    except VisualizationConfigError as error:
        layout_error = str(error)

    if snapshot and config:
        payload = build_snapshot_payload(snapshot, warehouse, config)
    return render(request, "hello/warehouse_visualization.html", {
        "location_locks": lock_state(warehouse),
        "can_manage_location_locks": warehouse.is_active and has_wms_permission(request.user, "manage_location_locks"),
        "warehouse": warehouse,
        "snapshots": snapshot_choices,
        "selected_snapshot": snapshot,
        "payload": payload,
        "layout_config": config,
        "layout_error": layout_error,
    })


def inventory_snapshot_list(request):
    _authorize_business(request, "view_inventory_wms")
    visible_rows = InventorySnapshotRow.objects.filter(_snapshot_row_scope(request))
    snapshots = InventorySnapshot.objects.filter(
        pk__in=visible_rows.order_by().values("snapshot_id")
    ).order_by("-snapshot_at", "-pk")
    date_from = request.GET.get("date_from", "").strip()
    date_to = request.GET.get("date_to", "").strip()
    snapshot_no = request.GET.get("snapshot_no", "").strip()
    warehouse_id = request.GET.get("warehouse", "").strip()
    filter_error = ""
    parsed_from = parse_date(date_from) if date_from else None
    parsed_to = parse_date(date_to) if date_to else None
    if date_from and parsed_from is None:
        filter_error = "开始日期格式无效。"
    if date_to and parsed_to is None:
        filter_error = "结束日期格式无效。"
    if parsed_from and parsed_to and parsed_from > parsed_to:
        filter_error = "开始日期不能晚于结束日期。"
        snapshots = snapshots.none()
    if parsed_from or parsed_to:
        snapshots = snapshots.alias(berlin_snapshot_date=TruncDate("snapshot_at", tzinfo=ZoneInfo("Europe/Berlin")))
        if parsed_from:
            snapshots = snapshots.filter(berlin_snapshot_date__gte=parsed_from)
        if parsed_to:
            snapshots = snapshots.filter(berlin_snapshot_date__lte=parsed_to)
    if snapshot_no:
        snapshots = snapshots.filter(snapshot_no__icontains=snapshot_no)
    if warehouse_id.isdigit():
        current = getattr(request, "current_warehouse", None)
        if current is None or int(warehouse_id) != current.pk:
            snapshots = snapshots.none()
    paginator = Paginator(snapshots, 20)
    page_obj = paginator.get_page(request.GET.get("page"))
    page_obj.object_list = list(page_obj.object_list)
    add_snapshot_totals(page_obj.object_list, visible_rows)
    filters = request.GET.copy()
    filters.pop("page", None)
    return render(request, "hello/inventory_snapshot_list.html", {
        "page_obj": page_obj, "paginator": paginator, "filter_query": filters.urlencode(),
        "date_from": date_from, "date_to": date_to, "snapshot_no": snapshot_no,
        "filter_error": filter_error,
    })


def inventory_snapshot_detail(request, snapshot_id):
    _authorize_business(request, "view_inventory_wms")
    snapshot = get_object_or_404(_visible_snapshots(request), pk=snapshot_id)
    rows = InventorySnapshotRow.objects.filter(
        snapshot=snapshot
    ).filter(_snapshot_row_scope(request)).select_related("warehouse", "location", "customer", "customer_product", "product")
    location = request.GET.get("location", "").strip()
    sku = request.GET.get("sku", "").strip()
    fn_sku = request.GET.get("fn_sku", "").strip()
    stock_property = request.GET.get("stock_property", "").strip()
    customer_id = request.GET.get("customer", "").strip()
    unboxed_limit_raw = request.GET.get("unboxed_lt", "").strip()
    volume_limit_raw = request.GET.get("unboxed_volume_lt", "").strip()
    filter_error = ""
    customers = InventorySnapshotRow.objects.filter(
        snapshot=snapshot
    ).filter(_snapshot_row_scope(request)).exclude(customer_id=None).values(
        "customer_id", "customer__name"
    ).distinct().order_by("customer__name")
    if location:
        rows = rows.filter(source_location__icontains=location)
    if sku:
        rows = rows.filter(source_sku__icontains=sku)
    if fn_sku:
        rows = rows.filter(source_fn_sku__icontains=fn_sku)
    if stock_property in {choice[0] for choice in InboundItem.InventoryProperty.choices}:
        rows = rows.filter(source_stock_property=stock_property)
    if customer_id.isdigit():
        rows = rows.filter(customer_id=customer_id)
    if unboxed_limit_raw:
        if not re.fullmatch(r"\d+", unboxed_limit_raw) or int(unboxed_limit_raw) <= 0:
            filter_error = "未装箱库存数请输入正整数。"
        else:
            rows = rows.filter(source_unboxed_inventory__lt=int(unboxed_limit_raw))

    rows = rows.alias(**snapshot_dimensions())
    unboxed_volume = ExpressionWrapper(
        F("unit_length") * F("unit_width") * F("unit_height")
        * F("source_unboxed_inventory") * Value(Decimal("0.000001")),
        output_field=DecimalField(max_digits=60, decimal_places=9),
    )
    rows = rows.annotate(unboxed_volume=Case(
        When(unit_length__gt=0, unit_width__gt=0, unit_height__gt=0, then=unboxed_volume),
        output_field=DecimalField(max_digits=60, decimal_places=9),
    ))
    if volume_limit_raw:
        try:
            volume_limit = Decimal(volume_limit_raw)
            if not volume_limit.is_finite() or volume_limit <= 0:
                raise InvalidOperation
        except InvalidOperation:
            filter_error = "未装箱库存体积请输入大于 0 的数字。"
        else:
            rows = rows.filter(unboxed_volume__lt=volume_limit)
    rows = rows.order_by("source_location", "pk")
    per_page_options = (20, 50, 100, 200)
    per_page_raw = request.GET.get("per_page", "20").strip()
    per_page = int(per_page_raw) if per_page_raw in {str(option) for option in per_page_options} else 20
    paginator = Paginator(rows, per_page)
    page_obj = paginator.get_page(request.GET.get("page"))
    page_range = paginator.get_elided_page_range(page_obj.number, on_each_side=2, on_ends=1)
    filters = request.GET.copy()
    filters.pop("page", None)
    return render(request, "hello/inventory_snapshot_detail.html", {
        "snapshot": snapshot, "page_obj": page_obj, "paginator": paginator,
        "filter_query": filters.urlencode(), "location_filter": location, "sku_filter": sku,
        "fn_sku_filter": fn_sku, "stock_property_filter": stock_property,
        "customer_filter": customer_id, "customers": customers, "page_range": page_range,
        "inventory_property_choices": InboundItem.InventoryProperty.choices,
        "unboxed_limit_filter": unboxed_limit_raw,
        "volume_limit_filter": volume_limit_raw,
        "per_page": per_page,
        "per_page_options": per_page_options,
        "filter_error": filter_error,
    })


def inventory_snapshot_import(request):
    _authorize_business(request, "view_inventory_wms")
    if request.method == "GET":
        return render(request, "hello/inventory_snapshot_import.html", {"max_upload_bytes": MAX_UPLOAD_BYTES})

    action = request.POST.get("action", "upload")
    if action == "cancel":
        discard_staged_upload(request.session.pop("snapshot_upload_token", None))
        request.session.pop("snapshot_upload_filename", None)
        return redirect("inventory_snapshot_list")

    if action == "confirm":
        token = request.POST.get("token", "")
        if not token or token != request.session.get("snapshot_upload_token"):
            return render(request, "hello/inventory_snapshot_import.html", {
                "max_upload_bytes": MAX_UPLOAD_BYTES,
                "upload_error": "上传预检查已失效，请重新选择文件。",
            }, status=400)
        filename = request.session.get("snapshot_upload_filename", "")
        preview = None
        try:
            path = staged_upload_path(token, filename)
            preview = precheck_snapshot_upload(path, filename)
            if preview["error_count"]:
                return render(request, "hello/inventory_snapshot_import.html", {
                    "preview": preview, "token": token, "max_upload_bytes": MAX_UPLOAD_BYTES,
                    "upload_error": preview["message"],
                }, status=400)
            snapshot, imported_count, already_imported = import_inventory_snapshot(path)
            successful_rows = snapshot.rows.count() if already_imported else imported_count
            discard_staged_upload(token)
            request.session.pop("snapshot_upload_token", None)
            request.session.pop("snapshot_upload_filename", None)
            return render(request, "hello/inventory_snapshot_import.html", {
                "success": True, "snapshot": snapshot, "imported_count": successful_rows,
                "already_imported": already_imported,
            })
        except ValidationError as error:
            return render(request, "hello/inventory_snapshot_import.html", {
                "max_upload_bytes": MAX_UPLOAD_BYTES, "upload_error": " ".join(error.messages),
            }, status=400)
        except SnapshotImportError as error:
            return render(request, "hello/inventory_snapshot_import.html", {
                "max_upload_bytes": MAX_UPLOAD_BYTES, "preview": preview,
                "token": token, "upload_error": str(error),
            }, status=400)
        except Exception:
            discard_staged_upload(token)
            request.session.pop("snapshot_upload_token", None)
            request.session.pop("snapshot_upload_filename", None)
            return render(request, "hello/inventory_snapshot_import.html", {
                "max_upload_bytes": MAX_UPLOAD_BYTES,
                "upload_error": "导入失败，未写入本次快照数据。请检查文件后重试。",
            }, status=400)

    old_token = request.session.pop("snapshot_upload_token", None)
    discard_staged_upload(old_token)
    request.session.pop("snapshot_upload_filename", None)
    upload = request.FILES.get("workbook")
    if upload is None:
        return render(request, "hello/inventory_snapshot_import.html", {
            "max_upload_bytes": MAX_UPLOAD_BYTES, "upload_error": "请选择 .xlsx 文件。",
        }, status=400)
    upload_phase = "temporary staging"
    try:
        token, filename = stage_uploaded_file(upload)
        request.session["snapshot_upload_token"] = token
        request.session["snapshot_upload_filename"] = filename
        path = staged_upload_path(token, filename)
        upload_phase = "workbook precheck"
        preview = precheck_snapshot_upload(path, filename)
        return render(request, "hello/inventory_snapshot_import.html", {
            "preview": preview, "token": token, "max_upload_bytes": MAX_UPLOAD_BYTES,
        })
    except (ValidationError, SnapshotImportError) as error:
        if "token" in locals():
            discard_staged_upload(token)
            request.session.pop("snapshot_upload_token", None)
            request.session.pop("snapshot_upload_filename", None)
        message = " ".join(error.messages) if isinstance(error, ValidationError) else str(error)
        preview = {"filename": locals().get("filename", ""), "row_count": 0, "error_count": 1,
                   "duplicate_count": 0, "warehouse_names": [], "message": message}
        return render(request, "hello/inventory_snapshot_import.html", {
            "preview": preview, "max_upload_bytes": MAX_UPLOAD_BYTES, "upload_error": message,
        }, status=400)
    except Exception as error:
        logger.error(
            "Inventory snapshot upload failed during %s (%s)",
            upload_phase,
            type(error).__name__,
        )
        if "token" in locals():
            discard_staged_upload(token)
            request.session.pop("snapshot_upload_token", None)
            request.session.pop("snapshot_upload_filename", None)
        return render(request, "hello/inventory_snapshot_import.html", {
            "max_upload_bytes": MAX_UPLOAD_BYTES,
            "upload_error": "无法读取该文件，请确认其为有效的领星 .xlsx 工作簿。",
        }, status=400)


def hello_there(request, name):
    now = datetime.now()
    formatted_now = now.strftime("%A, %d %B, %Y at %X")

    # Filter the name argument to letters only using regular expressions. URL arguments
    # can contain arbitrary text, so we restrict to safe characters only.
    match_object = re.match("[a-zA-Z]+", name)

    if match_object:
        clean_name = match_object.group(0)
    else:
        clean_name = "Friend"

    content = "Hello there, " + clean_name + "! It's " + formatted_now
    return HttpResponse(content)
