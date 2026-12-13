"""Validated, two phase import for FBA return inbound workbooks."""
from __future__ import annotations

from datetime import datetime, date, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
import re
import zipfile

from django.db import transaction
from django.utils import timezone

from hello.models import Customer, CustomerProduct, InboundItem, InboundOrder, InboundStatus, Warehouse
from hello.snapshot_import import _workbook_rows
from hello.snapshot_uploads import _validate_xlsx_container, safe_upload_name
from hello.services.warehouse_access import accessible_warehouses


class InboundImportError(ValueError):
    pass


# English prefixes distinguish the required fields from duplicate Unit columns.
HEADER_KEYS = {
    "Warehouse/": "warehouse", "Client/": "customer",
    "Removal inbound No./": "code", "Status/": "status",
    "Order ID/": "fba_order_id", "Remark/": "remark",
    "Tracking No./": "tracking_no", "Shipping carrier/": "shipping_carrier",
    "Signing time/": "signed_at", "Receiving time/": "counting_at",
    "Putaway time/": "putaway_at", "FNSKU": "fnsku", "SKU": "sku",
    "Number of returned goods/": "expected_return_qty",
    "Receive Qty/": "received_qty", "Putaway Qty/": "putaway_qty",
    "Inventory Properties/": "inventory_properties",
}
REQUIRED = set(HEADER_KEYS.values())
STATUS_MAP = {
    "草稿": InboundStatus.DRAFT, "Draft": InboundStatus.DRAFT,
    "待入库": InboundStatus.EXPECTED, "预计到货": InboundStatus.EXPECTED,
    "待清点": InboundStatus.SIGNED, "已签收": InboundStatus.SIGNED,
    "清点中": InboundStatus.COUNTING, "待上架": InboundStatus.COUNTED,
    "上架中": InboundStatus.PUTAWAYING, "已上架": InboundStatus.PUTAWAYED,
    "已取消": InboundStatus.CANCELLED,
}


def _text(value):
    return "" if value is None else str(value).strip()


def _number(value, row, field, errors):
    if value in (None, ""):
        return None
    try:
        number = Decimal(str(value))
        if not number.is_finite() or number != number.to_integral_value() or number < 0:
            raise InvalidOperation
        return int(number)
    except (InvalidOperation, ValueError):
        errors.append(f"第 {row} 行 {field}：必须是非负整数或空值。")
        return None


def _date(value, row, field, errors):
    if value in (None, ""):
        return None
    try:
        if isinstance(value, datetime):
            parsed = value
        elif isinstance(value, date):
            parsed = datetime.combine(value, time.min)
        elif isinstance(value, (int, float, Decimal)):
            parsed = datetime(1899, 12, 30) + timedelta(days=float(value))
        else:
            raw = str(value).strip()
            iso_value = raw.replace(" UTC", "")
            try:
                parsed = datetime.fromisoformat(iso_value)
            except ValueError:
                parsed = None
                for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d"):
                    try:
                        parsed = datetime.strptime(raw, fmt)
                        break
                    except ValueError:
                        pass
            if parsed is None:
                raise ValueError
        if timezone.is_naive(parsed):
            parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
        return parsed
    except (ValueError, OverflowError, TypeError):
        errors.append(f"第 {row} 行 {field}：无效时间 {value!r}。")
        return None


def read_inbound_rows(path):
    _validate_xlsx_container(path)
    try:
        with zipfile.ZipFile(path) as archive:
            rows = iter(_workbook_rows(archive))
            headers = next(rows, None)
            if not headers:
                raise InboundImportError("工作簿为空。")
            keys = {}
            for index, header in enumerate(headers):
                label = _text(header)
                if not label:
                    continue
                for prefix, key in HEADER_KEYS.items():
                    if (label == prefix if key == "fnsku" else label.startswith(prefix)):
                        if key in keys:
                            raise InboundImportError(f"表头 {prefix} 重复。")
                        keys[key] = index
                        break
            missing = REQUIRED - keys.keys()
            if missing:
                raise InboundImportError("缺少必需表头字段：" + ", ".join(sorted(missing)))
            parsed = []
            for row_no, values in enumerate(rows, start=2):
                values += [None] * max(0, len(headers) - len(values))
                if not any(v not in (None, "") for v in values):
                    continue
                parsed.append((row_no, {key: values[idx] for key, idx in keys.items()}))
            if not parsed:
                raise InboundImportError("工作簿没有明细数据行。")
            return parsed
    except zipfile.BadZipFile as error:
        raise InboundImportError("文件不是有效的 .xlsx 工作簿。") from error


def precheck_inbound_import(path, filename, user):
    safe_upload_name(filename)
    rows = read_inbound_rows(path)
    errors, warnings, prepared = [], [], []
    warehouse_qs = accessible_warehouses(user)
    accessible_ids = set(warehouse_qs.values_list("pk", flat=True))
    warehouse_cache, customer_cache = {}, {}
    for _row_no, data in rows:
        warehouse_text, customer_text = _text(data["warehouse"]), _text(data["customer"])
        if warehouse_text not in warehouse_cache:
            warehouse_cache[warehouse_text] = reference_matches(warehouse_qs, warehouse_text) if warehouse_text else []
        if customer_text not in customer_cache:
            customer_cache[customer_text] = reference_matches(Customer.objects.all(), customer_text) if customer_text else []
    customer_ids = {matches[0].pk for matches in customer_cache.values() if len(matches) == 1}
    sku_index, fnsku_index = {}, {}
    products = CustomerProduct.objects.filter(customer_id__in=customer_ids).prefetch_related("fnskus")
    for product in products:
        sku_index.setdefault((product.customer_id, product.customer_sku), []).append(product)
        for fnsku_record in product.fnskus.all():
            fnsku_index.setdefault((product.customer_id, fnsku_record.fnsku), []).append(product)
    codes = {_text(data["code"]) for _row_no, data in rows if _text(data["code"])}
    existing_orders = {order.code: order for order in InboundOrder.objects.filter(code__in=codes).select_related("warehouse")}
    existing_items = set(InboundItem.objects.filter(inbound_order__code__in=codes).values_list(
        "inbound_order__code", "customer_product_id", "inventory_properties"
    ))
    seen_orders, seen_items, order_signatures = set(), set(), {}
    counts = {"new_orders": 0, "updated_orders": 0, "new_items": 0, "updated_items": 0}
    for row_no, data in rows:
        row_errors = []
        code = _text(data["code"])
        if not code:
            row_errors.append(f"第 {row_no} 行单号不能为空。")
        status_text = _text(data["status"])
        status = STATUS_MAP.get(status_text)
        if status is None:
            row_errors.append(f"第 {row_no} 行状态无法识别：{status_text!r}。")
        warehouse_text, customer_text = _text(data["warehouse"]), _text(data["customer"])
        warehouses = warehouse_cache[warehouse_text]
        customers = customer_cache[customer_text]
        if len(warehouses) != 1:
            row_errors.append(f"第 {row_no} 行仓库 {warehouse_text!r} 匹配到 {len(warehouses)} 条记录。")
        if len(customers) != 1:
            row_errors.append(f"第 {row_no} 行客户 {customer_text!r} 匹配到 {len(customers)} 条记录。")
        product = None
        fnsku, sku = _text(data["fnsku"]), _text(data["sku"])
        inventory_properties = _text(data["inventory_properties"])
        if inventory_properties not in InboundItem.InventoryProperty.values:
            row_errors.append(
                f"第 {row_no} 行库存属性无效：{inventory_properties!r}；只允许“正品”或“次品”。"
            )
        if len(customers) == 1:
            fnsku_products = {p.pk for p in fnsku_index.get((customers[0].pk, fnsku), [])} if fnsku else None
            sku_products = {p.pk for p in sku_index.get((customers[0].pk, sku), [])} if sku else None
            products_by_id = [matches for matches in (fnsku_products, sku_products) if matches is not None]
            if not products_by_id:
                row_errors.append(f"第 {row_no} 行客户商品需要 FNSKU 或 SKU。")
            else:
                matched_ids = set.intersection(*products_by_id)
                reason = None
                if fnsku_products is not None and not fnsku_products:
                    reason = "FNSKU 未匹配到该客户商品"
                elif sku_products is not None and not sku_products:
                    reason = "SKU 未匹配到该客户商品"
                elif len(matched_ids) == 0:
                    reason = "FNSKU 与 SKU 指向不同商品"
                elif any(len(matches) != 1 for matches in products_by_id) or len(matched_ids) != 1:
                    reason = "标识匹配不唯一"
                if reason:
                    row_errors.append(f"第 {row_no} 行客户 {customer_text!r} 的 FNSKU={fnsku!r}、SKU={sku!r}：{reason}。")
                else:
                    product_id = next(iter(matched_ids))
                    index = sku_index if sku else fnsku_index
                    identifier = sku if sku else fnsku
                    product = next(p for p in index[(customers[0].pk, identifier)] if p.pk == product_id)
        item_key = (code, product.pk, inventory_properties) if code and product else None
        if item_key and item_key in seen_items:
            row_errors.append(f"第 {row_no} 行商品在单据 {code!r} 中重复。")
        if item_key:
            seen_items.add(item_key)
        normalized = {key: _text(data[key]) for key in ("fba_order_id", "remark", "tracking_no", "shipping_carrier")}
        for key in ("signed_at", "counting_at", "putaway_at"):
            normalized[key] = _date(data[key], row_no, key, row_errors)
        quantities = {key: _number(data[key], row_no, key, row_errors) for key in ("expected_return_qty", "received_qty", "putaway_qty")}
        existing = existing_orders.get(code)
        if existing and existing.warehouse_id not in accessible_ids:
            row_errors.append(f"第 {row_no} 行已有单据 {code!r} 关联了无权访问的仓库。")
        if code and len(warehouses) == 1 and len(customers) == 1:
            signature = (getattr(warehouses[0], "pk", None), getattr(customers[0], "pk", None), status,
                         tuple(normalized[field] for field in ("fba_order_id", "remark", "tracking_no", "shipping_carrier", "signed_at", "counting_at", "putaway_at")))
            if code in order_signatures and order_signatures[code] != signature:
                row_errors.append(f"第 {row_no} 行单据 {code!r} 的主单字段与同工作簿其他行不一致。")
            else:
                order_signatures[code] = signature
        if code not in seen_orders:
            seen_orders.add(code)
            if existing:
                counts["updated_orders"] += 1
            else:
                counts["new_orders"] += 1
        if existing:
            if product:
                counts["updated_items" if (code, product.pk, inventory_properties) in existing_items else "new_items"] += 1
        else:
            if product:
                counts["new_items"] += 1
        errors.extend(row_errors)
        prepared.append({"row": row_no, "code": code, "status": status, "fnsku": fnsku,
                         "inventory_properties": inventory_properties,
                         "warehouse": warehouses[0] if len(warehouses)==1 else None,
                         "customer": customers[0] if len(customers)==1 else None, "product": product,
                         "fields": normalized, "quantities": quantities, "error_count": len(row_errors)})
    return {"filename": filename, "row_count": len(rows), **counts, "errors": errors[:500], "warnings": warnings,
            "error_count": len(errors), "errors_truncated": len(errors) > 500, "prepared": prepared}


def models_q(text, *fields):
    from django.db.models import Q
    if len(fields) == 0:
        fields = ("code", "name")
    query = Q()
    for field in fields:
        query |= Q(**{field: text})
    return query


def reference_matches(queryset, text):
    """Match a name/code, including exports formatted as Name (CODE)."""
    values = {text}
    wrapped = re.fullmatch(r"\s*(.*?)\s*\(([^()]*)\)\s*", text)
    code = None
    if wrapped:
        name, code = (part.strip() for part in wrapped.groups())
        values.update(part for part in (name, code) if part)
    from django.db.models import Q
    query = Q()
    for value in values:
        query |= Q(code=value) | Q(name=value)
    if code:
        # Some customer masters retain their legacy combined label in `code`.
        query |= Q(code__icontains=code)
    return list(queryset.filter(query).distinct())


@transaction.atomic
def confirm_inbound_import(preview, user):
    if preview["error_count"]:
        raise InboundImportError("預檢存在错误，不能确认导入。")
    for row in preview["prepared"]:
        order, created = InboundOrder.objects.select_for_update().get_or_create(
            code=row["code"], defaults={"warehouse": row["warehouse"], "customer": row["customer"], "status": row["status"], **row["fields"]})
        if not created:
            for field, value in {"warehouse": row["warehouse"], "customer": row["customer"], "status": row["status"], **row["fields"]}.items():
                setattr(order, field, value)
            order.save()
        product = row["product"]
        item = InboundItem.objects.select_for_update().filter(
            inbound_order=order,
            customer_product=product,
            inventory_properties=row["inventory_properties"],
        ).first()
        if not item:
            item = InboundItem(
                inbound_order=order,
                customer_product=product,
                fnsku=row["fnsku"],
                inventory_properties=row["inventory_properties"],
                quantity=0,
            )
        else:
            item.fnsku = row["fnsku"]
        for field, value in row["quantities"].items():
            setattr(item, field, value)
        item.save()
    return len(preview["prepared"])
