"""Stage and atomically apply the reviewed subset of a Lingxing SKU catalog."""
from collections import Counter
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import hashlib
import json
import re

from django.db import transaction

from hello.models import Customer, CustomerProduct, CustomerProductFNSKU, Product
from hello.services.lingxing_sku_match import customer_code_index
from hello.services.measurement_display import compact_decimal


FIELDS = {
    "name": ("productName", "商品名称"),
    "oms_length": ("length", "OMS 长（cm）"),
    "oms_width": ("width", "OMS 宽（cm）"),
    "oms_height": ("height", "OMS 高（cm）"),
    "oms_weight": ("weight", "OMS 重量（kg）"),
    "wms_length": ("wmsLength", "WMS 长（cm）"),
    "wms_width": ("wmsWidth", "WMS 宽（cm）"),
    "wms_height": ("wmsHeight", "WMS 高（cm）"),
    "wms_weight": ("wmsWeight", "WMS 重量（kg）"),
}
LABELS = {key: v[1] for key, v in FIELDS.items()} | {"fnskus": "FNSKU"}
PREVIEW_TTL_SECONDS = 15 * 60


class CatalogSaveError(ValueError):
    pass


def _text(value, limit):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    return value if len(value) <= limit else ""


def _metric(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = Decimal(str(value))
        if not n.is_finite() or not 0 < n < Decimal("1000000000"):
            return None
        n = n.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        if not 0 < n < Decimal("1000000000"):
            return None
        return str(n)
    except (InvalidOperation, ValueError):
        return None


def normalize_rows(rows):
    """Keep only the fields this workflow can safely preview and save."""
    cleaned = []
    for row in rows:
        code = _text(row.get("customerCode"), 50).upper()
        sku = _text(row.get("sku"), 100)
        fields = {}
        name = _text(row.get("productName"), 200)
        if name:
            fields["name"] = name
        for field, (source, _) in FIELDS.items():
            if field == "name":
                continue
            prefix = "wms" if field.startswith("wms_") else ""
            linear = not field.endswith("_weight")
            unit_key = ("wmsSizeUnit" if prefix else "sizeUnit") if linear else ("wmsWeightUnit" if prefix else "weightUnit")
            unit = _text(row.get(unit_key), 12).lower()
            if unit == ("cm" if linear else "kg"):
                metric = _metric(row.get(source))
                if metric is not None:
                    fields[field] = metric
        raw = _text(row.get("fnsku"), 10000)
        fnskus = sorted({fnsku for part in re.split("[,，]", raw) if (fnsku := _text(part, 100))})
        # The FNSKU list is append-only; blanks or omitted fields never clear local data.
        cleaned.append({"code": code, "sku": sku, "fields": fields, "fnskus": fnskus})
    return cleaned


def build_plan(rows, lock=False):
    customers = Customer.objects.order_by("pk")
    if lock:
        customers = customers.select_for_update()
    index, names = customer_code_index(customers.values_list("pk", "code", "name"))
    resolved = []
    skipped = Counter()
    for row in rows:
        code, sku = row["code"], row["sku"]
        if not code or not sku:
            skipped["缺少有效的客户代码或 SKU"] += 1
            continue
        ids = index.get(code, set())
        if len(ids) != 1:
            skipped["客户未匹配" if not ids else "客户代码冲突"] += 1
            continue
        resolved.append((next(iter(ids)), row))
    keys = Counter((cid, row["sku"].casefold()) for cid, row in resolved)
    records = CustomerProduct.objects.filter(customer_id__in={cid for cid, _ in resolved}).order_by("pk")
    if lock:
        records = records.select_for_update()
    existing = {}
    objects = {}
    for item in records.prefetch_related("fnskus"):
        existing.setdefault((item.customer_id, item.customer_sku.casefold()), []).append(item)
        objects[item.pk] = item
    changes = []
    unchanged = 0
    for cid, row in resolved:
        sku = row["sku"]
        key = cid, sku.casefold()
        if keys[key] != 1:
            skipped["领星商品重复"] += 1
            continue
        candidates = existing.get(key, [])
        if len(candidates) > 1 or (candidates and candidates[0].customer_sku != sku):
            skipped["本地 SKU 大小写或记录冲突"] += 1
            continue
        obj = candidates[0] if candidates else None
        if obj is None and not row["fields"].get("name"):
            skipped["新商品缺少有效名称"] += 1
            continue
        edits = {}
        old = {}
        for field, value in row["fields"].items():
            before = getattr(obj, field) if obj else None
            if (value if field == "name" else Decimal(value)) != before:
                edits[field] = value
                old[field] = None if before is None else str(before)
        prior_fnsku = sorted(f.fnsku for f in obj.fnskus.all()) if obj else []
        extra = sorted(set(row["fnskus"]) - set(prior_fnsku))
        if obj and not edits and not extra:
            unchanged += 1
            continue
        changes.append(dict(
            product_id=obj.pk if obj else None, customer_id=cid, customer_name=names[cid], sku=sku,
            old=old, fields=edits, old_fnskus=prior_fnsku, add_fnskus=extra,
            version=str(obj.updated_at) if obj else None,
        ))
    changes.sort(key=lambda c: (c["customer_id"], c["sku"]))
    signature = hashlib.sha256(json.dumps(
        [changes, unchanged, dict(skipped)], sort_keys=True, ensure_ascii=False
    ).encode()).hexdigest()
    return dict(changes=changes, unchanged=unchanged, skipped=dict(skipped), signature=signature), objects


def preview_groups(plan):
    result = []
    for key, title in (("create", "新增商品"), ("update", "更新已有商品")):
        rows = []
        for change in plan["changes"]:
            if (change["product_id"] is None) != (key == "create"):
                continue
            deltas = [
                (LABELS[field], change["old"][field], value) if field == "name" else
                (LABELS[field], compact_decimal(change["old"][field]), compact_decimal(value))
                for field, value in change["fields"].items()
            ]
            if change["add_fnskus"]:
                deltas.append(("FNSKU", ", ".join(change["old_fnskus"]),
                               ", ".join(sorted(change["old_fnskus"] + change["add_fnskus"]))))
            rows.append({"customer": change["customer_name"], "sku": change["sku"],
                         "deltas": [{"label": l, "before": b, "after": a} for l, b, a in deltas]})
        result.append({"title": title, "rows": rows})
    return result


@transaction.atomic
def confirm_catalog_save(rows, expected_signature, user):
    plan, objects = build_plan(rows, lock=True)
    if plan["signature"] != expected_signature:
        raise CatalogSaveError("商品或客户数据已变化，请重新拉取并核对预览。")
    created = updated = 0
    for change in plan["changes"]:
        fields = {k: v if k == "name" else Decimal(v) for k, v in change["fields"].items()}
        if change["product_id"] is None:
            base = Product.objects.create(name=fields["name"], weight=0, created_by=user, updated_by=user)
            obj = CustomerProduct.objects.create(
                product=base, customer_id=change["customer_id"], customer_sku=change["sku"],
                created_by=user, updated_by=user, **fields,
            )
            created += 1
        else:
            obj = objects[change["product_id"]]
            for field, value in fields.items():
                setattr(obj, field, value)
            obj.updated_by = user
            obj.save(update_fields=[*fields, "updated_by", "updated_at"])
            updated += 1
        for fnsku in change["add_fnskus"]:
            CustomerProductFNSKU.objects.create(customer_product=obj, fnsku=fnsku, created_by=user, updated_by=user)
    return dict(created=created, updated=updated, unchanged=plan["unchanged"], skipped=sum(plan["skipped"].values()))
