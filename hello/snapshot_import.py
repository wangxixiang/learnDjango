"""Read the flat Lingxing location inventory XLSX export into snapshot tables."""

from __future__ import annotations

from datetime import datetime, timezone as datetime_timezone
from decimal import Decimal, InvalidOperation
import hashlib
import re
from pathlib import Path, PurePosixPath
import zipfile
import xml.etree.ElementTree as ET
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from hello.models import (
    Customer, CustomerProduct, InventorySnapshot, InventorySnapshotRow, Location, Warehouse,
)


SOURCE_SYSTEM = "LINGXING"
BEIJING = ZoneInfo("Asia/Shanghai")
MAIN_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOC_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
EXPECTED_HEADERS = (
    "fnSku",
    "sku",
    "productName",
    "Warehouse/仓库",
    "Customer/客户",
    "Location/库位",
    "Area/库区",
    "Stock Property/库存属性",
    "Total Stock/总库存",
    "Unboxed Inventory/未装箱库存",
    "Locked Inventory/锁定库存",
)


class SnapshotImportError(ValueError):
    """The source file cannot safely be imported as a location inventory snapshot."""


def parse_snapshot_filename(filename: str) -> tuple[str, datetime]:
    match = re.search(r"(?<!\d)(\d{14})(?!\d)", Path(filename).stem)
    if not match:
        raise SnapshotImportError(
            "Filename must contain a 14 digit export timestamp (YYYYMMDDhhmmss)."
        )
    snapshot_no = match.group(1)
    try:
        beijing_time = datetime.strptime(snapshot_no, "%Y%m%d%H%M%S").replace(
            tzinfo=BEIJING
        )
    except ValueError as error:
        raise SnapshotImportError("Filename contains an invalid export timestamp.") from error
    return snapshot_no, beijing_time.astimezone(datetime_timezone.utc)


def _column_index(cell_reference: str) -> int:
    letters = re.match(r"[A-Z]+", cell_reference.upper())
    if not letters:
        raise SnapshotImportError("Workbook contains a cell with an invalid reference.")
    index = 0
    for char in letters.group(0):
        index = index * 26 + ord(char) - ord("A") + 1
    return index - 1


def _text_from_rich_node(node: ET.Element) -> str:
    return "".join(text.text or "" for text in node.findall(f".//{{{MAIN_NS}}}t"))


def _workbook_rows(archive: zipfile.ZipFile):
    try:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        relationships = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    except (KeyError, ET.ParseError) as error:
        raise SnapshotImportError("File is not a readable Excel workbook.") from error

    targets = {
        relationship.attrib["Id"]: relationship.attrib["Target"]
        for relationship in relationships.findall(f"{{{PKG_REL_NS}}}Relationship")
    }
    sheets = workbook.findall(f"{{{MAIN_NS}}}sheets/{{{MAIN_NS}}}sheet")
    if not sheets:
        raise SnapshotImportError("Workbook does not contain a worksheet.")
    relation_id = sheets[0].attrib.get(f"{{{DOC_REL_NS}}}id")
    if relation_id not in targets:
        raise SnapshotImportError("Workbook's first worksheet is missing.")
    target = targets[relation_id]
    sheet_path = str(PurePosixPath("xl") / target.lstrip("/"))
    if target.startswith("/"):
        sheet_path = target.lstrip("/")
    elif target.startswith("xl/"):
        sheet_path = target
    try:
        sheet = ET.fromstring(archive.read(sheet_path))
    except (KeyError, ET.ParseError) as error:
        raise SnapshotImportError("Workbook's first worksheet cannot be read.") from error

    shared_strings = []
    if "xl/sharedStrings.xml" in archive.namelist():
        try:
            strings_xml = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            shared_strings = [
                _text_from_rich_node(item)
                for item in strings_xml.findall(f"{{{MAIN_NS}}}si")
            ]
        except ET.ParseError as error:
            raise SnapshotImportError("Workbook has invalid shared strings.") from error

    for row_node in sheet.findall(f".//{{{MAIN_NS}}}sheetData/{{{MAIN_NS}}}row"):
        row = []
        for cell in row_node.findall(f"{{{MAIN_NS}}}c"):
            index = _column_index(cell.attrib.get("r", ""))
            while len(row) <= index:
                row.append(None)
            cell_type = cell.attrib.get("t")
            value_node = cell.find(f"{{{MAIN_NS}}}v")
            value = value_node.text if value_node is not None else None
            if cell_type == "inlineStr":
                value = _text_from_rich_node(cell)
            elif cell_type == "s" and value is not None:
                try:
                    value = shared_strings[int(value)]
                except (ValueError, IndexError) as error:
                    raise SnapshotImportError("Workbook references an invalid shared string.") from error
            row[index] = value
        yield row


def _integer(value, header, row_number):
    if value in (None, ""):
        raise SnapshotImportError(f"Row {row_number}: {header} is required.")
    try:
        number = Decimal(str(value))
    except InvalidOperation as error:
        raise SnapshotImportError(
            f"Row {row_number}: {header} must contain an integer."
        ) from error
    if not number.is_finite() or number != number.to_integral_value():
        raise SnapshotImportError(
            f"Row {row_number}: {header} must contain an integer."
        )
    integer = int(number)
    if integer < 0 or integer > 9223372036854775807:
        raise SnapshotImportError(
            f"Row {row_number}: {header} must be between 0 and 9223372036854775807."
        )
    return integer


def read_snapshot_rows(file_path, *, collect_errors=False):
    """Return normalized rows; optionally collect and skip invalid rows for preview."""
    row_errors = []
    try:
        with zipfile.ZipFile(file_path) as archive:
            rows = iter(_workbook_rows(archive))
            headers = next(rows, None)
            if headers is None:
                raise SnapshotImportError("Workbook is empty.")
            headers = [value or "" for value in headers]
            if tuple(headers) != EXPECTED_HEADERS:
                raise SnapshotImportError(
                    "Unexpected workbook columns. Expected: " + ", ".join(EXPECTED_HEADERS)
                )
            parsed = []
            for row_number, values in enumerate(rows, start=2):
                try:
                    values += [None] * (len(EXPECTED_HEADERS) - len(values))
                    if not any(value not in (None, "") for value in values):
                        continue
                    if len(values) > len(EXPECTED_HEADERS) and any(
                        value not in (None, "") for value in values[len(EXPECTED_HEADERS):]
                    ):
                        raise SnapshotImportError(f"Row {row_number}: extra column data found.")
                    data = dict(zip(EXPECTED_HEADERS, values[:len(EXPECTED_HEADERS)]))
                    parsed.append({
                        "source_fn_sku": data[EXPECTED_HEADERS[0]] or "",
                        "source_sku": data[EXPECTED_HEADERS[1]] or "",
                        "source_product_name": data[EXPECTED_HEADERS[2]] or "",
                        "source_warehouse": data[EXPECTED_HEADERS[3]] or "",
                        "source_customer": data[EXPECTED_HEADERS[4]] or "",
                        "source_location": data[EXPECTED_HEADERS[5]] or "",
                        "source_area": data[EXPECTED_HEADERS[6]] or "",
                        "source_stock_property": data[EXPECTED_HEADERS[7]] or "",
                        "source_total_stock": _integer(data[EXPECTED_HEADERS[8]], EXPECTED_HEADERS[8], row_number),
                        "source_unboxed_inventory": _integer(data[EXPECTED_HEADERS[9]], EXPECTED_HEADERS[9], row_number),
                        "source_locked_inventory": _integer(data[EXPECTED_HEADERS[10]], EXPECTED_HEADERS[10], row_number),
                    })
                except SnapshotImportError as error:
                    if not collect_errors:
                        raise
                    row_errors.append(error)
    except zipfile.BadZipFile as error:
        raise SnapshotImportError("File is not a valid .xlsx workbook.") from error
    if not parsed and (not collect_errors or not row_errors):
        raise SnapshotImportError("Workbook has no inventory rows.")
    return (parsed, row_errors) if collect_errors else parsed


_LINK_FIELDS = ("warehouse", "location", "customer", "customer_product", "product")
_RAW_FIELDS = (
    "source_fn_sku", "source_sku", "source_product_name", "source_warehouse",
    "source_customer", "source_location", "source_area", "source_stock_property",
    "source_total_stock", "source_unboxed_inventory", "source_locked_inventory",
)
_LABEL_SEPARATORS = re.compile(r"[\s\u3000()（）/_-]+")
_IDENTIFIER_SEPARATORS = re.compile(r"[,，]")


def _normalize_label(value):
    return _LABEL_SEPARATORS.sub("", str(value or "")).casefold()


def _label_tokens(value):
    text = str(value or "").strip()
    if not text:
        return set()
    tokens = {_normalize_label(text)}
    prefix = re.split(r"[（(]", text, maxsplit=1)[0].strip()
    if prefix:
        tokens.add(_normalize_label(prefix))
    inside = re.search(r"[（(](.*?)[）)]", text)
    if inside and inside.group(1).strip():
        tokens.add(_normalize_label(inside.group(1)))
    return {token for token in tokens if token}


def _unique_label_match(value, objects, fields):
    source_tokens = _label_tokens(value)
    if not source_tokens:
        return None
    matches = {}
    for obj in objects:
        candidate_tokens = set()
        for field in fields:
            candidate_tokens.update(_label_tokens(getattr(obj, field, None)))
        if source_tokens & candidate_tokens:
            matches[obj.pk] = obj
    return next(iter(matches.values())) if len(matches) == 1 else None


def _identifier_key(value):
    return str(value or "").strip().casefold()


class SnapshotAssociationResolver:
    """Resolve source labels to local objects only when the match is unique."""

    def __init__(self):
        self.warehouses = list(Warehouse.objects.all())
        self.customers = list(Customer.objects.all())
        self.locations_by_warehouse_code = {}
        for location in Location.objects.select_related("warehouse").all():
            key = (location.warehouse_id, _identifier_key(location.code))
            self.locations_by_warehouse_code.setdefault(key, []).append(location)

        self.customer_products_by_sku = {}
        self.customer_products_by_fnsku = {}
        self.customer_products = list(
            CustomerProduct.objects.select_related("customer", "product").prefetch_related("fnskus")
        )
        for customer_product in self.customer_products:
            key = (customer_product.customer_id, _identifier_key(customer_product.customer_sku))
            self.customer_products_by_sku.setdefault(key, []).append(customer_product)
            for fnsku in customer_product.fnskus.all():
                fnsku_key = (customer_product.customer_id, _identifier_key(fnsku.fnsku))
                self.customer_products_by_fnsku.setdefault(fnsku_key, []).append(customer_product)

    def resolve(self, rows):
        for row in rows:
            warehouse = _unique_label_match(
                row.get("source_warehouse"), self.warehouses, ("code", "name")
            )
            customer = _unique_label_match(
                row.get("source_customer"), self.customers, ("code", "name")
            )

            location = None
            if warehouse is not None:
                location_matches = self.locations_by_warehouse_code.get(
                    (warehouse.pk, _identifier_key(row.get("source_location"))), []
                )
                if len(location_matches) == 1:
                    location = location_matches[0]

            customer_product = None
            if customer is not None:
                sku_matches = self.customer_products_by_sku.get(
                    (customer.pk, _identifier_key(row.get("source_sku"))), []
                )
                if len(sku_matches) == 1:
                    customer_product = sku_matches[0]
                elif not sku_matches:
                    fnsku_values = {
                        _identifier_key(value)
                        for value in _IDENTIFIER_SEPARATORS.split(str(row.get("source_fn_sku") or ""))
                        if _identifier_key(value)
                    }
                    fnsku_matches = {
                        candidate.pk: candidate
                        for value in fnsku_values
                        for candidate in self.customer_products_by_fnsku.get((customer.pk, value), [])
                    }
                    if len(fnsku_matches) == 1:
                        customer_product = next(iter(fnsku_matches.values()))

            row["warehouse"] = warehouse
            row["location"] = location
            row["customer"] = customer
            row["customer_product"] = customer_product
            row["product"] = customer_product.product if customer_product is not None else None
        return rows


def _backfill_existing_snapshot(snapshot, rows):
    """Fill newly resolvable foreign keys for an identical, previously imported file."""
    SnapshotAssociationResolver().resolve(rows)
    with transaction.atomic():
        locked_snapshot = InventorySnapshot.objects.select_for_update().get(pk=snapshot.pk)
        stored_rows = list(
            InventorySnapshotRow.objects.select_for_update()
            .filter(snapshot=locked_snapshot)
            .order_by("pk")
        )
        if len(stored_rows) != len(rows):
            raise SnapshotImportError(
                "This workbook was imported earlier, but its stored row count differs; refusing to relink it."
            )

        changed = []
        for stored, source in zip(stored_rows, rows):
            if any(getattr(stored, field) != source[field] for field in _RAW_FIELDS):
                raise SnapshotImportError(
                    "This workbook was imported earlier, but its stored row order or source values differ; refusing to relink it."
                )
            for field in _LINK_FIELDS:
                target = source.get(field)
                if getattr(stored, f"{field}_id") is None and target is not None:
                    setattr(stored, field, target)
                    if stored not in changed:
                        changed.append(stored)
        if changed:
            InventorySnapshotRow.objects.bulk_update(changed, _LINK_FIELDS, batch_size=1000)
        return locked_snapshot


def import_inventory_snapshot(file_path, source_system=SOURCE_SYSTEM):
    path = Path(file_path)
    if not path.is_file():
        raise SnapshotImportError("Source workbook does not exist or is not a file.")
    if path.suffix.lower() != ".xlsx":
        raise SnapshotImportError("Only .xlsx workbooks are supported.")

    snapshot_no, snapshot_at = parse_snapshot_filename(path.name)
    content = path.read_bytes()
    digest = hashlib.sha256(content).hexdigest()
    rows = read_snapshot_rows(path)

    existing = InventorySnapshot.objects.filter(source_sha256=digest).first()
    if existing:
        snapshot = _backfill_existing_snapshot(existing, rows)
        return snapshot, 0, True

    conflict = InventorySnapshot.objects.filter(
        source_system=source_system, snapshot_no=snapshot_no
    ).first()
    if conflict:
        raise SnapshotImportError(
            "A different workbook is already recorded for this source and snapshot number."
        )

    SnapshotAssociationResolver().resolve(rows)
    try:
        with transaction.atomic():
            snapshot = InventorySnapshot.objects.create(
                source_system=source_system,
                snapshot_no=snapshot_no,
                snapshot_at=snapshot_at,
                source_file=path.name,
                source_sha256=digest,
            )
            InventorySnapshotRow.objects.bulk_create(
                [InventorySnapshotRow(snapshot=snapshot, **row) for row in rows],
                batch_size=1000,
            )
    except IntegrityError as error:
        raise SnapshotImportError(
            "This source file or snapshot number was imported concurrently; retry to verify idempotency."
        ) from error
    return snapshot, len(rows), False
