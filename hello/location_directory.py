import hashlib
import re
import secrets
from io import BytesIO
from zipfile import BadZipFile, ZipFile

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST

from hello.business_security import _authorize_business
from hello.models import Inventory, InventorySnapshot, InventorySnapshotRow, Location, Warehouse, WarehouseZone
from hello.product_import import ProductImportError, _worksheet_rows
from hello.snapshot_uploads import discard_staged_upload, stage_uploaded_file, staged_upload_path

ZONE_HEADERS = ("库区编码", "库区名称", "库区类型", "备注")
LOCATION_HEADERS = ("所属库区", "库位编码", "库位类型", "拣货单库位展示优先级", "拣货推荐优先级")
ZONE = "zone"
LOCATION = "location"


def _authorize(request, write=False):
    return _authorize_business(request, "manage_warehouses", write=write)


def _records(warehouse, kind):
    model = WarehouseZone if kind == ZONE else Location
    return model.objects.filter(warehouse=warehouse)


def _choices(enum):
    return {str(value): str(value) for value, label in enum.choices} | {str(label): str(value) for value, label in enum.choices}


def _nonnegative_text(value):
    return int(value) if re.fullmatch(r"[0-9]{1,9}", value or "") else None


class ZoneForm(forms.ModelForm):
    class Meta:
        model = WarehouseZone
        fields = ("code", "name", "zone_type", "notes")
        labels = dict(code="库区编码", name="库区名称", zone_type="库区类型", notes="备注")
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}


class LocationForm(forms.ModelForm):
    priority = forms.IntegerField(label="拣货单库位展示优先级", initial=0, min_value=0, max_value=2147483647)
    picking_priority = forms.IntegerField(label="拣货推荐优先级", required=False, min_value=0, max_value=2147483647, help_text="留空时与展示优先级相同。")

    class Meta:
        model = Location
        fields = ("code", "warehouse_zone", "location_type", "priority", "picking_priority")
        labels = dict(code="库位编码", warehouse_zone="所属库区", location_type="库位类型")

    def __init__(self, warehouse, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["warehouse_zone"].queryset = WarehouseZone.objects.filter(warehouse=warehouse).order_by("code")
        self.fields["warehouse_zone"].label_from_instance = lambda zone: f"{zone.name} ({zone.code})"


def _form(kind, warehouse, data=None, obj=None):
    form = ZoneForm(data, instance=obj) if kind == ZONE else LocationForm(warehouse, data, instance=obj)
    form.instance.warehouse = warehouse
    if obj:
        # The source codes appear in historical exports and warehouse layouts.
        form.fields["code"].disabled = True
    for field in form.fields.values():
        widget = field.widget
        widget.attrs["class"] = "form-select" if isinstance(widget, forms.Select) else "form-control"
    return form


def _filtered(request, warehouse, kind):
    data = request.GET
    qs = _records(warehouse, kind)
    q = data.get("q", "").strip()
    selected_type = data.get("type", "")
    if kind == ZONE:
        qs = qs.annotate(location_count=Count("locations"))
        if q:
            qs = qs.filter(name__icontains=q) if data.get("search_by") == "name" else qs.filter(code__icontains=q)
        if selected_type:
            qs = qs.filter(zone_type=selected_type)
        for key, op in (("minimum", "gte"), ("maximum", "lte")):
            value = _nonnegative_text(data.get(key))
            if value is not None:
                qs = qs.filter(**{f"location_count__{op}": value})
        return qs.order_by("code"), None

    snapshot = InventorySnapshot.objects.filter(rows__warehouse=warehouse).first()
    live_stock = Inventory.objects.filter(location_id=OuterRef("pk"), quantity__gt=0)
    qs = qs.select_related("warehouse_zone", "manual_lock").annotate(live_stock=Exists(live_stock))
    occupied = Q(live_stock=True)
    if snapshot:
        snapshot_stock = InventorySnapshotRow.objects.filter(
            snapshot=snapshot, warehouse=warehouse, location_id=OuterRef("pk"), source_unboxed_inventory__gt=0,
        )
        qs = qs.annotate(snapshot_stock=Exists(snapshot_stock))
        occupied |= Q(snapshot_stock=True)
    if q:
        qs = qs.filter(code__icontains=q)
    if selected_type:
        qs = qs.filter(location_type=selected_type)
    zone = _nonnegative_text(data.get("zone"))
    if zone is not None:
        qs = qs.filter(warehouse_zone_id=zone)
    empty = data.get("empty", "")
    if empty == "no":
        qs = qs.filter(occupied)
    elif empty == "yes":
        qs = qs.exclude(occupied) if snapshot else qs.none()
    sort = {
        "priority": ("-priority", "code"),
        "picking_priority": ("-effective_picking_priority", "code"),
    }.get(data.get("sort"), ("code",))
    if data.get("sort") == "picking_priority":
        from django.db.models.functions import Coalesce
        qs = qs.annotate(effective_picking_priority=Coalesce("picking_priority", "priority"))
    return qs.order_by(*sort), snapshot


@require_http_methods(["GET"])
def directory_list(request, kind):
    warehouse = _authorize(request)
    qs, snapshot = _filtered(request, warehouse, kind)
    sizes = (20, 50, 100, 200)
    size = _nonnegative_text(request.GET.get("page_size"))
    size = size if size in sizes else sizes[0]
    page = Paginator(qs, size).get_page(request.GET.get("page"))
    query = request.GET.copy()
    for key in ("page", "wms_tab"):
        query.pop(key, None)
    all_filters = query.copy()
    all_filters.pop("page_size", None)
    return render(request, "hello/location_directory.html", {
        "kind": kind, "warehouse": warehouse, "snapshot": snapshot, "page_obj": page,
        "sizes": sizes, "page_size": size, "filter_query": query.urlencode(),
        "filters": all_filters.items(), "selected": request.GET,
        "types": (WarehouseZone.ZoneType if kind == ZONE else Location.LocationType).choices,
        "zones": _records(warehouse, ZONE).order_by("code"),
    })


@require_http_methods(["GET", "POST"])
def directory_edit(request, kind, pk=None):
    warehouse = _authorize(request, write=request.method == "POST")
    qs = _records(warehouse, kind)
    obj = get_object_or_404(qs, pk=pk) if pk else None
    form = _form(kind, warehouse, request.POST if request.method == "POST" else None, obj)
    if request.method == "POST" and form.is_valid():
        if qs.filter(code__iexact=form.cleaned_data["code"]).exclude(pk=pk).exists():
            form.add_error("code", "当前仓库已存在相同编码。")
        elif obj is not None and (
            (kind == LOCATION and {"code", "warehouse_zone", "location_type"}.intersection(form.changed_data)
             and obj.overage_balances.exists())
            or (kind == ZONE and {"code", "zone_type"}.intersection(form.changed_data)
                and obj.locations.filter(overage_balances__isnull=False).exists())
        ):
            form.add_error(None, "该库区或库位已有盘盈记录，不能更改编码、类型或所属库区。")
        else:
            try:
                with transaction.atomic():
                    form.save()
            except IntegrityError:
                form.add_error("code", "保存失败，可能有同名记录。请刷新后重试。")
            else:
                messages.success(request, "已保存。")
                return redirect(f"{kind}_directory")
    return render(request, "hello/location_directory_form.html", {"kind": kind, "form": form, "object": obj})


@require_POST
def directory_delete(request, kind, pk):
    warehouse = _authorize(request, write=True)
    try:
        with transaction.atomic():
            obj = get_object_or_404(_records(warehouse, kind).select_for_update(), pk=pk)
            if kind == LOCATION and InventorySnapshotRow.objects.filter(warehouse=warehouse).filter(
                Q(location=obj) | Q(source_location__iexact=obj.code)
            ).exists():
                messages.error(request, "该库位已出现在库存快照中，不能删除。")
            else:
                obj.delete()
                messages.success(request, "已删除。")
    except ProtectedError:
        messages.error(request, "该记录已有库位、库存、库存流水或锁定引用，不能删除。")
    return redirect(f"{kind}_directory")


def _parse_workbook(upload, headers):
    with ZipFile(upload) as archive:
        if sum(item.file_size for item in archive.infolist()) > 25 * 1024 * 1024:
            raise ValueError("工作簿解压后过大。")
        rows = iter(_worksheet_rows(archive))
        _, first = next(rows, (0, {}))
        columns = {(value or "").strip().split("/")[-1]: column for column, value in first.items()}
        required = headers[:-1] if headers == ZONE_HEADERS else headers[:3]
        if not all(name in columns for name in required):
            raise ValueError("首行表头不匹配。请使用本页模板或领星库位工作簿。")
        for index, cells in rows:
            if index > 10001:
                raise ValueError("单次最多导入 10,000 行。")
            row = [(cells.get(columns.get(name)) or "").strip() for name in headers]
            if any(row):
                yield index, row


def _priority(value, fallback):
    if not value:
        return fallback
    if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) > 2147483647:
        raise ValueError("优先级必须是非负整数。")
    return int(value)


def _known(model, warehouse):
    return {obj.code.strip().casefold(): obj for obj in model.objects.filter(warehouse=warehouse)}


def _import_entries(warehouse, kind, parsed):
    zones = _known(WarehouseZone, warehouse)
    existing = zones if kind == ZONE else _known(Location, warehouse)
    pending = []
    skipped = 0
    visited = set()
    for index, row in parsed:
        try:
            if kind == ZONE:
                code, name, category, notes = row
                attrs = dict(code=code, name=name, notes=notes, zone_type=_choices(WarehouseZone.ZoneType).get(category, ""))
                model = WarehouseZone
            else:
                zone_code, code, category, display, picking = row
                alias = re.search(r"\(([^()]*)\)$", zone_code)
                zone = zones.get((alias[1] if alias else zone_code).strip().casefold())
                if zone is None:
                    raise ValueError(f"找不到所属库区：{zone_code}")
                priority = _priority(display, 0)
                attrs = dict(code=code, warehouse_zone=zone,
                             location_type=_choices(Location.LocationType).get(category, ""),
                             priority=priority, picking_priority=_priority(picking, None))
                model = Location
            canonical = code.casefold()
            if not canonical or canonical in visited:
                raise ValueError(f"编码为空或在文件中重复：{code}")
            visited.add(canonical)
            obj = model(warehouse=warehouse, **attrs)
            obj.full_clean(validate_constraints=False)
            match = existing.get(canonical)
            if match:
                for key, value in attrs.items():
                    if key == "picking_priority":
                        if value is None:
                            value = obj.priority
                        if value == match.effective_picking_priority:
                            continue
                    elif key == "code" and value.casefold() == match.code.casefold():
                        continue
                    elif getattr(match, key) == value:
                        continue
                    raise ValueError(f"已存在的编码 {code} 与导入内容不一致，请编辑该行；不会覆盖。")
                skipped += 1
            else:
                pending.append(obj)
        except (ValueError, ValidationError) as error:
            detail = " ".join(error.messages) if isinstance(error, ValidationError) else str(error)
            raise ValueError(f"第 {index} 行：{detail}") from error
    if not pending and not skipped:
        raise ValueError("工作簿没有可导入的记录。")
    return pending, skipped


DIRECTORY_IMPORT_MAX_BYTES = 5 * 1024 * 1024


def _directory_import_plan(path, headers, warehouse, kind):
    if path.stat().st_size > DIRECTORY_IMPORT_MAX_BYTES:
        raise ValidationError("请选择不超过 5 MB 的 .xlsx 文件。")
    content = path.read_bytes()
    if len(content) > DIRECTORY_IMPORT_MAX_BYTES:
        raise ValidationError("请选择不超过 5 MB 的 .xlsx 文件。")
    parsed = list(_parse_workbook(BytesIO(content), headers))
    pending, skipped = _import_entries(warehouse, kind, parsed)
    signature = hashlib.sha256(content)
    signature.update(repr((sorted(obj.code for obj in pending), skipped)).encode("utf-8"))
    return pending, skipped, signature.hexdigest()


@never_cache
@require_http_methods(["GET", "POST"])
def directory_import(request, kind):
    warehouse = _authorize(request, write=request.method == "POST")
    key = f"directory_import_{kind}"
    headers = ZONE_HEADERS if kind == ZONE else LOCATION_HEADERS
    context = {"kind": kind, "importing": True}
    if request.method == "POST":
        action = request.POST.get("action", "preview")
        pending = request.session.get(key, {})
        token = None
        try:
            if action == "preview":
                upload = request.FILES.get("file")
                if not upload or upload.size > DIRECTORY_IMPORT_MAX_BYTES:
                    raise ValidationError("请选择不超过 5 MB 的 .xlsx 文件。")
                request.session.pop(key, None)
                discard_staged_upload(pending.get("token"))
                token, filename = stage_uploaded_file(upload)
                path = staged_upload_path(token, filename)
                planned, skipped, signature = _directory_import_plan(path, headers, warehouse, kind)
                context["import_preview"] = {"filename": filename, "created": len(planned), "skipped": skipped}
                if planned:
                    request.session[key] = {"token": token, "filename": filename, "warehouse": warehouse.pk,
                                            "user": request.user.pk, "signature": signature}
                    context["import_token"] = token
                else:
                    discard_staged_upload(token)
                return render(request, "hello/location_directory_form.html", context)
            submitted = request.POST.get("token", "")
            if (
                action not in {"confirm", "cancel"} or not submitted.isascii() or len(submitted) != 32
                or not secrets.compare_digest(pending.get("token", ""), submitted)
                or pending.get("warehouse") != warehouse.pk or pending.get("user") != request.user.pk
            ):
                raise ValidationError("预检查已失效或仓库已切换，请重新上传。")
            token = submitted
            request.session.pop(key, None)
            if action == "cancel":
                discard_staged_upload(token)
                return redirect(f"{kind}_directory_import")
            path = staged_upload_path(token, pending["filename"])
            with transaction.atomic():
                Warehouse.objects.select_for_update().get(pk=warehouse.pk)
                planned, skipped, signature = _directory_import_plan(path, headers, warehouse, kind)
                if not secrets.compare_digest(signature, pending["signature"]):
                    raise ValidationError("库区或库位数据已变化，请重新上传预检查。")
                _records(warehouse, kind).bulk_create(planned)
            discard_staged_upload(token)
            messages.success(request, f"导入完成：新增 {len(planned)} 条，跳过 {skipped} 条完全匹配的记录。")
            return redirect(f"{kind}_directory")
        except ValidationError as error:
            discard_staged_upload(token)
            messages.error(request, "未导入任何记录。" + " ".join(error.messages))
        except (BadZipFile, ProductImportError, ValueError) as error:
            discard_staged_upload(token)
            messages.error(request, f"未导入任何记录。{error}")
        except (IntegrityError, OperationalError, OSError):
            discard_staged_upload(token)
            messages.error(request, "未导入任何记录。文件不可用、编码冲突或数据库暂时忙，请重新上传。")
    return render(request, "hello/location_directory_form.html", context)

def _excel(headers, rows, title, filename):
    # Inline strings keep spreadsheet-looking values as text, not formulas.
    from xml.sax.saxutils import escape
    parts = {
        "[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/></Types>',
        "_rels/.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/_rels/workbook.xml.rels": '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/></Relationships>',
        "xl/workbook.xml": f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="{title}" sheetId="1" r:id="rId1"/></sheets></workbook>',
    }
    destination = BytesIO()
    with ZipFile(destination, "w") as archive:
        for path, content in parts.items():
            archive.writestr(path, content)
        from itertools import chain
        with archive.open("xl/worksheets/sheet1.xml", "w") as sheet:
            sheet.write(b'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>')
            for number, row in enumerate(chain((headers,), rows), 1):
                cells = []
                for i, value in enumerate(row):
                    ref = f"{chr(65+i)}{number}"
                    if isinstance(value, int):
                        cells.append(f'<c r="{ref}"><v>{value}</v></c>')
                    else:
                        value = escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value)))
                        cells.append(f'<c r="{ref}" t="inlineStr"><is><t xml:space="preserve">{value}</t></is></c>')
                sheet.write((f'<row r="{number}">' + "".join(cells) + "</row>").encode("utf-8"))
            sheet.write(b"</sheetData></worksheet>")
    response = HttpResponse(destination.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return response


@require_http_methods(["GET"])
def directory_export(request, kind):
    warehouse = _authorize(request)
    template = request.GET.get("template") == "1"
    if kind == ZONE:
        rows = () if template else ((z.code, z.name, z.get_zone_type_display(), z.notes) for z in _filtered(request, warehouse, kind)[0].iterator())
        return _excel(ZONE_HEADERS, rows, "库区", "warehouse-zones-template" if template else "warehouse-zones")
    rows = () if template else ((loc.warehouse_zone.code if loc.warehouse_zone else "", loc.code,
        loc.get_location_type_display(), loc.priority, loc.effective_picking_priority) for loc in _filtered(request, warehouse, kind)[0].iterator())
    return _excel(LOCATION_HEADERS, rows, "库位", "locations-template" if template else "locations")
