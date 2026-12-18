from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from hello.models import Inventory, InventorySnapshot, InventorySnapshotRow, Warehouse
from hello.snapshot_uploads import MAX_UPLOAD_BYTES, STAGING_PREFIX, discard_staged_upload, stage_uploaded_file
from hello.tests.management_utils import grant_wms_access
from hello.tests.test_inventory_snapshot_import import make_workbook, sample_row


class InventorySnapshotUploadTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="snapshot-uploader", password="password")
        self.warehouse = Warehouse.objects.create(name="Upload warehouse", code="WH1", warehouse_type="OWNED", country="DE", postal_code="10115", city="Berlin", street_address="Upload 1")
        grant_wms_access(self.user, self.warehouse, "view_inventory_wms")
        self.client.force_login(self.user)

    def file_bytes(self, rows=None):
        row = sample_row()
        row[3] = self.warehouse.code
        return make_workbook(rows or [row])

    def upload(self, content=None, name="Export_20261209221051.xlsx"):
        return self.client.post(reverse("inventory_snapshot_import"), {
            "action": "upload",
            "workbook": SimpleUploadedFile(name, content if content is not None else self.file_bytes(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        })

    def confirm(self, response, *, workspace=False):
        url = reverse("inventory_snapshot_import")
        return self.client.post(url + ("?wms_tab=1" if workspace else ""), {
            "action": "confirm", "token": response.context["token"],
        })

    def tearDown(self):
        discard_staged_upload(self.client.session.get("snapshot_upload_token"))
        super().tearDown()

    def test_normal_upload_prechecks_without_writing_then_confirm_imports(self):
        live_before = Inventory.objects.count()
        preview = self.upload()
        self.assertEqual(preview.status_code, 200)
        self.assertEqual(preview.context["preview"]["filename"], "Export_20261209221051.xlsx")
        self.assertEqual(preview.context["preview"]["snapshot_at"], datetime(2026, 12, 9, 14, 10, 51, tzinfo=timezone.utc))
        self.assertEqual(preview.context["preview"]["row_count"], 1)
        self.assertEqual(preview.context["preview"]["error_count"], 0)
        self.assertEqual(preview.context["preview"]["warehouse_names"], ["WH1"])
        self.assertEqual(InventorySnapshot.objects.count(), 0)

        imported = self.confirm(preview)
        snapshot = InventorySnapshot.objects.get()
        self.assertContains(imported, "导入成功")
        target = reverse("inventory_snapshot_list")
        self.assertContains(imported, f'href="{target}"')
        inventory_list = self.client.get(target)
        self.assertEqual(snapshot.snapshot_no, "20261209221051")
        self.assertEqual(snapshot.source_file, "Export_20261209221051.xlsx")
        self.assertEqual(snapshot.rows.count(), 1)
        self.assertEqual(Inventory.objects.count(), live_before)
        self.assertContains(inventory_list, reverse("inventory_snapshot_detail", args=[snapshot.pk]))
        detail = self.client.get(reverse("inventory_snapshot_detail", args=[snapshot.pk]))
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "SKU-1")

    def test_duplicate_rows_are_reported_and_duplicate_file_import_is_idempotent(self):
        row = sample_row()
        row[3] = self.warehouse.code
        content = make_workbook([row, row])
        preview = self.upload(content)
        self.assertEqual(preview.context["preview"]["duplicate_count"], 1)
        self.confirm(preview)
        duplicate_preview = self.upload(content)
        self.assertTrue(duplicate_preview.context["preview"]["existing_same_file"])
        duplicate_result = self.confirm(duplicate_preview)
        self.assertContains(duplicate_result, "此前已导入")
        self.assertEqual(InventorySnapshot.objects.count(), 1)
        self.assertEqual(InventorySnapshotRow.objects.count(), 2)

    def test_workspace_success_waits_for_the_return_button(self):
        target = reverse("inventory_snapshot_list") + "?wms_tab=1"
        imported = self.confirm(self.upload(), workspace=True)
        self.assertContains(imported, "导入成功")
        self.assertNotContains(imported, "data-wms-import-complete=")
        self.assertContains(
            imported,
            f'<a class="btn btn-primary" data-wms-same-tab href="{target}">返回库存快照</a>',
            html=True,
        )
        self.assertContains(self.client.get(target), InventorySnapshot.objects.get().snapshot_no)

    def test_invalid_extension_size_and_workbook_content_are_rejected(self):
        bad_extension = self.upload(b"not xlsx", "file_20261209221052.csv")
        self.assertEqual(bad_extension.status_code, 400)
        oversized = self.upload(b"x" * (MAX_UPLOAD_BYTES + 1), "big_20261209221053.xlsx")
        self.assertEqual(oversized.status_code, 400)
        invalid_workbook = self.upload(b"not a zip", "broken_20261209221054.xlsx")
        self.assertEqual(invalid_workbook.status_code, 400)
        self.assertEqual(InventorySnapshot.objects.count(), 0)

    def test_denied_expiry_directory_listing_does_not_block_new_upload_staging(self):
        with TemporaryDirectory() as temp_dir:
            staging_root = Path(temp_dir)
            with patch("hello.snapshot_uploads.STAGING_ROOT", staging_root), patch.object(
                Path, "iterdir", side_effect=PermissionError("directory listing denied")
            ):
                token, filename = stage_uploaded_file(SimpleUploadedFile("Stock_20261209221051.xlsx", b"xlsx"))
                self.assertTrue((staging_root / f"{STAGING_PREFIX}{token}" / filename).is_file())
                discard_staged_upload(token)

    def test_missing_filename_time_is_reported_as_one_error(self):
        response = self.upload(self.file_bytes(), "no_timestamp.xlsx")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.context["preview"]["error_count"], 1)
        self.assertEqual(InventorySnapshot.objects.count(), 0)

    def test_precheck_counts_each_invalid_data_row(self):
        first = sample_row("BAD-1")
        second = sample_row("BAD-2")
        for row in (first, second):
            row[3] = self.warehouse.code
            row[8] = "not-a-number"
        response = self.upload(make_workbook([first, second]), "InvalidRows_20261209221056.xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["preview"]["row_count"], 0)
        self.assertEqual(response.context["preview"]["error_count"], 2)
        self.assertEqual(InventorySnapshot.objects.count(), 0)

    def test_unmatched_local_warehouse_keeps_source_rows_in_snapshot(self):
        row = sample_row()
        row[3] = "External unmatched warehouse"
        preview = self.upload(make_workbook([row]), "Unmatched_20261209221055.xlsx")
        self.confirm(preview)
        stored = InventorySnapshotRow.objects.get()
        self.assertIsNone(stored.warehouse_id)
        self.assertEqual(stored.source_warehouse, "External unmatched warehouse")

    def test_failed_detail_bulk_insert_rolls_back_snapshot_and_rows(self):
        preview = self.upload()
        live_before = Inventory.objects.count()
        with patch("hello.snapshot_import.InventorySnapshotRow.objects.bulk_create", side_effect=RuntimeError("internal failure")):
            result = self.confirm(preview)
        self.assertEqual(result.status_code, 400)
        self.assertEqual(InventorySnapshot.objects.count(), 0)
        self.assertEqual(InventorySnapshotRow.objects.count(), 0)
        self.assertEqual(Inventory.objects.count(), live_before)
        self.assertNotContains(result, "internal failure", status_code=400)

    def test_missing_permission_is_forbidden_and_anonymous_user_uses_login_redirect(self):
        stranger = get_user_model().objects.create_user(username="snapshot-no-import-permission", password="password")
        grant_wms_access(stranger, self.warehouse, "view_inbound_orders")
        stranger.groups.clear()
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(reverse("inventory_snapshot_import")).status_code, 403)
        self.assertEqual(self.upload().status_code, 403)
        self.assertEqual(InventorySnapshot.objects.count(), 0)
        self.client.logout()
        response = self.client.get(reverse("inventory_snapshot_import"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])
