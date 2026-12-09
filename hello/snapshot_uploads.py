"""Short-lived staging helpers for the inventory snapshot upload workflow."""

from __future__ import annotations

from collections import Counter
import hashlib
import shutil
import tempfile
import time
from pathlib import Path, PureWindowsPath
from uuid import UUID, uuid4
import zipfile

from django.core.exceptions import ValidationError
from hello.models import InventorySnapshot
from hello.snapshot_import import SnapshotImportError, parse_snapshot_filename, read_snapshot_rows


MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_XLSX_UNCOMPRESSED_BYTES = 50 * 1024 * 1024
MAX_XLSX_ENTRIES = 2048
STAGING_TTL_SECONDS = 60 * 60
STAGING_ROOT = Path(tempfile.gettempdir())
STAGING_PREFIX = "learn_django_snapshot_upload_"


def safe_upload_name(name: str) -> str:
    basename = PureWindowsPath(str(name)).name
    basename = Path(basename).name
    if not basename or basename in {".", ".."} or "\x00" in basename:
        raise ValidationError("文件名无效。")
    if Path(basename).suffix.lower() != ".xlsx":
        raise ValidationError("仅支持 .xlsx 文件。")
    return basename


def _token_directory(token: str) -> Path:
    try:
        safe_token = UUID(hex=token).hex
    except (ValueError, TypeError, AttributeError) as error:
        raise ValidationError("上传预检查已失效，请重新选择文件。") from error
    return STAGING_ROOT / f"{STAGING_PREFIX}{safe_token}"


def _cleanup_expired():
    try:
        STAGING_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    except OSError:
        # Upload staging will report a precise failure if it also cannot create
        # its token directory; expiry cleanup itself must not block a valid upload.
        return
    cutoff = time.time() - STAGING_TTL_SECONDS
    try:
        candidates = STAGING_ROOT.iterdir()
        for candidate in candidates:
            if (candidate.name.startswith(STAGING_PREFIX) and candidate.is_dir()
                    and not candidate.is_symlink() and candidate.stat().st_mtime < cutoff):
                shutil.rmtree(candidate)
    except OSError:
        # Directory enumeration can be denied on Windows even when creating a
        # child staging directory is allowed. Treat cleanup as best effort.
        return


def discard_staged_upload(token: str | None):
    if not token:
        return
    try:
        folder = _token_directory(token)
    except ValidationError:
        return
    if folder.parent == STAGING_ROOT and folder.is_dir() and not folder.is_symlink():
        shutil.rmtree(folder, ignore_errors=True)


def stage_uploaded_file(upload):
    filename = safe_upload_name(upload.name)
    if upload.size is not None and upload.size > MAX_UPLOAD_BYTES:
        raise ValidationError("文件超过 10 MB，无法上传。")
    _cleanup_expired()
    token = uuid4().hex
    folder = _token_directory(token)
    folder.mkdir(mode=0o700, parents=False, exist_ok=False)
    target = folder / filename
    total = 0
    try:
        with target.open("xb") as destination:
            for chunk in upload.chunks():
                total += len(chunk)
                if total > MAX_UPLOAD_BYTES:
                    raise ValidationError("文件超过 10 MB，无法上传。")
                destination.write(chunk)
    except Exception:
        discard_staged_upload(token)
        raise
    return token, filename


def staged_upload_path(token: str, filename: str) -> Path:
    safe_name = safe_upload_name(filename)
    folder = _token_directory(token)
    if folder.parent != STAGING_ROOT or not folder.is_dir() or folder.is_symlink():
        raise ValidationError("上传预检查已失效，请重新选择文件。")
    if time.time() - folder.stat().st_mtime > STAGING_TTL_SECONDS:
        discard_staged_upload(token)
        raise ValidationError("上传预检查已过期，请重新选择文件。")
    path = folder / safe_name
    if not path.is_file() or path.is_symlink() or path.parent != folder:
        raise ValidationError("上传文件不存在，请重新选择文件。")
    return path


def _validate_xlsx_container(path: Path):
    try:
        with zipfile.ZipFile(path) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_XLSX_ENTRIES:
                raise SnapshotImportError("Excel 文件包含过多内部项目。")
            if sum(item.file_size for item in entries) > MAX_XLSX_UNCOMPRESSED_BYTES:
                raise SnapshotImportError("Excel 解压后体积超过限制。")
            names = {item.filename for item in entries}
            if "xl/workbook.xml" not in names or "xl/_rels/workbook.xml.rels" not in names:
                raise SnapshotImportError("文件内容不是有效的领星 Excel 工作簿。")
    except zipfile.BadZipFile as error:
        raise SnapshotImportError("文件内容不是有效的 .xlsx 工作簿。") from error


def precheck_snapshot_upload(path: Path, filename: str) -> dict:
    filename = safe_upload_name(filename)
    snapshot_no, snapshot_at = parse_snapshot_filename(filename)
    _validate_xlsx_container(path)
    rows, row_errors = read_snapshot_rows(path, collect_errors=True)
    row_fingerprints = [tuple(sorted(row.items())) for row in rows]
    duplicate_count = sum(count - 1 for count in Counter(row_fingerprints).values() if count > 1)
    warehouse_names = sorted({row["source_warehouse"].strip() for row in rows if row["source_warehouse"].strip()})
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    existing_same_file = InventorySnapshot.objects.filter(source_sha256=digest.hexdigest()).first()
    snapshot_conflict = InventorySnapshot.objects.filter(
        source_system="LINGXING", snapshot_no=snapshot_no
    ).exclude(source_sha256=digest.hexdigest()).exists()
    errors = len(row_errors) + (1 if snapshot_conflict else 0)
    if snapshot_conflict:
        message = "该快照号已存在其他文件，请勿覆盖已有快照。"
    elif row_errors:
        message = f"发现 {len(row_errors)} 条错误记录，请修正文件后重新上传。"
    elif existing_same_file:
        message = "该文件已导入；确认后将按幂等规则返回已有快照。"
    else:
        message = "文件校验通过，可以确认导入。"
    return {
        "filename": filename,
        "snapshot_no": snapshot_no,
        "snapshot_at": snapshot_at,
        "row_count": len(rows),
        "error_count": errors,
        "duplicate_count": duplicate_count,
        "warehouse_names": warehouse_names,
        "existing_same_file": existing_same_file,
        "snapshot_conflict": snapshot_conflict,
        "validation_errors": [str(error) for error in row_errors[:5]],
        "message": message,
    }
