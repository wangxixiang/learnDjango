"""Read the two Lingxing FBA return exports without mutating WMS."""
from datetime import datetime
from decimal import Decimal, InvalidOperation
import re
from zoneinfo import ZoneInfo
import zipfile
import xml.etree.ElementTree as ET

from hello.product_import import MAIN, ProductImportError, _worksheet_rows

FNSKU_SHEET = "按FNSKU出库"
PACK_SHEET = "装箱明细（按FNSKU）"
BOX_SHEET = "按箱出库"
BERLIN = ZoneInfo("Europe/Berlin")
MAX_ROWS = 15000
OUT = "OUT"
LABEL = "LABEL"
DATE_FIELDS = {
    "source_created_at": "创建时间", "submitted_at": "提交时间", "cancelled_at": "取消时间",
    "shipped_at": "出库时间", "processing_started_at": "开始处理时间",
    "picked_at": "拣货时间", "completed_at": "处理完成时间",
}
TEXT_FIELDS = {
    "shipment_id": ("FBA货件ID", 100), "reference_no": ("参考单号", 150),
    "shipping_service": ("物流渠道", 150), "tracking_no": ("物流跟踪号", 180),
    "remark": ("备注", 2000),
}
# key, displayed label, exact bilingual export header
RECIPIENT_FIELDS = (
    ("name", "收件人", "Recipient/收件人"),
    ("company", "公司名称", "Company name/公司名称"),
    ("phone", "电话", "Telephone/电话"),
    ("email", "邮箱", "Email/邮箱"),
    ("country", "国家/地区", "Country/Region/国家/地区"),
    ("province", "省/州", "Province/State/省/州"),
    ("district", "区县", "District/区县"),
    ("city", "城市名称", "City/城市名称"),
    ("postcode", "邮编", "Post code/邮编"),
    ("house_number", "门牌号", "House number/门牌号"),
    ("address1", "地址1", "Address1/地址1"),
    ("address2", "地址2", "Address2/地址2"),
)
OUT_STATUS = {"待处理", "待拣货", "拣货中", "待出库", "已出库", "已取消"}
LABEL_STATUS = {"待处理", "待拣货", "拣货中", "处理中", "已处理", "已取消"}


class FBAFileError(ValueError):
    pass


def _empty(v):
    return str(v or "").strip() in {"", "-", "—"}


def _text(v, length):
    value = "" if _empty(v) else str(v).strip()
    if len(value) > length:
        raise FBAFileError(f"字段长度超过 {length} 字符")
    return value


def _num(v, required=False):
    if _empty(v):
        if required:
            raise FBAFileError("缺少数量")
        return None
    try:
        n = Decimal(str(v).replace(",", "").strip())
        if n.is_finite() and 0 <= n < 10**12 and n == n.to_integral_value():
            return int(n)
    except InvalidOperation:
        pass
    raise FBAFileError("数量必须是非负整数")


def _dt(v):
    if _empty(v):
        return None
    try:
        value = datetime.fromisoformat(str(v).strip().replace(" UTC", ""))
        if value.tzinfo is None:
            value = value.replace(tzinfo=BERLIN)
        return value.isoformat()
    except ValueError as exc:
        raise FBAFileError("业务时间格式无效") from exc


def _normalize_header(s):
    return re.sub(r"\s+", "", str(s or "")).casefold()


def _sheet(archive, name, headers):
    rows = iter(_worksheet_rows(archive, name))
    _, raw = next(rows, (0, {}))
    if not raw:
        raise FBAFileError(f"工作表「{name}」没有表头")
    col = {}
    for key in headers:
        hits = [i for i, v in raw.items() if _normalize_header(key) in
                {_normalize_header(v), _normalize_header(str(v).split("/")[-1])}]
        if len(hits) != 1:
            raise FBAFileError(f"工作表「{name}」缺少或重复表头：{key}")
        col[key] = hits[0]
    for i, (n, cells) in enumerate(rows, 1):
        if i > MAX_ROWS:
            raise FBAFileError("导入行数超过上限")
        if not any(not _empty(x) for x in cells.values()):
            continue
        def get(key, default=""):
            if key in col:
                return cells.get(col[key], default)
            matches = [j for j, v in raw.items() if _normalize_header(key) in
                       {_normalize_header(v), _normalize_header(str(v).split("/")[-1])}]
            return cells.get(matches[0], default) if len(matches) == 1 else default
        yield n, get


def _merge(target, key, value):
    if value is None or value == "":
        return
    if key in target and target[key] != value:
        raise FBAFileError(f"同一单据或箱型的 {key} 出现不同值")
    target[key] = value


def _label_counts(value):
    parts = str(value).strip().split("/")
    if len(parts) != 2:
        raise FBAFileError("换标数量/预报数量格式无效")
    return _num(parts[0], True), _num(parts[1], True)


def _flag(value):
    if _empty(value):
        return None
    if value in ("是", "Yes", "YES"):
        return True
    if value in ("否", "No", "NO"):
        return False
    raise FBAFileError("是否换标列无法识别")


def _product(get, qty, *, box=False, new=False):
    sku = _text(get("SKU"), 100)
    code = _text(get("新FNSKU" if new else "FNSKU"), 100)
    if not (sku or code):
        if qty in (None, 0):
            return None
        raise FBAFileError("有数量但缺少 SKU 和 FNSKU")
    if qty is None:
        raise FBAFileError("商品缺少数量")
    return {
        "sku": sku, "fnsku": "" if new else code,
        "new_fnsku": code if new else _text(get("新条码"), 100),
        "name": _text(get("产品名称"), 200), "relabel": _flag(get("是否换标")),
        "per_box" if box else "quantity": qty,
    }


def _box(doc, get, code_key, count_key, size_key, weight_key, per_box_key, new=False, relabel_export=False):
    code = _text(get(code_key), 120)
    qty = _num(get(per_box_key))
    if not code:
        if qty is not None:
            raise FBAFileError("有箱内商品但没有箱号或箱型号")
        return
    box = doc["boxes"].setdefault(code, {"code": code, "items": []})
    for key, value in (("count", _num(get(count_key))), ("size", _text(get(size_key), 100)),
                       ("weight", _text(get(weight_key), 80))):
        _merge(box, key, value)
    item = _product(get, qty, box=True, new=new)
    if item is not None:
        if relabel_export:
            _merge(box, "_source_total", _num(get("箱内产品数")))
            _merge(box, "_source_per_box", _num(get("总数量")))
        box["items"].append(item)


def _finish(rec, warnings):
    h = rec["head"]
    if not all(key in h for key in ("source_customer", "source_status", "source_created_at", "item_count")):
        raise FBAFileError("缺少客户、状态、创建时间或总件数")
    if "warehouse_label" not in h and rec["kind"] == OUT:
        raise FBAFileError("出库单缺少仓库")
    if h["source_status"] not in (OUT_STATUS if rec["kind"] == OUT else LABEL_STATUS):
        raise FBAFileError("未知状态：" + h["source_status"])
    boxes = list(rec["boxes"].values())
    for box in boxes:
        if not box.get("count") or not box["items"]:
            raise FBAFileError(f"箱型 {box['code']} 缺少正箱数或箱内商品")
        per_box = sum(item["per_box"] for item in box["items"])
        source_total = box.pop("_source_total", None)
        source_per_box = box.pop("_source_per_box", None)
        if ((source_total is not None and source_total != per_box * box["count"])
                or (source_per_box is not None and source_per_box != per_box)):
            raise FBAFileError(f"箱型 {box['code']} 的件数无法对账")
        box["items"].sort(key=lambda row: (row["sku"], row["fnsku"], row["new_fnsku"], row["per_box"]))
    if boxes:
        actual_box = sum(x["count"] for x in boxes)
        actual_qty = sum(x["count"] * i["per_box"] for x in boxes for i in x["items"])
        if (h.get("box_count") is not None and h["box_count"] != actual_box) or h["item_count"] != actual_qty:
            raise FBAFileError("箱数或件数汇总与单头不一致")
    elif h.get("box_count") and h["source_status"] != "已取消":
        warnings.append(f"{rec['code']}：导出没有箱明细；仅按单头和商品登记。")
    if rec["method"] != "FNSKU":
        items = {}
        for box in boxes:
            for i in box["items"]:
                k = i["sku"], i["new_fnsku"]
                line = items.setdefault(k, {"sku": i["sku"], "fnsku": "", "new_fnsku": i["new_fnsku"],
                                            "name": i["name"], "quantity": 0, "relabel": None})
                line["quantity"] += i["per_box"] * box["count"]
        rec["items"] = list(items.values())
    if rec["items"] and sum(x["quantity"] for x in rec["items"]) != h["item_count"]:
        raise FBAFileError("商品明细件数与单头不一致")
    if not rec["items"] and h["item_count"] and h["source_status"] != "已取消":
        raise FBAFileError("有出库或换标数量但没有商品明细")
    rec["items"].sort(key=lambda row: (row["sku"], row["fnsku"], row["new_fnsku"], row["quantity"]))
    rec["boxes"] = sorted(boxes, key=lambda x: x["code"])
    rec["parcels"] = [dict(zip(("carrier", "tracking", "size", "weight"), p)) for p in sorted(rec["parcels"])]


def read_fba_workbook(path, kind):
    records, errors, warnings = {}, [], []
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > 2048 or sum(x.file_size for x in entries) > 50 * 1024 * 1024:
                raise FBAFileError("Excel 解压后内容超出限制")
            wb = ET.fromstring(archive.read("xl/workbook.xml"))
            names = [x.get("name") for x in wb.findall(f"{{{MAIN}}}sheets/{{{MAIN}}}sheet")]
            if kind == OUT:
                if not set(names) & {FNSKU_SHEET, BOX_SHEET}:
                    raise FBAFileError("没有找到领星退货出库表，请在出库单页面导入出库 Excel")
                sources = [(n, "FNSKU" if n == FNSKU_SHEET else "BOX") for n in (FNSKU_SHEET, BOX_SHEET) if n in names]
                id_key = "退货出库单号"
            else:
                if len(names) != 1 or names[0] in {FNSKU_SHEET, BOX_SHEET, PACK_SHEET}:
                    raise FBAFileError("换标单导出应包含一张换标工作表")
                sources = [(names[0], "RELABEL")]
                id_key = "换标服务单号"
                warnings.append("换标 Excel 没有独立仓库列；请确认该文件属于当前选中的仓库。")
            for name, method in sources:
                keys = [id_key, "客户", "状态", "创建时间", "SKU"]
                if kind == OUT:
                    keys += ["仓库", "产品数量", "总箱数"]
                    keys += ["FNSKU", "数量"] if method == "FNSKU" else ["箱类型号", "出库箱数", "每箱数量"]
                else:
                    keys += ["预报数量", "箱类型号", "总箱数", "箱内产品数", "总数量", "新FNSKU", "预报处理数量"]
                for n, get in _sheet(archive, name, keys):
                    try:
                        code = _text(get(id_key), 100)
                        if not code:
                            raise FBAFileError("缺少领星单号")
                        rec = records.setdefault(code, {"code": code, "method": method, "kind": kind,
                                                        "head": {}, "items": [], "boxes": {}, "parcels": set()})
                        if rec["method"] != method:
                            raise FBAFileError("同一单号出现在两种出库方式里")
                        h = rec["head"]
                        for k, v in (("source_customer", _text(get("客户"), 200)),
                                     ("source_status", _text(get("状态"), 30)),
                                     ("warehouse_label", _text(get("仓库"), 200))):
                            _merge(h, k, v)
                        for field, column in DATE_FIELDS.items():
                            _merge(h, field, _dt(get(column)))
                        if kind == OUT:
                            for field, (column, size) in TEXT_FIELDS.items():
                                _merge(h, field, _text(get(column), size))
                            for field, label, header in RECIPIENT_FIELDS:
                                value = _text(get(header) or get(label), 500)
                                if value and not re.fullmatch(r"[＊*•\s]+", value):
                                    _merge(h.setdefault("recipient_info", {}), field, value)
                            _merge(h, "item_count", _num(get("产品数量")))
                            _merge(h, "box_count", _num(get("总箱数")))
                            parcel = tuple(_text(get(c), 180) for c in ("承运商", "子物流跟踪号", "包裹尺寸", "包裹重量"))
                            if any(parcel):
                                rec["parcels"].add(parcel)
                            if method == "FNSKU":
                                line = _product(get, _num(get("数量")))
                                if line is not None:
                                    rec["items"].append(line)
                            else:
                                _box(rec, get, "箱类型号", "出库箱数", "箱子尺寸", "箱子重量", "每箱数量", new=True)
                        else:
                            counts = get("预报数量")
                            if not _empty(counts):
                                done, forecast = _label_counts(counts)
                                _merge(h, "item_count", done)
                                _merge(h, "forecast_count", forecast)
                            _merge(h, "box_count", _num(get("装箱数量")))
                            # The per-SKU column differs from the repeated per-box total.
                            _box(rec, get, "箱类型号", "总箱数", "尺寸", "重量", "预报处理数量", new=True, relabel_export=True)
                    except FBAFileError as exc:
                        errors.append(f"{name} 第 {n} 行：{exc}")
            if kind == OUT and PACK_SHEET in names:
                for n, get in _sheet(archive, PACK_SHEET, ["退货出库单号", "箱号", "箱型的箱数", "箱内数量"]):
                    try:
                        rec = records.get(_text(get("退货出库单号"), 100))
                        if rec is None or rec["method"] != "FNSKU":
                            raise FBAFileError("没有对应的按 FNSKU 出库单头")
                        _box(rec, get, "箱号", "箱型的箱数", "尺寸", "重量", "箱内数量")
                    except FBAFileError as exc:
                        errors.append(f"{PACK_SHEET} 第 {n} 行：{exc}")
    except (zipfile.BadZipFile, ET.ParseError, KeyError, ProductImportError, StopIteration, IndexError, ValueError) as exc:
        # Keep workbook internals and unrelated data out of the preview.
        if isinstance(exc, FBAFileError):
            raise
        raise FBAFileError("无法读取此领星 Excel，请检查文件类型和表头。") from exc
    for rec in records.values():
        try:
            _finish(rec, warnings)
        except FBAFileError as exc:
            errors.append(f"{rec['code']}：{exc}")
    if not records:
        errors.append("没有找到可以导入的单据。")
    return list(records.values()), errors, warnings
