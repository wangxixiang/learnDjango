"""Preflight and transactionally import FBA return workbooks."""
from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import re

from django.db import transaction
from django.utils import timezone

from hello.fba_return_parser import DATE_FIELDS, read_fba_workbook, FBAFileError, OUT, LABEL
from hello.models import Customer, CustomerProduct, FBABoxContent, FBABoxGroup, FBAImportBatch, FBAReturnDocument, FBAReturnItem
from hello.services.lingxing_sku_match import customer_code_index

TERMINAL = {"已出库", "已处理", "已取消"}
STATE_RANK = {
    OUT: {"待处理": 0, "待拣货": 1, "拣货中": 2, "待出库": 3, "已出库": 4, "已取消": 4},
    LABEL: {"待处理": 0, "待拣货": 1, "拣货中": 2, "处理中": 3, "已处理": 4, "已取消": 4},
}


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _customer_map():
    rows = list(Customer.objects.values_list("pk", "code", "name"))
    # Older imports sometimes kept the vendor code in the displayed name.
    index, names = customer_code_index(rows + [(pk, name, name) for pk, code, name in rows if not code])
    by_name = defaultdict(set)
    for pk, _, name in rows:
        by_name[name.strip().casefold()].add(pk)
    return index, names, by_name


def _find_customer(source, index, by_name):
    tokens, _ = customer_code_index([(0, source, source)])
    matches = set().union(*(index.get(token, set()) for token in tokens))
    return matches if matches else by_name.get(source.casefold(), set())


def _warehouse_match(label, warehouse):
    match = re.search(r"[（(]\s*([A-Za-z0-9_-]+)\s*[）)]\s*$", label)
    if match:
        return match.group(1).upper() == warehouse.code.upper()
    return label.casefold() in {warehouse.code.casefold(), warehouse.name.casefold()}


def _to_datetime(w):
    result = datetime.fromisoformat(w)
    return result if timezone.is_aware(result) else timezone.make_aware(result)


def _plans(path, kind, warehouse, lock=False):
    rows, errors, warnings = read_fba_workbook(path, kind)
    index, names, by_name = _customer_map()
    qs = FBAReturnDocument.objects.filter(kind=kind, source_system="LINGXING", warehouse=warehouse)
    if lock:
        qs = qs.select_for_update()
    existing = {x.code: x for x in qs}
    detailed_ids = set(FBABoxGroup.objects.filter(document__in=qs).values_list("document_id", flat=True))
    empty_item_ids = set(FBAReturnItem.objects.filter(document__in=qs).values_list("document_id", flat=True))
    product_index = defaultdict(set)
    for pk, cid, sku in CustomerProduct.objects.values_list("pk", "customer_id", "customer_sku"):
        product_index[(cid, sku.casefold())].add(pk)
    unmatched_products = Counter()
    plans = []
    summary = Counter()
    for rec in rows:
        h = rec["head"]
        code = rec["code"]
        method = rec["method"]
        line = {"code": code, "method": method, "status": h.get("source_status", ""),
                "customer": h.get("source_customer", ""), "boxes": h.get("box_count"),
                "items": h.get("item_count"), "action": "异常", "detail": ""}
        plans.append((line, None))
        if not h.get("source_customer") or not h.get("source_status") or not isinstance(rec["boxes"], list):
            continue  # workbook-level error already reported
        if kind == OUT and not _warehouse_match(h.get("warehouse_label", ""), warehouse):
            errors.append(f"{code}：Excel 仓库与当前工作仓库不一致。")
            continue
        candidates = _find_customer(h["source_customer"], index, by_name)
        if len(candidates) != 1:
            errors.append(f"{code}：客户「{h['source_customer']}」" + ("匹配不唯一。" if candidates else "未匹配。"))
            continue
        cid = next(iter(candidates))
        line["customer"] = names[cid]
        obj = existing.get(code)
        if obj and (obj.customer_id != cid or obj.method != method):
            errors.append(f"{code}：已登记单据的客户或出库方式不同，不能覆盖。")
            continue
        # Empty recipient cells in a subsequent export are not deletions.
        if obj and obj.recipient_info:
            h["recipient_info"] = {**obj.recipient_info, **h.get("recipient_info", {})}
        fingerprint = _digest([cid, rec])
        if obj and obj.payload_sha256 == fingerprint:
            line.update(action="无变化")
            summary["unchanged"] += 1
        elif obj and obj.source_status != h["source_status"] and (
            obj.source_status in TERMINAL or STATE_RANK[kind].get(h["source_status"], -1) < STATE_RANK[kind].get(obj.source_status, -1)
        ):
            line.update(action="跳过", detail=f"不允许状态倒退：{obj.source_status} → {h['source_status']}")
            summary["skipped"] += 1
        elif obj and (obj.pk in detailed_ids and not rec["boxes"]
                      or obj.pk in empty_item_ids and not rec["items"]):
            line.update(action="跳过", detail="本次导出缺少原有的商品或箱明细，保留原记录。")
            summary["skipped"] += 1
        else:
            ids = []
            for product in rec["items"]:
                matches = product_index.get((cid, product["sku"].casefold()), set()) if product["sku"] else set()
                ids.append(next(iter(matches)) if len(matches) == 1 else None)
                if len(matches) != 1:
                    unmatched_products[(h["source_customer"], product["sku"] or product["fnsku"] or product["new_fnsku"])] += 1
            plans[-1] = (line, dict(obj=obj, record=rec, customer_id=cid, digest=fingerprint, product_ids=ids))
            if obj:
                line.update(action="更新", detail=f"状态 {obj.source_status} → {h['source_status']}；件数 {obj.item_count} → {h['item_count']}")
                summary["updated"] += 1
            else:
                line.update(action="新增")
                summary["created"] += 1
    if unmatched_products:
        sample = "、".join(sku for _, sku in list(unmatched_products)[:12])
        warnings.append(f"有 {sum(unmatched_products.values())} 条商品明细未匹配唯一的本地 SKU（如 {sample}）；保留领星原始数据，不自动建商品。")
    preview = {
        "lines": [p[0] for p in plans[:250]], "count": len(rows),
        "errors": errors[:30], "error_count": len(errors), "warnings": warnings[:30],
        "created": summary["created"], "updated": summary["updated"], "unchanged": summary["unchanged"],
        "skipped": summary["skipped"],
    }
    preview["signature"] = _digest([
        (line, None if action is None else [
            action["digest"], str(action["obj"].updated_at) if action["obj"] else None,
            action["product_ids"],
        ]) for line, action in plans
    ])
    return preview, [action for _, action in plans if action is not None]


def precheck_fba(path, kind, warehouse):
    return _plans(path, kind, warehouse)[0]


@transaction.atomic
def confirm_fba(path, filename, kind, warehouse, user, signature, sha256):
    # The current warehouse and import batch are always selected server-side.
    preview, plans = _plans(path, kind, warehouse, lock=True)
    if preview["error_count"] or preview["signature"] != signature:
        raise FBAFileError("数据已变化或仍有错误，请重新预检查。")
    if not plans:
        return preview
    batch = FBAImportBatch.objects.create(
        kind=kind, warehouse=warehouse, filename=filename, sha256=sha256, created_by=user,
        created_count=preview["created"], updated_count=preview["updated"], unchanged_count=preview["unchanged"],
    )
    for plan in plans:
        rec, obj = plan["record"], plan["obj"]
        is_new = obj is None
        if is_new:
            obj = FBAReturnDocument(kind=kind, warehouse=warehouse, method=rec["method"], code=rec["code"],
                                    customer_id=plan["customer_id"], created_by=user)
        local_fields = {"carton_labeled_at", "carton_labeled_by", "carton_labeled_by_id"}
        updated_fields = {"updated_by", "payload_sha256", "last_batch"}
        for k, v in rec["head"].items():
            if k != "warehouse_label" and k not in local_fields:
                setattr(obj, k, _to_datetime(v) if k in DATE_FIELDS else v)
                updated_fields.add(k)
        if is_new or rec["parcels"]:
            obj.parcels = rec["parcels"]
            updated_fields.add("parcels")
        obj.updated_by = user
        obj.payload_sha256, obj.last_batch = plan["digest"], batch
        if is_new:
            obj.save()
        else:
            obj.save(update_fields=updated_fields)
        if not is_new:
            obj.items.all().delete()
            obj.boxes.all().delete()
        FBAReturnItem.objects.bulk_create([
            FBAReturnItem(document=obj, product_id=pk, **line)
            for pk, line in zip(plan["product_ids"], rec["items"])
        ])
        for box in rec["boxes"]:
            group = FBABoxGroup.objects.create(document=obj, **{k: v for k, v in box.items() if k != "items"})
            FBABoxContent.objects.bulk_create([FBABoxContent(box=group, **line) for line in box["items"]])
    return preview
