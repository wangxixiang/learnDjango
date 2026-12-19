"""Allocate physical cartons to outbound truck loads without changing source orders."""
import json
from datetime import date, datetime
from hashlib import sha256
from uuid import UUID

from django.db import IntegrityError, OperationalError, transaction
from django.db.models import F, Prefetch
from django.db.models.functions import Upper

from hello.services.measurement_display import compact_measurement_in_column

from hello.models import (
    FBABoxGroup, FBAReturnDocument, OutboundLoading, OutboundLoadingCarton,
    OutboundLoadingLine, OutboundLoadingSequence,
)

MAX_ORDERS = 250
MAX_QTY = 1_000_000_000


class LoadingError(ValueError):
    """A validation failure displayable to the operator."""


def _digest(obj):
    return sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _scope(warehouse):
    return FBAReturnDocument.objects.filter(
        warehouse=warehouse, kind=FBAReturnDocument.Kind.OUTBOUND,
    )


def _read_related(qs):
    return qs.prefetch_related(
        Prefetch("boxes", FBABoxGroup.objects.order_by("code").prefetch_related("items")),
        "loading_lines__cartons",
    )


def _valid_total(value):
    return isinstance(value, int) and not isinstance(value, bool) and 0 < value <= MAX_QTY


def _source_cartons(order):
    source_groups = []
    for group in sorted(order.boxes.all(), key=lambda box: box.code):
        contents = [list(row) for row in sorted(
            (item.sku, item.fnsku, item.new_fnsku, item.per_box) for item in group.items.all()
        )]
        pieces = sum(item[3] for item in contents)
        source_groups.append({
            "id": group.code, "number": group.code, "dimensions": group.size,
            "count": group.count, "pieces": pieces, "contents": contents,
        })
    group_box_count = sum(g["count"] for g in source_groups)
    group_pieces = sum(g["count"] * g["pieces"] for g in source_groups)
    complete = (
        bool(source_groups)
        and _valid_total(group_box_count)
        and _valid_total(group_pieces)
        and group_pieces == order.item_count
        and (order.box_count is None or group_box_count == order.box_count)
        and all(_valid_total(g["count"]) and _valid_total(g["pieces"]) for g in source_groups)
    )
    totals = (group_box_count, group_pieces) if complete else (order.box_count, order.item_count)
    if not all(_valid_total(v) for v in totals):
        raise LoadingError("缺少可信的箱数或件数，不能匹配装车。")
    signature = _digest([totals, complete, source_groups])
    return source_groups, totals, complete, signature


def historical_full_load(line):
    if line.is_full_load is not None:
        return line.is_full_load
    try:
        _, totals, _, signature = _source_cartons(line.order)
    except LoadingError:
        return None
    if line.source_signature != signature:
        return None
    return (line.box_count, line.pieces) == totals


def loading_carton_totals(line):
    cartons = list(line.cartons.all())
    current_counts = {group.code: group.count for group in line.order.boxes.all()}
    for carton in cartons:
        carton.display_source_box_count = current_counts.get(carton.carton_number)
    return cartons


def _order_state(order):
    if order.cancelled_at or order.source_status.strip() == "已取消":
        raise LoadingError("出库单已取消。")
    source_groups, totals, complete, signature = _source_cartons(order)
    remaining = {group["id"]: dict(group, total_count=group["count"]) for group in source_groups} if complete else {}
    used_boxes = used_pieces = 0
    existing = list(order.loading_lines.all())
    for line in existing:
        if line.source_signature != signature:
            raise LoadingError("原出库单装箱数据在装车后已变更，请先核对，不自动分配。")
        used_boxes += line.box_count
        used_pieces += line.pieces
        for carton in line.cartons.all():
            if carton.carton_number not in remaining:
                raise LoadingError("历史装车箱规与当前装箱数据不一致。")
            remaining[carton.carton_number]["count"] -= carton.count
    if any(group["count"] < 0 for group in remaining.values()):
        raise LoadingError("已装箱数超过原单装箱记录，请先核对。")
    boxes, pieces = totals[0] - used_boxes, totals[1] - used_pieces
    if not boxes and not pieces:
        raise LoadingError("出库单已装完。")
    if boxes <= 0 or pieces <= 0 or (existing and not complete):
        raise LoadingError("装车历史与原单箱数或件数不一致，请先核对。")
    available = {key: value for key, value in remaining.items() if value["count"]}
    if complete and (boxes != sum(g["count"] for g in available.values())
                     or pieces != sum(g["count"] * g["pieces"] for g in available.values())):
        raise LoadingError("装车历史与装箱明细不一致，请先核对。")
    return {
        "id": order.pk, "number": order.code, "box_count": boxes, "pieces": pieces,
        "can_split": complete, "groups": available, "signature": signature, "original_totals": totals,
        "version": _digest([signature, boxes, pieces, [(k, v["count"]) for k, v in available.items()]]),
    }


def match_orders(warehouse, order_numbers):
    if isinstance(order_numbers, str):
        order_numbers = order_numbers.splitlines()
    if not isinstance(order_numbers, (list, tuple)) or len(order_numbers) > 2000:
        raise LoadingError("每次最多匹配 250 张出库单。")
    if any(not isinstance(value, str) or len(value.strip()) > 100 for value in order_numbers):
        raise LoadingError("出库单号格式无效。")
    numbers = list(dict.fromkeys(value.strip().upper() for value in order_numbers if value.strip()))
    if len(numbers) > MAX_ORDERS:
        raise LoadingError("每次最多匹配 250 张出库单。")
    matched = {}
    for order in _read_related(_scope(warehouse).annotate(code_upper=Upper("code")).filter(code_upper__in=numbers)):
        matched.setdefault(order.code.upper(), []).append(order)
    results, issues = [], []
    for number in numbers:
        candidates = matched.get(number, [])
        if len(candidates) != 1:
            issues.append({
                "number": number,
                "message": "出库单号对应多条记录，请先核对。" if candidates else "当前仓库找不到此出库单。",
            })
            continue
        try:
            state = _order_state(candidates[0])
        except LoadingError as exc:
            issues.append({"number": number, "message": str(exc)})
            continue
        carton_rows = [
            {**{key: value for key, value in group.items() if key != "contents"},
             "dimensions_display": compact_measurement_in_column(group["dimensions"], "cm")}
            for group in state.pop("groups").values()
        ]
        state.pop("signature")
        state.pop("original_totals")
        results.append({**state, "cartons": carton_rows})
    return {"orders": results, "issues": issues}


def _text(value, label, limit):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > limit:
        raise LoadingError(f"请填写有效的{label}。")
    return value.strip()


def _pk(value):
    if type(value) is not int or not 0 < value <= 2**63 - 1:
        raise LoadingError("出库单选择无效，请重新匹配。")
    return value


def _selection(data):
    if not isinstance(data, list) or not 1 <= len(data) <= MAX_ORDERS:
        raise LoadingError("请选择 1 到 250 张出库单。")
    selected = {}
    for line in data:
        if not isinstance(line, dict):
            raise LoadingError("装车明细格式无效。")
        order_id = _pk(line.get("order_id"))
        if order_id in selected:
            raise LoadingError("同一张出库单不能在一车重复添加。")
        version = line.get("version")
        if version is not None and (not isinstance(version, str) or len(version) != 64):
            raise LoadingError("装车数据已失效，请重新匹配。")
        groups = line.get("groups")
        if groups is None:
            selected[order_id] = (version, None)
            continue
        if not isinstance(groups, list) or not 1 <= len(groups) <= 1000:
            raise LoadingError("请选择每个箱规本次装车的箱数。")
        counts = {}
        for group in groups:
            if not isinstance(group, dict):
                raise LoadingError("装车箱规格式无效。")
            group_id, qty = group.get("id"), group.get("count")
            if not isinstance(group_id, str) or len(group_id) > 120 or group_id in counts or not _valid_total(qty):
                raise LoadingError("箱规或箱数无效，请重新选择。")
            counts[group_id] = qty
        selected[order_id] = (version, counts)
    return selected


def _allocate(state, counts):
    groups = state["groups"]
    if counts is None:
        counts = {key: group["count"] for key, group in groups.items()}
        if not groups:
            return state["box_count"], state["pieces"], []
    elif not state["can_split"]:
        raise LoadingError(f'{state["number"]} 的装箱明细不完整，只能整单装车。')
    rows = []
    for key, count in counts.items():
        group = groups.get(key)
        if not group or count > group["count"]:
            raise LoadingError(f'{state["number"]} 的选定箱数已超过余量，请重新匹配。')
        rows.append({
            "carton_number": group["number"], "dimensions": group["dimensions"],
            "count": count, "pieces": group["pieces"] * count, "contents": group["contents"],
        })
    return sum(row["count"] for row in rows), sum(row["pieces"] for row in rows), rows


def create_loading(*, warehouse, actor, ship_date, carrier, plate, driver, selection, request_id=None, remark=""):
    if isinstance(ship_date, str):
        try:
            ship_date = date.fromisoformat(ship_date)
        except ValueError:
            raise LoadingError("请选择有效的出库日期。") from None
    if not isinstance(ship_date, date) or isinstance(ship_date, datetime):
        raise LoadingError("请选择有效的出库日期。")
    carrier, plate, driver = _text(carrier, "承运商", 150), _text(plate, "车牌号", 40), _text(driver, "司机姓名", 100)
    if not isinstance(remark, str) or len(remark.strip()) > 1000:
        raise LoadingError("备注不能超过 1000 字。")
    remark = remark.strip()
    selected = _selection(selection)
    if request_id is not None:
        try:
            request_id = UUID(str(request_id))
        except (ValueError, TypeError):
            raise LoadingError("提交标识无效，请重新打开新增页面。") from None
    signature = _digest([ship_date.isoformat(), carrier, plate, driver, selected] + ([remark] if remark else []))
    try:
        return _create(
            warehouse, actor, ship_date, carrier, plate, driver, selected, request_id, signature, remark,
        )
    except OperationalError as exc:
        if "locked" not in str(exc).lower() and "deadlock" not in str(exc).lower():
            raise
        raise LoadingError("其他操作正在更新装车数据，请稍后重新提交。") from None
    except IntegrityError:
        # A concurrent same-UUID request can race on a different shipping-date row.
        if request_id is not None:
            existing = OutboundLoading.objects.filter(request_id=request_id).first()
            if existing is not None:
                return _replay(existing, warehouse, actor, signature)
        raise


def _replay(existing, warehouse, actor, signature):
    if (existing.warehouse_id, existing.created_by_id, existing.request_signature) != (
        warehouse.pk, getattr(actor, "pk", None), signature,
    ):
        raise LoadingError("此提交标识已使用，请重新打开新增页面。")
    return existing


@transaction.atomic
def _create(warehouse, actor, ship_date, carrier, plate, driver, selected, request_id, signature, remark):
    sequences = OutboundLoadingSequence.objects.filter(ship_date=ship_date)
    # First statement is a write: SQLite obtains the writer lock before any source
    # or balance reads, including when this is the first loading for this date.
    sequences.update(last_number=F("last_number"))
    if request_id is not None:
        existing = OutboundLoading.objects.filter(request_id=request_id).first()
        if existing is not None:
            return _replay(existing, warehouse, actor, signature)
    serial, _ = OutboundLoadingSequence.objects.select_for_update().get_or_create(ship_date=ship_date)
    if serial.last_number >= 999:
        raise LoadingError("所选出库日期的装车序号已用完。")
    documents = _read_related(_scope(warehouse).select_for_update().filter(pk__in=selected).order_by("pk"))
    by_id = {doc.pk: doc for doc in documents}
    if set(by_id) != set(selected):
        raise LoadingError("出库单不属于当前仓库或不存在，请重新匹配。")
    lines = []
    for order_id, (version, counts) in selected.items():
        order = by_id[order_id]
        try:
            state = _order_state(order)
        except LoadingError as exc:
            raise LoadingError(f"{order.code}：{exc}") from None
        if version and version != state["version"]:
            raise LoadingError(f"{order.code} 装车余量或装箱明细已变更，请重新匹配。")
        boxes, pieces, cartons = _allocate(state, counts)
        lines.append((order, state["signature"], boxes, pieces, cartons, (boxes, pieces) == state["original_totals"]))
    serial.last_number += 1
    serial.save(update_fields=["last_number"])
    loading = OutboundLoading.objects.create(
        warehouse=warehouse, created_by=actor, ship_date=ship_date,
        number=f"SINO-OUT-{ship_date:%Y%m%d}-{serial.last_number:03d}",
        carrier=carrier, plate=plate, driver=driver, remark=remark, request_id=request_id, request_signature=signature,
        order_count=len(lines), box_count=sum(line[2] for line in lines), pieces=sum(line[3] for line in lines),
    )
    rows = []
    for order, source_signature, boxes, pieces, cartons, is_full_load in lines:
        line = OutboundLoadingLine.objects.create(
            loading=loading, order=order, order_number=order.code,
            source_signature=source_signature, box_count=boxes, pieces=pieces, is_full_load=is_full_load,
        )
        rows.extend(OutboundLoadingCarton(line=line, **data) for data in cartons)
    OutboundLoadingCarton.objects.bulk_create(rows)
    return loading
