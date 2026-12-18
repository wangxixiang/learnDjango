from datetime import datetime, time, timedelta, timezone as datetime_timezone
from zoneinfo import ZoneInfo
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hello.models import (
    Customer, CustomerProduct, Inventory, InventorySnapshot, InventorySnapshotRow, Product, Warehouse,
)
from hello.tests.management_utils import grant_wms_access


class InventorySnapshotPagesTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="snapshot-page-user", password="password")
        self.client.force_login(self.user)
        self.warehouse = self.make_warehouse("SNAP")
        self.other_warehouse = self.make_warehouse("OTHER")
        grant_wms_access(self.user, self.warehouse, "view_inventory_wms")
        now = timezone.now()
        self.older = self.make_snapshot("20260101000000", now - timedelta(days=2), "a")
        self.newer = self.make_snapshot("20260103000000", now, "b")
        self.hidden = self.make_snapshot("20260104000000", now + timedelta(days=1), "c")
        self.customer = Customer.objects.create(name="Snapshot customer")
        self.row(self.older, "A-01", "SKU-A")
        self.row(self.newer, "B-02", "SKU-B", customer=self.customer)
        self.row(self.newer, "B-03", "SKU-B2", customer=self.customer)
        self.row(self.newer, "B-04", "UNMATCHED-SKU")
        self.row(self.newer, "B-05", "PRIVATE", warehouse=self.other_warehouse)
        self.row(self.hidden, "X-01", "SECRET", warehouse=self.other_warehouse)

    def make_warehouse(self, code):
        return Warehouse.objects.create(name=f"Warehouse {code}", code=code, warehouse_type="OWNED", country="DE", postal_code="10115", city="Berlin", street_address="Test 1")

    def make_snapshot(self, snapshot_no, snapshot_at, digest):
        source_hash = digest if len(digest) == 64 else digest * 64
        return InventorySnapshot.objects.create(source_system="TEST", snapshot_no=snapshot_no, snapshot_at=snapshot_at, source_file=f"{snapshot_no}.xlsx", source_sha256=source_hash)

    def row(self, snapshot, location, sku, warehouse=None, customer=None):
        return InventorySnapshotRow.objects.create(snapshot=snapshot, warehouse=warehouse or self.warehouse,
            customer=customer, source_fn_sku="fn-" + sku, source_sku=sku, source_product_name="Product",
            source_warehouse="Source warehouse", source_customer="External customer", source_location=location,
            source_area="Area", source_stock_property="Good", source_total_stock=3,
            source_unboxed_inventory=2, source_locked_inventory=1)

    def test_list_defaults_to_snapshot_time_desc_and_current_warehouse_scope(self):
        response = self.client.get(reverse("inventory_snapshot_list"))
        self.assertEqual(list(response.context["page_obj"].object_list), [self.newer, self.older])

    def test_list_filters_and_counts_actual_rows_without_duplicates(self):
        berlin_day = timezone.localdate(self.newer.snapshot_at, timezone=ZoneInfo("Europe/Berlin"))
        response = self.client.get(reverse("inventory_snapshot_list"), {"date_from": berlin_day, "date_to": berlin_day, "snapshot_no": "20260103", "warehouse": self.warehouse.pk})
        self.assertEqual(list(response.context["page_obj"].object_list), [self.newer])
        self.assertEqual(response.context["paginator"].count, 1)
        self.assertEqual(response.context["page_obj"].object_list[0].row_count, 3)

    def test_snapshot_link_opens_detail_and_rows_are_sorted_and_filterable(self):
        response = self.client.get(reverse("inventory_snapshot_list"))
        self.assertContains(response, reverse("inventory_snapshot_detail", args=[self.newer.pk]))
        detail = self.client.get(reverse("inventory_snapshot_detail", args=[self.newer.pk]), {"location": "B-0", "sku": "SKU-B", "customer": self.customer.pk})
        self.assertEqual(detail.status_code, 200)
        self.assertEqual([row.source_location for row in detail.context["page_obj"].object_list], ["B-02", "B-03"])

    def test_detail_uses_uppercase_sku_labels_without_rewriting_source_codes(self):
        self.row(self.newer, "B-06", "mixCase-1")
        detail = self.client.get(
            reverse("inventory_snapshot_detail", args=[self.newer.pk]),
            {"sku": "mixCase-1", "fn_sku": "fn-mixCase-1"},
        )
        self.assertContains(detail, '<label class="form-label" for="snapshot-sku">SKU</label>', html=True)
        self.assertContains(detail, '<label class="form-label" for="snapshot-fn-sku">FNSKU</label>', html=True)
        self.assertContains(detail, "<th>FNSKU</th>", html=True)
        self.assertContains(detail, "<th>SKU</th>", html=True)
        self.assertContains(detail, "<td>mixCase-1</td>", html=True)
        self.assertContains(detail, "<td>fn-mixCase-1</td>", html=True)

    def test_unmatched_customer_and_sku_rows_remain_visible_without_live_inventory_changes(self):
        live_count = Inventory.objects.count()
        detail = self.client.get(reverse("inventory_snapshot_detail", args=[self.older.pk]))
        self.assertContains(detail, "External customer")
        self.assertIsNone(detail.context["page_obj"].object_list[0].customer_product_id)
        self.assertEqual(Inventory.objects.count(), live_count)

    def test_missing_permission_and_direct_url_outside_scope_are_denied(self):
        stranger = get_user_model().objects.create_user(username="snapshot-stranger", password="password")
        grant_wms_access(stranger, self.warehouse, "view_inbound_orders")
        stranger.groups.clear()
        self.client.force_login(stranger)
        self.assertEqual(self.client.get(reverse("inventory_snapshot_list")).status_code, 403)
        self.client.force_login(self.user)
        self.assertEqual(self.client.get(reverse("inventory_snapshot_detail", args=[self.hidden.pk])).status_code, 404)

    def test_unauthorized_warehouse_filter_cannot_reveal_or_return_foreign_rows(self):
        response = self.client.get(reverse("inventory_snapshot_list"), {"warehouse": self.other_warehouse.pk})
        self.assertEqual(response.context["paginator"].count, 0)
        detail = self.client.get(reverse("inventory_snapshot_detail", args=[self.newer.pk]), {"warehouse": self.other_warehouse.pk})
        self.assertEqual([row.source_location for row in detail.context["page_obj"].object_list], ["B-02", "B-03", "B-04"])

    def test_authorized_second_warehouse_still_obeys_current_work_warehouse(self):
        self.user.wms_profile.warehouses.add(self.other_warehouse)
        response = self.client.get(reverse("inventory_snapshot_detail", args=[self.newer.pk]))
        locations = [row.source_location for row in response.context["page_obj"].object_list]
        self.assertNotIn("B-05", locations)
        self.assertEqual(self.client.get(reverse("inventory_snapshot_detail", args=[self.hidden.pk])).status_code, 404)

    def test_date_range_includes_start_and_end_of_selected_day(self):
        tz = ZoneInfo("Europe/Berlin")
        today = timezone.localdate(timezone=tz)
        start = timezone.make_aware(datetime.combine(today, time.min), tz)
        end = timezone.make_aware(datetime.combine(today, time.max), tz)
        first = self.make_snapshot("BOUNDARY-START", start, "d")
        last = self.make_snapshot("BOUNDARY-END", end, "e")
        self.row(first, "DAY-START", "START")
        self.row(last, "DAY-END", "END")
        before = self.make_snapshot("BEFORE-DAY", start - timedelta(microseconds=1), "x")
        after = self.make_snapshot("AFTER-DAY", end + timedelta(microseconds=1), "y")
        self.row(before, "BEFORE", "BEFORE")
        self.row(after, "AFTER", "AFTER")
        response = self.client.get(reverse("inventory_snapshot_list"), {"date_from": today.isoformat(), "date_to": today.isoformat()})
        snapshot_nos = {snapshot.snapshot_no for snapshot in response.context["page_obj"].object_list}
        self.assertIn(first.snapshot_no, snapshot_nos)
        self.assertIn(last.snapshot_no, snapshot_nos)
        self.assertNotIn(before.snapshot_no, snapshot_nos)
        self.assertNotIn(after.snapshot_no, snapshot_nos)

    def test_reversed_date_range_is_rejected_with_message(self):
        response = self.client.get(reverse("inventory_snapshot_list"), {"date_from": "2026-12-10", "date_to": "2026-12-09"})
        self.assertEqual(response.context["paginator"].count, 0)
        self.assertContains(response, "开始日期不能晚于结束日期")

    def test_list_pagination_keeps_filters_and_handles_reset_target(self):
        for i in range(50):
            snapshot = self.make_snapshot(f"N{i:013}", timezone.now() - timedelta(days=i+10), f"{i+10:064x}")
            self.row(snapshot, f"P-{i}", f"SKU-{i}")
        response = self.client.get(reverse("inventory_snapshot_list"), {"snapshot_no": "N", "page": "2"})
        self.assertTrue(response.context["page_obj"].has_previous())
        self.assertContains(response, "snapshot_no=N&amp;page=1")
        self.assertContains(response, reverse("inventory_snapshot_list"))

    def test_detail_pagination_keeps_filters(self):
        for i in range(51):
            self.row(self.older, f"Z-{i:02}", f"FILTER-{i}")
        response = self.client.get(reverse("inventory_snapshot_detail", args=[self.older.pk]), {"location": "Z-", "sku": "FILTER", "page": "2"})
        self.assertTrue(response.context["page_obj"].has_previous())
        self.assertContains(response, "location=Z-&amp;sku=FILTER&amp;page=1")

    def test_list_stock_and_volume_totals_use_scoped_rows_and_dimension_fallback(self):
        product = Product.objects.create(barcode="volume", name="Product", weight=10)
        dims = CustomerProduct.objects.create(
            customer=self.customer, product=product, customer_sku="SKU-B", name="Product",
            wms_length=30, oms_length=99, oms_width=20, wms_height=10,
        )
        InventorySnapshotRow.objects.filter(snapshot=self.newer, source_location="B-02").update(
            customer_product=dims, source_total_stock=15,
            source_unboxed_inventory=10, source_locked_inventory=5,
        )
        InventorySnapshotRow.objects.filter(snapshot=self.newer, source_location="B-03").update(
            customer_product=dims, warehouse=None, source_warehouse="Warehouse SNAP (SNAP)",
        )
        InventorySnapshotRow.objects.filter(snapshot=self.newer, source_location="B-05").update(
            customer_product=dims, source_warehouse="Warehouse SNAP (SNAP)",
        )
        response = self.client.get(reverse("inventory_snapshot_list"), {"snapshot_no": "20260103", "wms_tab": "1"})
        snapshot = response.context["page_obj"].object_list[0]
        self.assertEqual(snapshot.row_count, 3)
        self.assertEqual((snapshot.stock_total, snapshot.unboxed_total, snapshot.locked_total), (21, 14, 7))
        self.assertEqual(
            (snapshot.stock_volume, snapshot.unboxed_volume, snapshot.locked_volume),
            (Decimal("0.108"), Decimal("0.072"), Decimal("0.036")),
        )
        self.assertEqual((snapshot.stock_missing, snapshot.unboxed_missing, snapshot.locked_missing), (3, 2, 1))
        self.assertContains(response, "总库存体积（m³）")
        self.assertContains(response, "未装箱库存总体积（m³）")
        self.assertContains(response, "锁定库存总体积（m³）")
        self.assertContains(response, "2 件缺少有效尺寸，未计入体积")
        self.assertContains(response, "0.072")

        detail = self.client.get(
            reverse("inventory_snapshot_detail", args=[self.newer.pk]), {"unboxed_volume_lt": "0.02"}
        )
        rows = list(detail.context["page_obj"])
        self.assertEqual([row.source_location for row in rows], ["B-03"])
        self.assertAlmostEqual(rows[0].unboxed_volume, Decimal("0.012"), places=9)

    def test_list_distinguishes_zero_volume_from_all_dimensions_missing(self):
        InventorySnapshotRow.objects.filter(snapshot=self.older).update(source_locked_inventory=0)
        response = self.client.get(reverse("inventory_snapshot_list"), {"snapshot_no": "20260101"})
        snapshot = response.context["page_obj"].object_list[0]
        self.assertIsNone(snapshot.stock_volume)
        self.assertIsNone(snapshot.unboxed_volume)
        self.assertEqual(snapshot.locked_volume, Decimal(0))
        self.assertContains(response, "3 件缺少有效尺寸，未计入体积")

    def test_snapshot_times_display_in_berlin_with_daylight_saving(self):
        for month, expected in ((7, "21:58:00"), (12, "20:58:00")):
            with self.subTest(month=month):
                utc_at = datetime(2026, month, 16, 19, 58, tzinfo=datetime_timezone.utc)
                snapshot = self.make_snapshot(f"TZ-{month}", utc_at, f"{month:064x}")
                self.row(snapshot, "A-01", "TEST")
                InventorySnapshot.objects.filter(pk=snapshot.pk).update(imported_at=utc_at)
                date_text = f"2026-{month:02}-16 {expected}"
                response = self.client.get(reverse("inventory_snapshot_list"), {"snapshot_no": snapshot.snapshot_no})
                self.assertContains(response, date_text, count=2)
                self.assertContains(response, "快照生成时间（德国）")
                detail = self.client.get(reverse("inventory_snapshot_detail", args=[snapshot.pk]))
                self.assertContains(detail, date_text)
                snapshot.refresh_from_db()
                self.assertEqual(snapshot.snapshot_at, utc_at)
                self.assertEqual(snapshot.imported_at, utc_at)
