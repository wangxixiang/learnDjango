from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import tempfile
from xml.sax.saxutils import escape
import zipfile

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from hello.models import Inventory, InventorySnapshot, InventorySnapshotRow
from hello.snapshot_import import (
    EXPECTED_HEADERS,
    SnapshotImportError,
    import_inventory_snapshot,
    parse_snapshot_filename,
    read_snapshot_rows,
)


def make_workbook(rows, headers=EXPECTED_HEADERS):
    """Build a small inline-string XLSX matching the uploaded export schema."""
    workbook_bytes = BytesIO()
    with zipfile.ZipFile(workbook_bytes, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "xl/workbook.xml",
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>',
        )
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="worksheet" Target="worksheets/sheet1.xml"/>'
            '</Relationships>',
        )
        all_rows = [headers, *rows]
        sheet_rows = []
        for row_number, values in enumerate(all_rows, start=1):
            cells = []
            for col_index, value in enumerate(values):
                col = ""
                n = col_index + 1
                while n:
                    n, rem = divmod(n - 1, 26)
                    col = chr(65 + rem) + col
                reference = f"{col}{row_number}"
                if value is None:
                    continue
                if col_index >= 8:
                    cells.append(f'<c r="{reference}"><v>{escape(str(value))}</v></c>')
                else:
                    cells.append(
                        f'<c r="{reference}" t="inlineStr"><is><t>{escape(str(value))}</t>'
                        "</is></c>"
                    )
            sheet_rows.append(f'<row r="{row_number}">{"".join(cells)}</row>')
        archive.writestr(
            "xl/worksheets/sheet1.xml",
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f'<sheetData>{"".join(sheet_rows)}</sheetData></worksheet>',
        )
    return workbook_bytes.getvalue()


def sample_row(sku="SKU-1", location="A-01", quantity="12"):
    return [
        f"fn-{sku}", sku, "商品名称", "仓库一 (WH1)", "客户一 (C1)", location,
        "存储区", "良品", quantity, quantity, "0",
    ]


class InventorySnapshotImportTests(TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.workbook_path = Path(self.temp_dir.name) / "ReturnedInventory_20261209221051.xlsx"
        self.workbook_path.write_bytes(make_workbook([sample_row(), sample_row("SKU-2", "A-02", "2")]))

    def test_filename_time_is_interpreted_as_beijing_then_stored_as_utc(self):
        snapshot_no, snapshot_at = parse_snapshot_filename(self.workbook_path.name)

        self.assertEqual(snapshot_no, "20261209221051")
        self.assertEqual(snapshot_at, datetime(2026, 12, 9, 14, 10, 51, tzinfo=timezone.utc))

    def test_uploaded_export_columns_and_integer_values_are_read_flat(self):
        rows = read_snapshot_rows(self.workbook_path)

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["source_fn_sku"], "fn-SKU-1")
        self.assertEqual(rows[0]["source_warehouse"], "仓库一 (WH1)")
        self.assertEqual(rows[0]["source_total_stock"], 12)
        self.assertEqual(rows[1]["source_total_stock"], 2)
        self.assertEqual(rows[1]["source_location"], "A-02")

    def test_fractional_stock_values_are_rejected(self):
        fractional_path = Path(self.temp_dir.name) / "fractional_20261209221052.xlsx"
        fractional_path.write_bytes(make_workbook([sample_row("SKU-FRACTIONAL", quantity="2.5")]))
        with self.assertRaisesRegex(SnapshotImportError, "must contain an integer"):
            read_snapshot_rows(fractional_path)

    def test_import_is_atomic_idempotent_and_does_not_change_live_inventory(self):
        live_before = Inventory.objects.count()

        snapshot, imported_count, already_imported = import_inventory_snapshot(self.workbook_path)
        again, second_count, second_already_imported = import_inventory_snapshot(self.workbook_path)

        self.assertEqual(imported_count, 2)
        self.assertFalse(already_imported)
        self.assertEqual(again.pk, snapshot.pk)
        self.assertEqual(second_count, 0)
        self.assertTrue(second_already_imported)
        self.assertEqual(snapshot.rows.count(), 2)
        self.assertEqual(InventorySnapshotRow.objects.count(), 2)
        self.assertEqual(InventorySnapshot.objects.count(), 1)
        self.assertEqual(Inventory.objects.count(), live_before)
        self.assertTrue(snapshot.snapshot_at.tzinfo)
        self.assertIsNone(snapshot.rows.first().location_id)

    def test_different_file_with_same_snapshot_number_is_rejected(self):
        import_inventory_snapshot(self.workbook_path)
        changed = Path(self.temp_dir.name) / "different_20261209221051.xlsx"
        changed.write_bytes(make_workbook([sample_row(quantity="99")]))

        with self.assertRaisesRegex(SnapshotImportError, "different workbook"):
            import_inventory_snapshot(changed)

        self.assertEqual(InventorySnapshot.objects.count(), 1)
        self.assertEqual(InventorySnapshotRow.objects.count(), 2)

    def test_invalid_headers_are_rejected_before_database_write(self):
        bad_path = Path(self.temp_dir.name) / "bad_20261209221052.xlsx"
        bad_path.write_bytes(make_workbook([sample_row()], headers=("sku",)))

        with self.assertRaisesRegex(SnapshotImportError, "Unexpected workbook columns"):
            import_inventory_snapshot(bad_path)

        self.assertFalse(InventorySnapshot.objects.exists())

    def test_management_command_dry_run_validates_without_database_writes(self):
        from io import StringIO

        output = StringIO()
        call_command("import_inventory_snapshot", str(self.workbook_path), "--dry-run", stdout=output)

        self.assertIn("Rows validated: 2", output.getvalue())
        self.assertFalse(InventorySnapshot.objects.exists())

    def test_management_command_reports_invalid_file_cleanly(self):
        with self.assertRaises(CommandError):
            call_command("import_inventory_snapshot", str(Path(self.temp_dir.name) / "missing.xlsx"))
