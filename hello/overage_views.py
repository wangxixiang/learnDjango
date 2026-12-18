import json
import re

from django.core.paginator import Paginator
from django.db.models import Exists, OuterRef, Q
from django.http import JsonResponse
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST, require_safe

from hello.models import Customer, CustomerProduct, OverageBalance, OverageMovement
from hello.services.overage_stock import OverageStockError, eligible_locations, move_stock, product_fnskus
from hello.services.warehouse_access import require_current_warehouse
from hello.services.wms_permissions import has_wms_permission, require_wms_permission


VIEW = "view_inventory_wms"
WRITE = "manage_overage_stock"
ACTIVE_BALANCE = Q(good_qty__gt=0) | Q(defective_qty__gt=0)


def _small_text(params, key, limit=100):
    value = params.get(key, "")
    return value.strip()[:limit] if isinstance(value, str) else ""


def _id(value):
    text = str(value)
    return int(text) if re.fullmatch(r"[1-9][0-9]{0,17}", text) else None


def _warehouse(request, writing=False):
    require_wms_permission(request.user, WRITE if writing else VIEW)
    return require_current_warehouse(request, write=writing)


def _filters_for(request):
    filters = {name: _small_text(request.GET, name) for name in ("location", "q", "customer")}
    if not filters["q"]:
        filters["q"] = _small_text(request.GET, "sku") or _small_text(request.GET, "fnsku")
    return filters


def _filter_balances(qs, filters):
    if filters["location"]:
        qs = qs.filter(location__code__icontains=filters["location"])
    if filters["q"]:
        qs = qs.filter(
            Q(customer_product__customer_sku__icontains=filters["q"])
            | Q(fnsku__icontains=filters["q"])
        )
    if filters["customer"]:
        qs = qs.filter(customer_product__customer_id=_id(filters["customer"]))
    return qs.distinct()


@never_cache
@require_safe
def stock_list(request):
    warehouse = _warehouse(request)
    filters = _filters_for(request)
    scope = OverageBalance.objects.filter(location__warehouse=warehouse)
    matching = _filter_balances(scope, filters)
    show = matching.filter(ACTIVE_BALANCE).select_related(
        "location", "customer_product__customer",
    ).order_by(
        "location__code", "customer_product__customer_sku", "fnsku", "pk",
    )
    page = Paginator(show, 20).get_page(request.GET.get("page"))
    original_has_reversal = OverageMovement.objects.filter(reverses_id=OuterRef("pk"))
    movements = OverageMovement.objects.filter(balance_id__in=matching.values("pk")).select_related(
        "balance__location", "balance__customer_product__customer", "actor", "reverses",
    ).annotate(is_reversed=Exists(original_has_reversal)).order_by("-created_at", "-pk")[:20]
    params = request.GET.copy()
    params.pop("page", None)
    return render(request, "hello/overage_stock.html", {
        "warehouse": warehouse,
        "rows": page.object_list,
        "page_obj": page,
        "customers": Customer.objects.filter(
            pk__in=scope.values("customer_product__customer_id"),
        ).order_by("name", "pk"),
        "filters": {**filters, "customer": _id(filters["customer"])},
        "filter_query": params.urlencode(),
        "movements": movements,
        "can_manage": warehouse.is_active and has_wms_permission(request.user, WRITE),
    })


def _product_record(item, fnsku):
    return {
        "id": item.pk,
        "sku": item.customer_sku,
        "name": item.name,
        "customer": item.customer.name,
        "fnsku": fnsku,
    }


def _error(text, status=400):
    return JsonResponse({"ok": False, "error": text}, status=status)


@never_cache
@require_safe
def stock_lookup(request):
    warehouse = _warehouse(request, writing=True)
    sku = _small_text(request.GET, "sku")
    action = _small_text(request.GET, "action")
    if not sku or action not in ("IN", "OUT"):
        return _error("请扫描 SKU 或 FNSKU。")
    matches = CustomerProduct.objects.filter(
        Q(customer_sku__iexact=sku) | Q(fnskus__fnsku__iexact=sku),
    ).select_related("customer").prefetch_related("fnskus").distinct().order_by(
        "customer__name", "customer_sku", "pk",
    )
    chosen = _id(request.GET.get("customer_product"))
    chosen_fnsku = _small_text(request.GET, "fnsku").upper() if "fnsku" in request.GET else None
    if chosen:
        matches = matches.filter(pk=chosen)
    items = list(matches[:61])
    candidates = []
    for item in items:
        registered = product_fnskus(item)
        if item.customer_sku.casefold() == sku.casefold():
            codes = registered or [""]
        elif sku.upper() in registered:
            codes = [sku.upper()]
        else:
            continue
        candidates.extend((item, code) for code in codes if chosen_fnsku is None or code == chosen_fnsku)
    if not candidates:
        return _error("未找到匹配商品，请核对 SKU 或 FNSKU。", status=404)
    if len(items) > 60 or len(candidates) > 60:
        return _error("匹配的商品或 FNSKU 过多，请扫描更精确的编码。")
    products = [_product_record(item, code) for item, code in candidates]
    if len(products) != 1:
        return JsonResponse({"products": products, "product": None, "locations": []})

    product, resolved_fnsku = candidates[0]
    slots = list(eligible_locations(warehouse).filter(manual_lock__isnull=True).order_by("-priority", "code"))
    occupied = OverageBalance.objects.filter(location_id__in=[location.pk for location in slots]).filter(ACTIVE_BALANCE)
    same = {b.location_id: b for b in occupied.filter(customer_product=product, fnsku=resolved_fnsku)}
    locations = []
    for location in slots:
        balance = same.get(location.pk)
        if action == "OUT" and balance is None:
            continue
        locations.append({
            "code": location.code,
            "good_qty": balance.good_qty if balance else 0,
            "defective_qty": balance.defective_qty if balance else 0,
        })
    return JsonResponse({
        "products": products,
        "product": products[0],
        "locations": locations,
        "unassigned_balance": bool(resolved_fnsku and action == "OUT" and occupied.filter(customer_product=product, fnsku="").exists()),
    })


def _quantity(value):
    text = str(value)
    if not re.fullmatch(r"[0-9]{1,9}", text):
        raise ValueError
    return int(text)


@never_cache
@require_POST
def stock_movement(request):
    warehouse = _warehouse(request, writing=True)
    if request.content_type == "application/json":
        try:
            params = json.loads(request.body)
        except (UnicodeDecodeError, ValueError):
            return _error("请求格式不正确。")
        if not isinstance(params, dict):
            return _error("请求格式不正确。")
    else:
        params = request.POST

    action = _small_text(params, "action")
    request_id = _small_text(params, "request_id")
    try:
        if action == "REVERSE":
            source = OverageMovement.objects.filter(
                pk=_id(params.get("reverses")), balance__location__warehouse=warehouse,
            ).select_related("balance__location", "balance__customer_product").first()
            if source is None:
                return _error("找不到当前仓的原流水。", status=404)
            location = source.balance.location.code
            product = source.balance.customer_product
            good = defective = 0
        elif action in ("IN", "OUT"):
            source = None
            location = _small_text(params, "location").upper()
            product = CustomerProduct.objects.filter(pk=_id(params.get("customer_product"))).first()
            if product is None:
                return _error("请重新扫描并确认商品。")
            try:
                good = _quantity(params.get("good_qty", 0))
                defective = _quantity(params.get("defective_qty", 0))
            except ValueError:
                return _error("件数必须是非负整数。")
        else:
            return _error("不支持的盘盈操作。")
        movement = move_stock(
            warehouse, request.user, location, product, action,
            good, defective, request_id, reverses=source, fnsku=_small_text(params, "fnsku"),
        )
    except OverageStockError as exc:
        return _error(str(exc), status=409)
    label = f"撤销{source.get_action_display()}" if source is not None else {"IN": "盘盈上架", "OUT": "盘盈下架"}[action]
    return JsonResponse({
        "ok": True, "movement_id": movement.pk,
        "message": f"{label}成功：{location} · {product.customer_sku}。",
    })
