from datetime import datetime, time, timedelta

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hello.models import Customer, Inventory, InventorySnapshot, InventorySnapshotRow, Warehouse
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
        response = self.client.get(reverse("inventory_snapshot_list"), {"date_from": self.newer.snapshot_at.date(), "date_to": self.newer.snapshot_at.date(), "snapshot_no": "20260103", "warehouse": self.warehouse.pk})
        self.assertEqual(list(response.context["page_obj"].object_list), [self.newer])
        self.assertEqual(response.context["paginator"].count, 1)
        self.assertEqual(response.context["page_obj"].object_list[0].row_count, 4)

    def test_snapshot_link_opens_detail_and_rows_are_sorted_and_filterable(self):
        response = self.client.get(reverse("inventory_snapshot_list"))
        self.assertContains(response, reverse("inventory_snapshot_detail", args=[self.newer.pk]))
        detail = self.client.get(reverse("inventory_snapshot_detail", args=[self.newer.pk]), {"location": "B-0", "sku": "SKU-B", "customer": self.customer.pk})
        self.assertEqual(detail.status_code, 200)
        self.assertEqual([row.source_location for row in detail.context["page_obj"].object_list], ["B-02", "B-03"])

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
        today = timezone.localdate()
        tz = timezone.get_current_timezone()
        start = timezone.make_aware(datetime.combine(today, time.min), tz)
        end = timezone.make_aware(datetime.combine(today, time.max), tz)
        first = self.make_snapshot("BOUNDARY-START", start, "d")
        last = self.make_snapshot("BOUNDARY-END", end, "e")
        self.row(first, "DAY-START", "START")
        self.row(last, "DAY-END", "END")
        response = self.client.get(reverse("inventory_snapshot_list"), {"date_from": today.isoformat(), "date_to": today.isoformat()})
        snapshot_nos = {snapshot.snapshot_no for snapshot in response.context["page_obj"].object_list}
        self.assertIn(first.snapshot_no, snapshot_nos)
        self.assertIn(last.snapshot_no, snapshot_nos)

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
