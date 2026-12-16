from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db.models import Q, Subquery
from django.utils import timezone

from hello.models import InboundItem, InboundStatus, InventorySnapshotRow


def _identifier(value):
    return value.strip().casefold()


def _available_by_product(products, warehouse):
    product_by_key = {
        (product.customer_id, _identifier(product.customer_sku)): product.pk
        for product in products
    }
    warehouse_labels = (
        Q(source_warehouse__iexact=warehouse.code)
        | Q(source_warehouse__iexact=warehouse.name)
        | Q(source_warehouse__iendswith=f"({warehouse.code})")
    )
    warehouse_rows = InventorySnapshotRow.objects.filter(
        Q(warehouse=warehouse) | (Q(warehouse__isnull=True) & warehouse_labels)
    )
    latest_snapshot = warehouse_rows.order_by(
        "-snapshot__snapshot_at", "-snapshot_id"
    ).values("snapshot_id")[:1]
    rows = warehouse_rows.filter(
        snapshot_id=Subquery(latest_snapshot), source_unboxed_inventory__gt=0
    ).filter(
        Q(customer_product_id__in=[product.pk for product in products])
        | Q(customer_id__in={product.customer_id for product in products})
    ).order_by().values_list(
        "customer_id", "customer_product__customer_id", "source_sku",
        "source_location", "source_stock_property", "source_unboxed_inventory",
    )
    totals = Counter()
    seen = set()
    for customer_id, linked_customer_id, sku, location, stock_property, quantity in rows.iterator():
        product_id = product_by_key.get((customer_id or linked_customer_id, _identifier(sku)))
        if product_id is None:
            continue
        # FNSKU aliases may repeat the same stock fact. Separate locations and
        # stock properties still count even when their quantities are identical.
        key = (product_id, _identifier(location), _identifier(stock_property), quantity)
        if key not in seen:
            seen.add(key)
            totals[product_id] += quantity
    return totals


def _in_transit_by_product(product_ids, warehouse):
    berlin = ZoneInfo("Europe/Berlin")
    today = timezone.localdate(timezone=berlin)
    start = datetime.combine(today - timedelta(days=6), time.min, tzinfo=berlin)
    end = datetime.combine(today + timedelta(days=1), time.min, tzinfo=berlin)
    # Fetch all lines of matching orders so another SKU not on this page is
    # never mistaken for a single-SKU order.
    matching_orders = InboundItem.objects.filter(
        customer_product_id__in=product_ids,
        inbound_order__warehouse=warehouse,
        inbound_order__status=InboundStatus.EXPECTED,
        inbound_order__signed_at__isnull=True,
        inbound_order__created_at__gte=start,
        inbound_order__created_at__lt=end,
    ).order_by().values("inbound_order_id")
    lines_by_order = defaultdict(list)
    for order_id, product_id, quantity, expected in InboundItem.objects.filter(
        inbound_order_id__in=Subquery(matching_orders)
    ).order_by().values_list(
        "inbound_order_id", "customer_product_id", "quantity", "expected_return_qty"
    ).iterator():
        lines_by_order[order_id].append((product_id, quantity, expected))

    totals, incomplete_orders = Counter(), Counter()
    for lines in lines_by_order.values():
        order_products = {product_id for product_id, _, _ in lines}
        reported = [expected for _, _, expected in lines if expected is not None]
        if not reported:
            for product_id, quantity, _ in lines:
                if quantity:
                    totals[product_id] += quantity
            incomplete_orders.update(
                {product_id for product_id, quantity, _ in lines if not quantity} & product_ids
            )
        elif len(order_products) == 1:
            # The export repeats the order total; it is attributable only
            # when the entire order is for one SKU.
            totals[next(iter(order_products))] += max(reported)
        elif max(reported) > 0:
            incomplete_orders.update(order_products & product_ids)
    return totals, incomplete_orders


def add_product_stock(products, warehouse):
    if not products:
        return
    if warehouse is None:
        for product in products:
            product.available_stock = product.in_transit_stock = None
        return
    available = _available_by_product(products, warehouse)
    in_transit, incomplete_orders = _in_transit_by_product(
        {product.pk for product in products}, warehouse
    )
    for product in products:
        product.available_stock = available[product.pk]
        product.in_transit_stock = in_transit[product.pk]
        product.in_transit_incomplete_orders = incomplete_orders[product.pk]
