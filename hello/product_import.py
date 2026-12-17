"""Precheck and atomically import OMS product workbooks."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from pathlib import PurePosixPath
import re
import zipfile
import xml.etree.ElementTree as ET

from django.db import transaction

from hello.models import Customer, CustomerProduct, CustomerProductFNSKU, Product

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"

# Header aliases are matched independent of column order and punctuation.
ALIASES = {
    "sku": ("SKU",), "client": ("Client", "客户"),
    "name": ("Product Name", "产品名称"),
    "barcode": ("Product Barcode(EAN/UPC)", "产品条码(EAN/UPC)", "产品条码 (EAN/UPC)", "EAN/UPC"),
    "fnsku": ("FNSKU",), "oms_length": ("OMS Length", "OMS长"),
    "oms_width": ("OMS Width", "OMS宽"), "oms_height": ("OMS Height", "OMS高"),
    "oms_weight": ("OMS Weight", "OMS重量"), "wms_length": ("WMS Length", "WMS长"),
    "wms_width": ("WMS Width", "WMS宽"), "wms_height": ("WMS Height", "WMS高"),
    "wms_weight": ("WMS Weight", "WMS重量"),
    "declared_name_zh": ("Declared Chinese Name", "申报中文名"),
    "declared_name_en": ("Declared English Name", "申报英文名"),
    "hscode": ("Hscode", "HS Code", "海关编码"), "declared_price": ("Declared Price", "申报价格"),
    "currency": ("Currency", "币种"),
    "country_code_of_origin": ("Country Code of Origin", "原产地简码"),
    "dangerous_goods_type": ("Dangerous Goods Type", "危险品类型"),
}
NUMERIC = ("oms_length", "oms_width", "oms_height", "oms_weight", "wms_length", "wms_width", "wms_height", "wms_weight", "declared_price")
TEXT_FIELDS = ("name", "barcode", "declared_name_zh", "declared_name_en", "hscode", "currency", "country_code_of_origin")
CUSTOMER_PRODUCT_FIELD = {"barcode": "product_barcode"}
DANGEROUS = {
    "普货（非危险品）": "GENERAL", "普货(非危险品)": "GENERAL", "GENERAL": "GENERAL",
    "内置电池（电池不可拆）": "BUILT_IN_BATTERY", "内置电池(电池不可拆)": "BUILT_IN_BATTERY", "BUILT_IN_BATTERY": "BUILT_IN_BATTERY",
    "配套电池（电池可拆卸）": "ACCOMPANYING_BATTERY", "配套电池(电池可拆卸)": "ACCOMPANYING_BATTERY", "ACCOMPANYING_BATTERY": "ACCOMPANYING_BATTERY",
    "纯电池": "BATTERY_ONLY", "BATTERY_ONLY": "BATTERY_ONLY", "液体": "LIQUID", "LIQUID": "LIQUID",
    "膏体": "PASTE", "PASTE": "PASTE", "粉末": "POWDER", "POWDER": "POWDER", "带磁": "MAGNETIC", "MAGNETIC": "MAGNETIC",
}

class ProductImportError(ValueError):
    pass

def _norm(value):
    return re.sub(r"[\s\u3000()（）/_-]+", "", str(value or "")).casefold()

def _header_matches(header, alias):
    raw_header = re.sub(r"\s+", "", str(header or "")).casefold()
    raw_alias = re.sub(r"\s+", "", str(alias or "")).casefold()
    if raw_header == raw_alias:
        return True
    if raw_header.startswith(raw_alias):
        remainder = raw_header[len(raw_alias):]
        # OMS/WMS exports repeat the field after '/', e.g. "OMS Length/OMS长".
        # Do not mistake a column such as "WMS Weight Unit" for WMS Weight.
        return remainder.startswith("/") or (remainder and not remainder[0].isascii())
    return False

def _col(ref):
    match = re.match(r"[A-Z]+", ref.upper())
    if not match: raise ProductImportError("Excel 单元格引用无效")
    n = 0
    for ch in match.group(): n = n * 26 + ord(ch) - 64
    return n - 1

def _rich(node):
    return "".join(t.text or "" for t in node.findall(f".//{{{MAIN}}}t"))

def _worksheet_rows(archive, sheet_name=None):
    try:
        workbook = ET.fromstring(archive.read("xl/workbook.xml"))
        rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
        relmap = {item.attrib["Id"]: item.attrib["Target"] for item in rels.findall(f"{{{PKG_REL}}}Relationship")}
        sheets = workbook.findall(f"{{{MAIN}}}sheets/{{{MAIN}}}sheet")
        sheet = next((item for item in sheets if sheet_name is None or item.get("name") == sheet_name), None)
        if sheet is None: raise ProductImportError("工作簿中没有工作表")
        target = relmap[sheet.attrib[f"{{{DOC_REL}}}id"]]
        path = target.lstrip("/") if target.startswith("/") else (target if target.startswith("xl/") else str(PurePosixPath("xl") / target))
        xml = ET.fromstring(archive.read(path))
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            shared = [_rich(node) for node in ET.fromstring(archive.read("xl/sharedStrings.xml")).findall(f"{{{MAIN}}}si")]
    except (KeyError, ET.ParseError, IndexError) as error:
        raise ProductImportError("无法读取 Excel 工作簿或首个工作表") from error
    for row_node in xml.findall(f".//{{{MAIN}}}sheetData/{{{MAIN}}}row"):
        cells = {}
        for cell in row_node.findall(f"{{{MAIN}}}c"):
            kind = cell.attrib.get("t")
            val = cell.find(f"{{{MAIN}}}v")
            value = val.text if val is not None else ""
            if kind == "inlineStr": value = _rich(cell)
            elif kind == "s" and value:
                try: value = shared[int(value)]
                except (ValueError, IndexError) as error: raise ProductImportError("共享字符串索引无效") from error
            cells[_col(cell.attrib.get("r", ""))] = value
        yield int(row_node.attrib.get("r", "0")), cells

def _decimal(value, field, row):
    if value in (None, ""): return None
    try: number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError): raise ProductImportError(f"第 {row} 行 {field} 不是有效数字")
    if not number.is_finite(): raise ProductImportError(f"第 {row} 行 {field} 不是有限数字")
    max_digits, decimal_places = (14, 4) if field == "declared_price" else (12, 3)
    try:
        if number != number.quantize(Decimal(1).scaleb(-decimal_places)):
            raise ProductImportError(f"第 {row} 行 {field} 小数位不能超过 {decimal_places} 位")
    except InvalidOperation:
        raise ProductImportError(f"第 {row} 行 {field} 超出可保存范围")
    if abs(number) >= Decimal(10) ** (max_digits - decimal_places):
        raise ProductImportError(f"第 {row} 行 {field} 超出可保存范围")
    return number

def _read_rows(path):
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 2048 or sum(item.file_size for item in entries) > 50 * 1024 * 1024:
                raise ProductImportError("Excel 文件解压后内容超出安全限制")
            iterator = iter(_worksheet_rows(archive))
            header_row, header_cells = next(iterator, (None, None))
            if header_cells is None: raise ProductImportError("工作簿为空")
            columns = {}
            for key, names in ALIASES.items():
                for alias in names:
                    for column_index, header in header_cells.items():
                        if _header_matches(header, alias):
                            columns[key] = column_index; break
                    if key in columns: break
            missing = [key for key in ("sku", "client", "name") if key not in columns]
            if missing: raise ProductImportError("缺少必需表头：SKU、Client/客户、Product Name/产品名称")
            rows, errors = [], []
            for row_num, cells in iterator:
                if not any(str(v or "").strip() for v in cells.values()): continue
                raw = {key: cells.get(idx, "") for key, idx in columns.items()}
                try:
                    data = {field: str(raw.get(field, "") or "").strip() for field in TEXT_FIELDS}
                    sku, client = str(raw.get("sku", "") or "").strip(), str(raw.get("client", "") or "").strip()
                    if not sku: raise ProductImportError(f"第 {row_num} 行 SKU 不能为空")
                    if not client: raise ProductImportError(f"第 {row_num} 行客户不能为空")
                    if not data["name"]: raise ProductImportError(f"第 {row_num} 行产品名称不能为空")
                    data.update(customer_label=client, customer=None, customer_sku=sku,
                                fnskus=list(dict.fromkeys(x.strip() for x in re.split(r"[,，]", str(raw.get("fnsku", "") or "")) if x.strip())),
                                dangerous_goods_type="")
                    for field in NUMERIC: data[field] = _decimal(raw.get(field), field, row_num)
                    dangerous = str(raw.get("dangerous_goods_type", "") or "").strip()
                    if dangerous:
                        mapped = DANGEROUS.get(dangerous)
                        if not mapped: raise ProductImportError(f"第 {row_num} 行危险品类型无法识别：{dangerous}")
                        data["dangerous_goods_type"] = mapped
                    dims = [data[k] for k in ("wms_length", "wms_width", "wms_height")]
                    if all(v is None for v in dims) and data["wms_weight"] == 0:
                        data.update(wms_length=None, wms_width=None, wms_height=None, wms_weight=None)
                    elif any(v is None for v in dims) and (any(v is not None for v in dims) or data["wms_weight"] is not None):
                        data["dimension_warning"] = f"第 {row_num} 行 WMS 尺寸有缺失"
                    if any(data[k] is None for k in ("oms_length", "oms_width", "oms_height")) and (any(data[k] is not None for k in ("oms_length", "oms_width", "oms_height")) or data["oms_weight"] is not None):
                        data["dimension_warning"] = (data.get("dimension_warning", "") + f" 第 {row_num} 行 OMS 尺寸有缺失").strip()
                    rows.append((row_num, data))
                except ProductImportError as error: errors.append({"row": row_num, "reason": str(error)})
            return rows, errors
    except zipfile.BadZipFile as error: raise ProductImportError("文件不是有效的 .xlsx 工作簿") from error

def _resolve_customers(rows, errors):
    customers = list(Customer.objects.all())
    seen = {}
    for row_num, data in rows:
        label = data["customer_label"]
        prefix = label.split("(", 1)[0].split("（", 1)[0].strip()
        inside = re.sub(r"^[^(（]*[（(](.*?)[）)]$", r"\1", label).strip()
        label_tokens = {_norm(value) for value in (label, prefix, inside) if value}
        matches = []
        for customer in customers:
            name_prefix = customer.name.split("(", 1)[0].split("（", 1)[0].strip()
            name_inside = re.sub(r"^[^(（]*[（(](.*?)[）)]$", r"\1", customer.name).strip()
            customer_tokens = {_norm(value) for value in (customer.code, customer.name, name_prefix, name_inside) if value}
            if label_tokens & customer_tokens:
                matches.append(customer)
        if len(matches) != 1:
            reason = f"客户无法匹配：{label}" if not matches else f"客户匹配不唯一：{label}"
            errors.append({"row": row_num, "reason": reason}); data["customer"] = None
        else: data["customer"] = matches[0]
        if data["customer"]:
            key = (data["customer"].pk, data["customer_sku"].casefold())
            if key in seen:
                errors.append({"row": row_num, "reason": f"与第 {seen[key]} 行客户 + SKU 重复"})
            else: seen[key] = row_num

def _existing_values(product):
    return {
        field: getattr(product, CUSTOMER_PRODUCT_FIELD.get(field, field))
        for field in (*TEXT_FIELDS, *NUMERIC, "dangerous_goods_type")
    }

def precheck_product_file(path):
    rows, errors = _read_rows(path)
    row_count = len(rows) + len(errors)
    _resolve_customers(rows, errors)
    created = updated = unchanged = 0
    warnings = []
    for row_num, data in rows:
        if data.get("dimension_warning"): warnings.append({"row": row_num, "reason": data["dimension_warning"]})
        customer = data.get("customer")
        if customer is None: continue
        obj = CustomerProduct.objects.filter(customer=customer, customer_sku=data["customer_sku"]).first()
        data["action"] = "create" if obj is None else "update"
        if obj is None: created += 1
        else:
            same = all(_existing_values(obj)[f] == data[f] for f in (*TEXT_FIELDS, *NUMERIC, "dangerous_goods_type"))
            same = same and set(obj.fnskus.values_list("fnsku", flat=True)) == set(data["fnskus"])
            data["action"] = "unchanged" if same else "update"
            unchanged += same; updated += not same
    return {"rows": rows, "errors": errors, "warnings": warnings, "row_count": row_count,
            "create_count": created, "update_count": updated, "unchanged_count": unchanged,
            "error_count": len(errors), "unmatched_customers": sorted({e["reason"].split("：",1)[-1] for e in errors if "客户" in e["reason"]}),
            "dangerous_errors": [e for e in errors if "危险品类型" in e["reason"]]}

@transaction.atomic
def confirm_product_import(precheck):
    if precheck["errors"]: raise ProductImportError("存在错误，不能确认导入")
    new_count = update_count = unchanged_count = 0
    for _, data in precheck["rows"]:
        customer = data["customer"]
        product = CustomerProduct.objects.select_for_update().filter(
            customer=customer, customer_sku=data["customer_sku"]
        ).first()
        created = product is None
        if created:
            base_product = Product.objects.create(name=data["name"], barcode=data["barcode"], weight=0)
            product = CustomerProduct(customer=customer, customer_sku=data["customer_sku"],
                                      product=base_product, name=data["name"])
        fields = (*TEXT_FIELDS, *NUMERIC, "dangerous_goods_type")
        existing_fnskus = set(product.fnskus.values_list("fnsku", flat=True)) if not created else set()
        changed = created or existing_fnskus != set(data["fnskus"])
        for field in fields:
            model_field = CUSTOMER_PRODUCT_FIELD.get(field, field)
            if getattr(product, model_field) != data[field]:
                setattr(product, model_field, data[field])
                changed = True
        if created: new_count += 1
        elif changed: update_count += 1
        else: unchanged_count += 1
        if created:
            product.save()
        elif changed:
            product.save()
        existing = set(product.fnskus.values_list("fnsku", flat=True))
        CustomerProductFNSKU.objects.filter(customer_product=product).exclude(fnsku__in=data["fnskus"]).delete()
        for value in data["fnskus"]:
            if value not in existing: CustomerProductFNSKU.objects.create(customer_product=product, fnsku=value)
        if created:
            product.product.name = data["name"]
            product.product.barcode = data["barcode"]
            product.product.save()
    return {"create_count": new_count, "update_count": update_count, "unchanged_count": unchanged_count}
