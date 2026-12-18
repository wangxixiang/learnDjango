from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import get_random_string

from hello.location_directory import LOCATION_HEADERS, _excel
from hello.models import InventorySnapshot, InventorySnapshotRow, Location, UserProfile, Warehouse, WarehouseZone, WMSInstallationState


class LocationDirectoryTests(TestCase):
    def setUp(self):
        admin = get_user_model().objects.create_user(username="location-admin", is_staff=True, is_superuser=True)
        self.warehouse = self.make_warehouse("DIR1")
        self.other = self.make_warehouse("DIR2")
        admin.wms_profile.user_type = UserProfile.UserType.SUPER_ADMIN
        admin.wms_profile.last_warehouse = self.warehouse
        admin.wms_profile.save(update_fields=["user_type", "last_warehouse"])
        WMSInstallationState.objects.update_or_create(singleton=1, defaults={"initialized": True})
        self.client.force_login(admin)
        self.zone = WarehouseZone.objects.create(warehouse=self.warehouse, code="NG", name="不良品区", zone_type="DEFECTIVE")
        self.other_zone = WarehouseZone.objects.create(warehouse=self.other, code="G", name="地堆", zone_type="STORAGE")

    @staticmethod
    def make_warehouse(code):
        return Warehouse.objects.create(name=code, code=code, country="DE", city="Neuss",
                                        postal_code="41460", street_address="Test 1", warehouse_type="OWNED")

    def add_location(self, code, **fields):
        return Location.objects.create(warehouse=self.warehouse, warehouse_zone=self.zone, code=code, **fields)

    def transfer(self, rows):
        content = _excel(LOCATION_HEADERS, rows, "库位", "locations").content
        return SimpleUploadedFile("Position_Import.xlsx", content)

    def test_lists_scope_filter_and_count(self):
        self.add_location("NG21")
        Location.objects.create(warehouse=self.other, warehouse_zone=self.other_zone, code="OTHER")
        response = self.client.get(reverse("zone_directory"), {"minimum": 1})
        self.assertContains(response, "不良品区")
        self.assertNotContains(response, f"zone={self.other_zone.pk}")
        self.assertEqual(list(response.context["page_obj"])[0].location_count, 1)
        self.assertContains(response, reverse("location_directory"))
        response = self.client.get(reverse("location_directory"), {"q": "NG", "page_size": 200})
        self.assertContains(response, "NG21")
        self.assertNotContains(response, "OTHER")
        self.assertContains(response, "未知")
        self.assertEqual(response.context["page_obj"].paginator.per_page, 200)

    def test_lists_open_directly_on_filters_without_duplicate_headers(self):
        for url in ("zone_directory", "location_directory"):
            with self.subTest(url=url):
                response = self.client.get(reverse(url), {"wms_tab": "1"})
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'name="q"')
                self.assertNotContains(response, '<div class="app-content-header">')
                self.assertNotContains(response, '<h1 class="h4 mb-0">')
                self.assertNotContains(response, '<span class="badge text-bg-light border">DIR1</span>')

    def test_directory_pagination_keeps_current_workspace_tab_and_filters(self):
        for number in range(1, 23):
            self.add_location(f"OV{number:02d}")
        url = reverse("location_directory")
        query = {"q": "OV", "zone": self.zone.pk, "page_size": "20", "wms_tab": "1"}
        first = self.client.get(url, query)
        link = f'<a data-wms-same-tab href="?q=OV&amp;zone={self.zone.pk}&amp;page_size=20&amp;wms_tab=1&amp;page=2">下一页</a>'
        self.assertContains(first, link, html=True)
        last = self.client.get(url, {**query, "page": 2})
        self.assertEqual([location.code for location in last.context["page_obj"]], ["OV21", "OV22"])
        self.assertContains(last, link.replace("page=2", "page=1").replace("下一页", "上一页"), html=True)

    def test_create_and_update_both_priorities(self):
        url = reverse("location_directory_create")
        payload = dict(code="NG21", warehouse_zone=self.zone.pk, location_type="FLOOR", priority=21, picking_priority=42)
        self.assertRedirects(self.client.post(url, payload), reverse("location_directory"))
        loc = Location.objects.get(code="NG21")
        self.assertEqual((loc.priority, loc.effective_picking_priority), (21, 42))
        payload.update(code="DO-NOT-RENAME", picking_priority="")
        self.assertRedirects(self.client.post(reverse("location_directory_edit", args=[loc.pk]), payload), reverse("location_directory"))
        loc.refresh_from_db()
        self.assertEqual((loc.code, loc.effective_picking_priority), ("NG21", 21))
        response = self.client.post(url, dict(payload, code="ng21"))
        self.assertContains(response, "已存在相同编码")

    def test_zone_write_and_protected_delete(self):
        url = reverse("zone_directory_create")
        data = {"code": "NEW", "name": "新库区", "zone_type": "STORAGE", "notes": ""}
        self.assertRedirects(self.client.post(url, data), reverse("zone_directory"))
        z = WarehouseZone.objects.get(code="NEW", warehouse=self.warehouse)
        self.client.post(reverse("zone_directory_edit", args=[z.pk]), dict(data, name="已编辑"))
        z.refresh_from_db()
        self.assertEqual(z.name, "已编辑")
        self.add_location("NG22")
        self.client.post(reverse("zone_directory_delete", args=[self.zone.pk]))
        self.assertTrue(WarehouseZone.objects.filter(pk=self.zone.pk).exists())
        self.assertEqual(self.client.get(reverse("zone_directory_delete", args=[z.pk])).status_code, 405)
        self.client.post(reverse("zone_directory_delete", args=[z.pk]))
        self.assertFalse(WarehouseZone.objects.filter(pk=z.pk).exists())

    def test_cross_warehouse_and_permission(self):
        url = reverse("location_directory_create")
        response = self.client.post(url, dict(code="NG21", warehouse_zone=self.other_zone.pk,
                                             location_type="FLOOR", priority=0))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors.get("warehouse_zone"))
        self.assertEqual(self.client.get(reverse("zone_directory_edit", args=[self.other_zone.pk])).status_code, 404)
        worker = get_user_model().objects.create_user(username="worker")
        worker.wms_profile.user_type = UserProfile.UserType.NORMAL_USER
        worker.wms_profile.last_warehouse = self.warehouse
        worker.wms_profile.save(update_fields=["user_type", "last_warehouse"])
        worker.wms_profile.warehouses.add(self.warehouse)
        self.client.force_login(worker)
        self.assertEqual(self.client.get(reverse("location_directory")).status_code, 403)

    def test_xlsx_import_is_atomic_and_idempotent(self):
        url = reverse("location_directory_import")
        rows = [("NG", "NG21", "地堆", 21, 22), ("不良品区 (NG)", "NG22", "地堆", 22, 23)]
        preview = self.client.post(url, {"action": "preview", "file": self.transfer(rows)})
        self.assertContains(preview, "预检查结果")
        self.assertContains(preview, "确认导入")
        self.assertContains(preview, "data-import-spinner")
        self.assertFalse(Location.objects.filter(warehouse=self.warehouse).exists())
        confirm = {"action": "confirm", "token": preview.context["import_token"]}
        self.assertRedirects(self.client.post(url, confirm), reverse("location_directory"))
        self.assertContains(self.client.post(url, confirm), "预检查已失效")
        repeated = self.client.post(url, {"action": "preview", "file": self.transfer(rows)})
        self.assertContains(repeated, "没有需要新增的记录")
        self.assertNotContains(repeated, "确认导入")
        self.assertEqual(Location.objects.filter(warehouse=self.warehouse).count(), 2)
        response = self.client.post(url, {"file": self.transfer([("NG", "NG23", "地堆", 23, 24), ("NG", "NG21", "地堆", 9, 9)])})
        self.assertContains(response, "未导入任何记录")
        self.assertFalse(Location.objects.filter(code="NG23").exists())

    def test_zone_import_rechecks_the_plan_after_preview(self):
        from hello.location_directory import ZONE_HEADERS
        workbook = _excel(ZONE_HEADERS, [("NEW", "新库区", "存储区", "")], "库区", "zones").content
        url = reverse("zone_directory_import")
        preview = self.client.post(url, {"action": "preview", "file": SimpleUploadedFile("zones.xlsx", workbook)})
        self.assertEqual(preview.context["import_preview"]["created"], 1)
        self.assertFalse(WarehouseZone.objects.filter(warehouse=self.warehouse, code="NEW").exists())
        WarehouseZone.objects.create(warehouse=self.warehouse, code="NEW", name="新库区", zone_type="STORAGE")
        response = self.client.post(url, {"action": "confirm", "token": preview.context["import_token"]})
        self.assertContains(response, "库区或库位数据已变化")
        self.assertEqual(WarehouseZone.objects.filter(warehouse=self.warehouse, code="NEW").count(), 1)

    def test_stock_status_and_historical_delete_protection(self):
        stocked = self.add_location("NG21")
        self.add_location("NG22")
        snapshot = InventorySnapshot.objects.create(snapshot_no="DIR-1", snapshot_at=timezone.now(), source_sha256=get_random_string(60))
        InventorySnapshotRow.objects.create(
            snapshot=snapshot, warehouse=self.warehouse, location=stocked, source_location=stocked.code,
            source_total_stock=3, source_unboxed_inventory=3, source_locked_inventory=0,
        )
        self.assertContains(self.client.get(reverse("location_directory"), {"empty": "no"}), "NG21")
        self.assertNotContains(self.client.get(reverse("location_directory"), {"empty": "yes"}), "NG21")
        self.client.post(reverse("location_directory_delete", args=[stocked.pk]))
        self.assertTrue(Location.objects.filter(pk=stocked.pk).exists())
