"""Read-only aggregation for the warehouse snapshot visualization."""

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re

from django.db.models import Q

from hello.models import InventorySnapshotRow, Location, WarehouseZone
from hello.snapshot_import import SnapshotAssociationResolver


CONFIG_DIR = Path(__file__).resolve().parents[1] / "config" / "warehouse_visualization"
DIMENSION_DIVISOR = Decimal("1000000")
LOCATION_RE = re.compile(r"^(H10[1-9]|H11[01])-(\d{2})-L0([1-5])$")
RACK_CODES = tuple(f"H{number}" for number in range(101, 112))


class VisualizationConfigError(ValueError):
    pass


def load_layout_config(warehouse_code):
    """Load a version-controlled layout and reject malformed/out-of-scope cells."""
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", warehouse_code or ""):
        raise VisualizationConfigError("仓库编码格式无效。")
    path = CONFIG_DIR / f"{warehouse_code.lower()}.json"
    if not path.is_file():
        return None
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise VisualizationConfigError("仓库布局 JSON 无法读取。") from error
    if config.get("warehouse_code") != warehouse_code:
        raise VisualizationConfigError("布局配置中的仓库编码不匹配。")
    for key in ("defective_floor_zone", "overage_floor_zone"):
        floor_zone = config.get(key)
        if floor_zone is not None and (not isinstance(floor_zone, str) or not re.fullmatch(r"[A-Z]{1,8}", floor_zone)):
            raise VisualizationConfigError("地堆库区编码无效。")
    if config.get("overage_floor_zone") and config["overage_floor_zone"] == config.get("defective_floor_zone"):
        raise VisualizationConfigError("地堆库区编码不可重复。")
    if config.get("column_count") != 66 or config.get("level_count") != 5:
        raise VisualizationConfigError("布局配置必须声明 66 列和 5 层。")
    try:
        default_volume = Decimal(str(config["default_unit_volume_m3"]))
        yellow = Decimal(str(config["yellow_threshold_m3"]))
        red = Decimal(str(config["red_threshold_m3"]))
    except (KeyError, InvalidOperation) as error:
        raise VisualizationConfigError("默认体积和预警阈值必须是有效数字。") from error
    if not all(value.is_finite() for value in (default_volume, yellow, red)) or default_volume <= 0 or yellow < 0 or red <= yellow:
        raise VisualizationConfigError("默认体积和预警阈值配置不符合范围。")
    geometry = config.get("geometry", {})
    if any(not isinstance(geometry.get(key), (int, float)) or geometry[key] <= 0 for key in ("left_gutter", "column_width", "rack_height", "row_gap", "aisle_height")):
        raise VisualizationConfigError("平面图坐标尺寸配置必须为正数。")
    if set(config.get("racks", [])) != set(RACK_CODES) or len(config.get("racks", [])) != len(RACK_CODES):
        raise VisualizationConfigError("布局配置必须包含 H101 至 H111，且不能包含其他货架排。")
    plan_racks = [row.get("rack") for row in config.get("plan_rows", []) if row.get("type") == "rack"]
    if set(plan_racks) != set(RACK_CODES) or len(plan_racks) != len(RACK_CODES):
        raise VisualizationConfigError("平面图必须且只能各显示一次 H101 至 H111。")
    for row in config.get("plan_rows", []):
        if row.get("type") == "rack":
            pillars = row.get("pillar_columns", [])
            empty_columns = row.get("empty_columns", [])
            if len(set(pillars)) != len(pillars) or not set(pillars).issubset(set(range(1, 67))):
                raise VisualizationConfigError("立柱列号必须在 01 至 66 范围内。")
            if len(set(empty_columns)) != len(empty_columns) or not set(empty_columns).issubset(set(range(1, 67))):
                raise VisualizationConfigError("空白列号必须在 01 至 66 范围内。")
            if set(pillars) & set(empty_columns):
                raise VisualizationConfigError("同一货架列不能同时标记为立柱和特殊空白。")
    pillar_slot_count = sum(len(row.get("pillar_columns", [])) for row in config.get("plan_rows", []) if row.get("type") == "rack") * config["level_count"]
    if pillar_slot_count != config.get("pillar_slot_count"):
        raise VisualizationConfigError("立柱层位数量与配置声明不一致。")
    if any(row.get("type") not in {"rack", "aisle", "empty"} for row in config.get("plan_rows", [])):
        raise VisualizationConfigError("平面图单元类型只能是货架、通道或空白区域。")
    for code in config.get("unavailable_slots", []):
        if not LOCATION_RE.fullmatch(code):
            raise VisualizationConfigError("不可用库位必须使用 H101～H111 的标准库位编码。")
        match = LOCATION_RE.fullmatch(code)
        rack = match.group(1)
        column = int(match.group(2))
        row = next(item for item in config["plan_rows"] if item.get("type") == "rack" and item.get("rack") == rack)
        if column in row.get("pillar_columns", []) or column in row.get("empty_columns", []):
            raise VisualizationConfigError("不可用库位不能与立柱或空白位置重叠。")
    return config


def _dimension(customer_product, wms_field, oms_field):
    if customer_product is None:
        return None
    value = getattr(customer_product, wms_field)
    return value if value is not None else getattr(customer_product, oms_field)


def _unit_volume(customer_product, default_volume):
    dimensions = (
        _dimension(customer_product, "wms_length", "oms_length"),
        _dimension(customer_product, "wms_width", "oms_width"),
        _dimension(customer_product, "wms_height", "oms_height"),
    )
    if any(value is None or value <= 0 for value in dimensions):
        return default_volume, dimensions, True
    return dimensions[0] * dimensions[1] * dimensions[2] / DIMENSION_DIVISOR, dimensions, False


def _layout_slot_codes(config):
    pillar_columns = {
        row["rack"]: {int(column) for column in row.get("pillar_columns", [])}
        for row in config.get("plan_rows", []) if row.get("type") == "rack"
    }
    empty_columns = {
        row["rack"]: {int(column) for column in row.get("empty_columns", [])}
        for row in config.get("plan_rows", []) if row.get("type") == "rack"
    }
    unavailable = set(config.get("unavailable_slots", []))
    slots = {}
    for rack in RACK_CODES:
        for column in range(1, config["column_count"] + 1):
            if column in pillar_columns.get(rack, set()) or column in empty_columns.get(rack, set()):
                continue
            for level in range(1, config["level_count"] + 1):
                code = f"{rack}-{column:02d}-L{level:02d}"
                slots[code] = {
                    "code": code,
                    "rack": rack,
                    "column": column,
                    "level": level,
                    "unavailable": code in unavailable,
                }
    return slots


def _nonstorage_codes(config):
    codes = set()
    unavailable = set(config.get("unavailable_slots", []))
    for row in config.get("plan_rows", []):
        if row.get("type") != "rack":
            continue
        rack = row["rack"]
        for column in row.get("pillar_columns", []):
            codes.update(f"{rack}-{int(column):02d}-L{level:02d}" for level in range(1, config["level_count"] + 1))
        for column in row.get("empty_columns", []):
            codes.update(f"{rack}-{int(column):02d}-L{level:02d}" for level in range(1, config["level_count"] + 1))
    return codes | unavailable


def lockable_layout_codes(config):
    return {code for code, slot in _layout_slot_codes(config).items() if not slot["unavailable"]}


def _floor_zone_specs(config):
    for kind, zone_type, suffix in (
        ("defective_floor", WarehouseZone.ZoneType.DEFECTIVE, "次品"),
        ("overage_floor", WarehouseZone.ZoneType.OVERAGE, "盘盈"),
    ):
        if prefix := config.get(f"{kind}_zone"):
            yield kind, prefix, zone_type, prefix + suffix


def _matches_floor_zone(location, prefix, zone_type):
    zone = location.warehouse_zone
    return (
        location.location_type == Location.LocationType.FLOOR
        and zone is not None
        and zone.warehouse_id == location.warehouse_id
        and zone.code == prefix
        and zone.zone_type == zone_type
        and re.fullmatch(re.escape(prefix) + r"[0-9]{2,4}", location.code) is not None
    )


def is_plan_floor_location(config, location):
    return any(_matches_floor_zone(location, prefix, zone_type)
               for _, prefix, zone_type, _ in _floor_zone_specs(config))


def build_snapshot_payload(snapshot, warehouse, config):
    """Aggregate snapshot rows into configured locations; never read live Inventory."""
    floor_specs = list(_floor_zone_specs(config))
    locations = Location.objects.filter(warehouse=warehouse)
    if floor_specs:
        locations = locations.select_related("warehouse_zone")
    location_by_code = {}
    floor_codes = defaultdict(list)
    for location in locations:
        floor_kind = next((kind for kind, prefix, zone_type, _ in floor_specs
                           if _matches_floor_zone(location, prefix, zone_type)), None)
        if floor_kind:
            floor_codes[floor_kind].append(location.code)
        if floor_kind or LOCATION_RE.fullmatch(location.code):
            location_by_code[location.code.strip().casefold()] = location
    floor_groups = [
        {"kind": kind, "prefix": prefix, "label": label,
         "codes": sorted(floor_codes[kind], key=lambda code: (int(code[len(prefix):]), code))}
        for kind, prefix, _, label in floor_specs if floor_codes[kind]
    ]
    all_slot_definitions = _layout_slot_codes(config)
    nonstorage_codes = _nonstorage_codes(config)
    slot_definitions = {
        code: definition for code, definition in all_slot_definitions.items()
        if code.strip().casefold() in location_by_code or definition["unavailable"]
    }
    for group in floor_groups:
        for code in group["codes"]:
            slot_definitions[code] = {"code": code, "kind": group["kind"], "unavailable": False}
    warehouse_source_match = (
        Q(source_warehouse__iexact=warehouse.code)
        | Q(source_warehouse__iexact=warehouse.name)
        | Q(source_warehouse__iendswith=f"({warehouse.code})")
    )
    rows = list(
        InventorySnapshotRow.objects.filter(snapshot=snapshot)
        .filter(Q(warehouse=warehouse) | (Q(warehouse__isnull=True) & warehouse_source_match))
        .select_related(
            "warehouse", "location__warehouse", "customer",
            "customer_product__customer", "customer_product__product",
        )
    )
    unresolved = [
        {
            "source_warehouse": row.source_warehouse,
            "source_customer": row.source_customer,
            "source_location": row.source_location,
            "source_sku": row.source_sku,
            "source_fn_sku": row.source_fn_sku,
        }
        for row in rows
    ]
    resolved = SnapshotAssociationResolver().resolve(unresolved) if rows else []

    grouped = defaultdict(dict)
    default_volume = Decimal(str(config["default_unit_volume_m3"]))
    excluded = {"unmatched_location": 0, "outside_layout": 0, "structural_nonstorage": 0, "missing_location": 0}
    for row, association in zip(rows, resolved):
        linked_warehouse = row.warehouse or association.get("warehouse")
        if linked_warehouse is None or linked_warehouse.pk != warehouse.pk:
            if row.warehouse_id is None:
                excluded["unmatched_location"] += 1
            continue

        linked_location = row.location or association.get("location")
        source_code = (row.source_location or "").strip()
        if linked_location is None:
            linked_location = location_by_code.get(source_code.casefold())
        if (
            linked_location is None
            or linked_location.warehouse_id != warehouse.pk
            or linked_location.code.strip().casefold() != source_code.casefold()
        ):
            excluded["unmatched_location"] += 1
            continue
        code = linked_location.code
        if code in nonstorage_codes:
            excluded["structural_nonstorage"] += 1
            continue
        if code not in slot_definitions:
            reason = "missing_location" if LOCATION_RE.fullmatch(code) else "outside_layout"
            excluded[reason] += 1
            continue

        # A conflicting stored relationship is not repaired or guessed at display time.
        customer = row.customer or association.get("customer")
        customer_product = row.customer_product or association.get("customer_product")
        if customer is None and customer_product is not None:
            customer = customer_product.customer
        if customer_product and customer and customer_product.customer_id != customer.pk:
            customer_product = None
        if customer_product and customer_product.customer_sku.strip().casefold() != row.source_sku.strip().casefold():
            customer_product = None

        quantity = int(row.source_unboxed_inventory)
        if quantity <= 0 or slot_definitions[code]["unavailable"]:
            continue

        sku_key = f"cp:{customer_product.pk}" if customer_product else (
            f"raw:{(row.source_customer or '').strip().casefold()}:{row.source_sku.strip().casefold()}"
        )
        item = grouped[code].get(sku_key)
        fnsku = (row.source_fn_sku or "").strip()
        unit_volume, dimensions, uses_default = _unit_volume(customer_product, default_volume)
        if item is None:
            customer_name = customer.name if customer else row.source_customer
            customer_key = f"id:{customer.pk}" if customer else f"raw:{(row.source_customer or '').strip().casefold()}"
            grouped[code][sku_key] = {
                "sku": row.source_sku,
                "product_name": row.source_product_name,
                "customer": customer_name,
                "customer_id": customer.pk if customer else None,
                "customer_key": customer_key,
                "fnsku": row.source_fn_sku,
                "fnskus": [fnsku] if fnsku else [],
                "quantity": quantity,
                "length_cm": str(dimensions[0]) if dimensions[0] is not None else None,
                "width_cm": str(dimensions[1]) if dimensions[1] is not None else None,
                "height_cm": str(dimensions[2]) if dimensions[2] is not None else None,
                "_unit_volume_decimal": unit_volume,
                "_occupied_volume_decimal": unit_volume * quantity,
                "uses_default_volume": uses_default,
            }
        else:
            item["quantity"] += quantity
            if fnsku and fnsku not in item["fnskus"]:
                item["fnskus"].append(fnsku)
            item["_occupied_volume_decimal"] = unit_volume * item["quantity"]

    yellow = Decimal(str(config["yellow_threshold_m3"]))
    red = Decimal(str(config["red_threshold_m3"]))
    slots = {}
    for code, definition in slot_definitions.items():
        items = list(grouped.get(code, {}).values())
        total_quantity = sum(item["quantity"] for item in items)
        total_volume = sum((item["_occupied_volume_decimal"] for item in items), Decimal("0"))
        if definition["unavailable"]:
            status = "unavailable"
        elif total_quantity == 0:
            status = "empty"
        elif definition.get("kind") in {"defective_floor", "overage_floor"}:
            status = "occupied_floor"
        elif total_volume <= yellow:
            status = "normal"
        elif total_volume <= red:
            status = "warning"
        else:
            status = "over_capacity"
        slots[code] = {
            **definition,
            "status": status,
            "sku_count": len(items),
            "total_quantity": total_quantity,
            "occupied_volume": float(total_volume),
            "default_volume_sku_count": sum(item["uses_default_volume"] for item in items),
            "items": [
                {
                    **{key: value for key, value in item.items() if not key.startswith("_")},
                    "unit_volume": float(item["_unit_volume_decimal"]),
                    "occupied_volume": float(item["_occupied_volume_decimal"]),
                }
                for item in items
            ],
        }
    return {
        "snapshot": {
            "id": snapshot.pk,
            "snapshot_no": snapshot.snapshot_no,
            "snapshot_at": snapshot.snapshot_at.isoformat(),
        },
        "slots": slots,
        "floor_groups": floor_groups,
        "customers": sorted(
            {item["customer_key"]: item["customer"] for slot in slots.values() for item in slot["items"]}.items(),
            key=lambda item: item[1].casefold(),
        ),
        "thresholds": {
            "default_unit_volume_m3": float(default_volume),
            "yellow_m3": float(yellow),
            "red_m3": float(red),
        },
        "excluded_rows": excluded,
    }
