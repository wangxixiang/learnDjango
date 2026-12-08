import re
import logging

logger = logging.getLogger(__name__)
from django.contrib import messages
from django.shortcuts import render, redirect
from django.utils.timezone import datetime
from django.http import HttpResponse, request
from django.db import transaction
from django.db.models import Count, Sum
from django.core.paginator import Paginator
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.dateparse import parse_date
from hello.business_security import _authorize_business
from hello.services.wms_permissions import has_wms_permission

from hello.models import (
    Inventory,
    InventoryTransactionSource,
    InventoryTransactionType,
    Location,
    Warehouse,
    InventoryStatus,
    InboundOrderStatus,
    InboundStatus,
    InboundOrder,
    Customer,
    CustomerProduct,
    InboundItem,
    InventoryTransaction,
)
from hello.services.operation_log import create_operation_log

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
@transaction.atomic
def inbound_receive(request, order_id):
    try:
        _authorize_business(request, "receive_inbound_orders", write=True)
        order = get_object_or_404(InboundOrder.objects.filter(warehouse=request.current_warehouse), id=order_id)
        before_state={"status": order.status, "warehouse_id": order.warehouse_id}

        if request.method != "POST":
            return redirect("inbound_detail", order_id=order.id)
        # 防止重复收货，只有草稿状态的订单才能收货
        if order.status != InboundOrderStatus.DRAFT:
            messages.warning(request, "该入库单已处理，不能重复收货。")
            return redirect("inbound_detail", order_id=order.id)

        items = order.items.all()
        items_count = 0
        total_quantity = 0
        # Older warehouses may not have had the receiving location created.
        # Create it atomically so a valid receipt can still be completed.
        location, _ = Location.objects.get_or_create(
            warehouse=order.warehouse,
            code="RECEIVING-01",
        )
        for item in items:
            items_count += 1
            total_quantity += item.quantity

            # 查询或者新增
            inventory, created = Inventory.objects.get_or_create(
                location_id=location.id,
                customer_product=item.customer_product,
                status=InventoryStatus.AVAILABLE,
                defaults={
                    "quantity": 0,
                },
            )

            inventory.quantity += item.quantity
            inventory.save()
            InventoryTransaction.objects.create(
                customer_product=item.customer_product,
                quantity=item.quantity,
                # 使用枚举类型，避免魔法数字
                type=InventoryTransactionType.INBOUND,
                source=InventoryTransactionSource.INBOUND_ORDER,
                source_foreign_id=order.id,
                location_id=location.id,
            )

        order.status = InboundOrderStatus.RECEIVED
        order.save()
        create_operation_log(
            operation_type="INBOUND_RECEIVE",
            module="INBOUND",
            object_type="InboundOrder",
            object_id=order.id,
            object_code=order.code,
            description="完成入库收货",
            operator=request.user if request.user.is_authenticated else None,
            details={"items_count": items_count, "total_quantity": total_quantity},
            before_state=before_state,
            after_state={"status": order.status, "warehouse_id": order.warehouse_id},
            scope_type="WAREHOUSE",
            warehouse_ids=[order.warehouse_id],
        )
        messages.success(
            request,
            f"入库单 {order.code} 已收货成功！",
        )
        return redirect("inbound_detail", order_id=order.id)
    except Exception:
        logger.exception("Error while receiving inbound order %s", order_id)
        raise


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

    inbound_orders = InboundOrder.objects.filter(warehouse=request.current_warehouse).select_related(
        "customer", "created_by", "created_by__wms_profile"
    ).annotate(
        # 好简洁呀，这么简单就加了两个字段，一个是从表的条数，一个是从表某个字段的求和
        item_count=Count("items"),
        total_quantity=Sum("items__quantity"),
    ).order_by("-id")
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
    query_params = request.GET.copy()
    query_params.pop("page", None)
    query_params["page_size"] = str(page_size)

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
        },
    )


@transaction.atomic
def inbound_create(request):
    _authorize_business(request, "create_inbound_orders", write=True)
    customers = Customer.objects.all().order_by("name")
    products = CustomerProduct.objects.select_related("product", "customer").order_by("customer__name", "customer_sku")
    errors = []
    code = ""
    customer_id = ""
    item_rows = [{"customer_product": "", "quantity": ""}]

    if request.method == "POST":
        code = request.POST.get("code", "").strip()
        customer_id = request.POST.get("customer", "")
        product_ids = request.POST.getlist("customer_product")
        quantities = request.POST.getlist("quantity")
        row_count = max(len(product_ids), len(quantities), 1)
        item_rows = [
            {
                "customer_product": product_ids[index] if index < len(product_ids) else "",
                "quantity": quantities[index] if index < len(quantities) else "",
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
                if product.pk in selected_products:
                    errors.append(f"商品 {product.customer_sku} 重复，请合并到同一行。")
                    continue
                try:
                    quantity = int(quantity_text)
                except (TypeError, ValueError):
                    errors.append(f"第 {index} 行数量必须是正整数。")
                    continue
                if quantity <= 0:
                    errors.append(f"第 {index} 行数量必须大于 0。")
                    continue
                selected_products.add(product.pk)
                cleaned_items.append((product, quantity))
        if not cleaned_items:
            errors.append("请至少添加一条有效商品明细。")

        if not errors:
            order = InboundOrder.objects.create(
                code=code,
                customer=customer,
                warehouse=request.current_warehouse,
            )
            InboundItem.objects.bulk_create([
                InboundItem(inbound_order=order, customer_product=product, quantity=quantity)
                for product, quantity in cleaned_items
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
        if order.status == InboundOrderStatus.RECEIVED:
            messages.warning(request, "该入库单已收货，不能再添加新的入库明细。")
            return redirect("inbound_item_create", order_id=order.id)
        customer_product_id = request.POST.get("customer_product")
        quantity = request.POST.get("quantity")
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
            inbound_order=order, customer_product_id=customer_product_id
        ).exists():
            messages.warning(request, "该产品已存在，请勿重复添加。")
            print("该产品已存在，请勿重复添加。")
            return redirect("inbound_item_create", order_id=order.id)

        InboundItem.objects.create(
            inbound_order=order,
            customer_product_id=customer_product_id,
            quantity=quantity,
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
        },
    )


def inbound_detail(request, order_id):
    _authorize_business(request, "view_inbound_orders")
    order = get_object_or_404(InboundOrder.objects.filter(warehouse=request.current_warehouse), id=order_id)

    items = order.items.all()
    can_receive = (order.status == InboundOrderStatus.DRAFT and has_wms_permission(request.user, "receive_inbound_orders"))
    return render(
        request,
        "hello/inbound_detail.html",
        {
            "order": order,
            "items": items,
            "can_receive": can_receive,
        },
    )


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
