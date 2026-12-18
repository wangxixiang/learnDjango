from datetime import date, datetime, timezone as utc
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import Customer, FBAImportBatch, FBAReturnDocument, FBAReturnItem, Warehouse
from hello.tests.management_utils import grant_wms_access


class OutboundDailyReportTests(TestCase):
    def setUp(self):
        today = patch("hello.outbound_daily_views.timezone.localdate", return_value=date(2026, 7, 4))
        today.start()
        self.addCleanup(today.stop)
        self.user = get_user_model().objects.create_user(username="daily-report")
        self.warehouse = self.make_warehouse("W1")
        self.other = self.make_warehouse("W2")
        grant_wms_access(self.user, self.warehouse, "view_outbound_orders")
        self.client.force_login(self.user)
        self.customer = Customer.objects.create(name="Report customer", code="REPORT1")
        self.alt_customer = Customer.objects.create(name="Other customer", code="REPORT2")
        self.batch = FBAImportBatch.objects.create(
            warehouse=self.warehouse, kind="OUT", filename="test.xlsx", sha256="test",
        )
        self.url = reverse("fba_outbound_daily")
        self.range = {"start": "2026-07-04", "end": "2026-07-04"}

    @staticmethod
    def make_warehouse(code):
        return Warehouse.objects.create(
            name=code, code=code, warehouse_type="OWNED", country="DE",
            postal_code="10115", city="Berlin", street_address="Example",
        )

    @staticmethod
    def stamp(day, hour=0):
        return datetime(2026, 7, day, hour, tzinfo=utc.utc)

    def order(self, code, **changes):
        return FBAReturnDocument.objects.create(**{
            "code": code, "kind": "OUT", "method": "FNSKU", "source_customer": "Example",
            "source_status": "已出库", "source_created_at": self.stamp(1), "shipped_at": self.stamp(3, 22),
            "box_count": 2, "item_count": 5, "shipping_service": "DHL-DO(DE-DHL)",
            "warehouse": self.warehouse, "customer": self.customer, "last_batch": self.batch, **changes,
        })

    @staticmethod
    def codes(response):
        return [[order.code for order in section["orders"]] for section in response.context["sections"]]

    def test_berlin_day_and_current_backlog_are_independent(self):
        first = self.order("IN-DAY")
        self.order("MISSING-BOXES", shipped_at=self.stamp(4, 21), box_count=None)
        self.order("DAY-BEFORE", shipped_at=self.stamp(3, 21))
        self.order("DAY-AFTER", shipped_at=self.stamp(4, 22))
        self.order("MISSING-TIME", shipped_at=None)
        self.order("TO-PROCESS", shipped_at=None, source_status="待处理")
        self.order("OLD-PENDING", shipped_at=None, source_status="待出库")
        self.order("NEW-PENDING", shipped_at=None, source_status="待拣货", submitted_at=self.stamp(5))
        self.order("CANCELLED-ORDER", source_status="已取消")
        self.order("FOREIGN-WAREHOUSE", warehouse=self.other)
        self.order("RELABEL-ONLY", kind="LABEL", method="RELABEL")
        res = self.client.get(self.url, {**self.range, "wms_tab": 1})
        self.assertEqual(res.context["shipped"], {"orders": 2, "pieces": 10, "boxes": 2, "missing_boxes": 1})
        sections = res.context["sections"]
        self.assertEqual([s["title"] for s in sections], ["当日开始处理", "当日贴箱标", "当日已出库", "待处理", "待拣货", "待贴箱标", "待出库"])
        self.assertEqual(self.codes(res), [[], [], ["MISSING-BOXES", "IN-DAY"], ["TO-PROCESS"], ["NEW-PENDING"], ["OLD-PENDING"], []])
        self.assertContains(res, reverse("fba_outbound_detail", args=[first.pk]) + "?wms_tab=1")
        self.assertNotContains(res, "MISSING-TIME")
        for code in ("DAY-BEFORE", "DAY-AFTER", "CANCELLED-ORDER", "FOREIGN-WAREHOUSE", "RELABEL-ONLY"):
            self.assertNotContains(res, code)
        self.assertContains(res, "最近一次出库导入")
        self.assertContains(res, "有 1 单未提供箱数")

    def test_shipped_list_follows_selected_date_range_and_filters(self):
        self.order("SELECTED")
        self.order("WRONG-CHANNEL", shipping_service="SPK")
        self.order("WRONG-METHOD", method="BOX")
        self.order("WRONG-CUSTOMER", customer=self.alt_customer)
        self.order("PENDING-SELECTED", source_status="待出库", shipped_at=None)
        self.order("PENDING-WRONG-CHANNEL", source_status="待拣货", shipped_at=None, shipping_service="SPK")
        self.order("NEXT-DAY", shipped_at=self.stamp(4, 22))
        res = self.client.get(self.url, {
            "start": "2026-07-04", "end": "2026-07-05", "day": "2026-07-04",
            "customer": self.customer.pk, "channel": "DE-DHL", "method": "FNSKU",
        })
        self.assertEqual(res.context["shipped"]["orders"], 2)
        self.assertEqual(self.codes(res), [[], [], ["NEXT-DAY", "SELECTED"], [], [], ["PENDING-SELECTED"], []])
        historical = self.client.get(self.url, {"start": "2026-07-05", "end": "2026-07-05",
                                               "customer": self.customer.pk, "channel": "DE-DHL", "method": "FNSKU"})
        self.assertEqual(historical.context["shipped"]["orders"], 1)
        self.assertEqual(self.codes(historical), [[], [], ["NEXT-DAY"], [], [], ["PENDING-SELECTED"], []])
        self.assertEqual(historical.context["sections"][2]["copy_codes"], "NEXT-DAY")

    def test_workflow_totals_use_independent_berlin_event_days(self):
        self.order("CROSSES-DAYS", submitted_at=self.stamp(3, 21), shipped_at=self.stamp(3, 22))
        self.order("STARTED-ONLY", submitted_at=self.stamp(3, 20), shipped_at=None, source_status="待出库")
        self.order("CREATED-ONLY", source_created_at=self.stamp(3, 21), shipped_at=None, source_status="待处理")
        self.order("OTHER-WAREHOUSE-STARTED", warehouse=self.other, submitted_at=self.stamp(3, 21))
        res = self.client.get(self.url, {"start": "2026-07-03", "end": "2026-07-04", "day": "2026-07-03"})
        self.assertEqual(res.context["started"], {"orders": 2, "pieces": 10})
        self.assertEqual(res.context["shipped"], {"orders": 1, "pieces": 5, "boxes": 2, "missing_boxes": 0})
        self.assertEqual(self.codes(res), [["CROSSES-DAYS", "STARTED-ONLY"], [], ["CROSSES-DAYS"], ["CREATED-ONLY"], [], ["STARTED-ONLY"], []])
        self.assertEqual(res.context["sections"][0]["copy_codes"], "CROSSES-DAYS\nSTARTED-ONLY")
        self.assertContains(res, "暂无贴箱标数据。")
        self.assertNotContains(res, "暂无待贴箱标数据。")
        self.assertNotContains(res, 'data-copy-target="waiting-labels-order-codes" disabled')
        self.assertContains(res, 'data-copy-target="carton-labels-order-codes" disabled')
        self.assertNotContains(res, '<th scope="col">状态</th>', html=True)
        self.assertContains(res, "出库日报")
        self.assertContains(res, 'id="outbound-report-snapshot"')
        self.assertContains(res, "生成快照", count=1)
        self.assertContains(res, "hello/report-snapshot.js")
        self.assertContains(res, "data-snapshot-download")
        self.assertNotContains(res, "按日汇总")
        self.assertNotContains(res, "查看所选范围全部单据")
        self.assertNotContains(res, "旧单也显示")
        self.assertNotContains(res, "按德国当地提交时间")
        self.assertNotContains(res, "按德国当地贴箱标时间")
        self.assertContains(res, "按德国当地实际出库时间", count=1)
        self.assertContains(res, 'class="row row-cols-2 row-cols-md-4 g-3 outbound-report-summary"')
        for label in ("开始处理单数", "开始处理件数", "贴箱标单数", "贴箱标件数", "贴箱标箱数",
                      "出库单数", "出库件数", "出库箱数"):
            self.assertContains(res, f'<div class="text-body-secondary">{label}</div>', html=True)
        self.assertEqual(res.context["labeled"]["orders"], 0)

    def test_carton_label_statistics_use_berlin_day_and_only_effective_stamps(self):
        self.order("LABELED-DISPATCH", source_status="待出库", shipped_at=None, carton_labeled_at=self.stamp(3, 22))
        self.order("LABELED-SHIPPED", carton_labeled_at=self.stamp(4, 21), box_count=None)
        self.order("PAST-LABEL", source_status="待出库", shipped_at=None, carton_labeled_at=self.stamp(3, 21))
        self.order("NEXT-LABEL", source_status="待出库", shipped_at=None, carton_labeled_at=self.stamp(4, 22))
        self.order("UNDONE", source_status="待出库", shipped_at=None)
        self.order("OTHER-WH-LABEL", warehouse=self.other, carton_labeled_at=self.stamp(4))
        response = self.client.get(self.url, self.range)
        self.assertEqual(response.context["labeled"], {"orders": 2, "pieces": 10, "boxes": 2, "missing_boxes": 1})
        self.assertEqual(self.codes(response)[1], ["LABELED-SHIPPED", "LABELED-DISPATCH"])
        self.assertEqual(self.codes(response)[5], ["UNDONE"])
        self.assertIn("LABELED-DISPATCH", self.codes(response)[6])
        self.assertContains(response, "2026-07-04 23:00")
        self.assertNotContains(response, "OTHER-WH-LABEL")

    def test_product_codes_match_outbound_list(self):
        normal = self.order("WITH-SKU", submitted_at=self.stamp(4),
                            shipment_id="FBA-SHIP-TEST", reference_no="REF-TEST-1")
        boxed = self.order("BOXED-SKU", method="BOX")
        FBAReturnItem.objects.create(document=normal, sku="SKU-A", fnsku="OLD-A", new_fnsku="PENDING-A", quantity=2)
        FBAReturnItem.objects.create(document=normal, sku="SKU-B", fnsku="OLD-B", quantity=3)
        FBAReturnItem.objects.create(document=boxed, sku="SKU-C", fnsku="BOX-OLD", new_fnsku="BOX-NEW", quantity=1)
        res = self.client.get(self.url, self.range)
        self.assertContains(res, '<th scope="col">SKU</th>', html=True, count=7)
        self.assertContains(res, '<th scope="col">FNSKU</th>', html=True, count=7)
        self.assertContains(res, "<summary>SKU-A")
        self.assertContains(res, "OLD-B")
        self.assertContains(res, "BOX-NEW")
        self.assertContains(res, '<th scope="col">FBA Shipment ID</th>', html=True, count=7)
        self.assertContains(res, '<th scope="col">Reference Number</th>', html=True, count=7)
        self.assertContains(res, "FBA-SHIP-TEST", count=2)
        self.assertContains(res, "REF-TEST-1", count=2)
        self.assertNotContains(res, "BOX-OLD")
        self.assertNotContains(res, "PENDING-A")

    def test_home_business_data_links_follow_permissions(self):
        def links(response):
            return response.content.decode().split('id="workbench-business-data"', 1)[1].split("</section>", 1)[0]

        allowed = links(self.client.get(reverse("home"), {"wms_tab": 1}))
        for route in ("fba_outbound_list", "fba_relabel_list"):
            self.assertIn(f'href="{reverse(route)}"', allowed)
        for route in ("inbound_list", "inventory_snapshot_list"):
            self.assertNotIn(f'href="{reverse(route)}"', allowed)

        grant_wms_access(self.user, self.warehouse, "view_inbound_orders", "view_outbound_orders", "view_inventory_wms")
        allowed = links(self.client.get(reverse("home"), {"wms_tab": 1}))
        for route in ("inbound_list", "fba_outbound_list", "fba_relabel_list", "inventory_snapshot_list"):
            self.assertIn(f'href="{reverse(route)}"', allowed)

    def test_removed_controls_and_old_links_do_not_filter_the_report(self):
        self.order("SHIPPED")
        self.order("PENDING", source_status="待处理", shipped_at=None)
        res = self.client.get(self.url, {**self.range, "status": "已出库", "page_size": 50})
        self.assertNotContains(res, 'id="report-status"')
        self.assertNotContains(res, 'id="report-page-size"')
        self.assertEqual(res.context["shipped"]["orders"], 1)
        self.assertEqual(self.codes(res), [[], [], ["SHIPPED"], ["PENDING"], [], [], []])

    def test_all_rows_ignore_old_page_parameter_and_respect_filters(self):
        for i in range(22):
            self.order(f"REPORT-{i:02}", source_status="待出库", shipped_at=None)
        self.order("QUEUE-OTHER", source_status="待处理", shipped_at=None)
        self.order("FILTERED-OUT", source_status="待出库", shipped_at=None, customer=self.alt_customer)
        res = self.client.get(self.url, {"start": "bogus", "dispatch_page": 2, "customer": self.customer.pk})
        self.assertContains(res, "复制全部单号", count=7)
        self.assertContains(res, 'data-copy-text="REPORT-20"')
        self.assertContains(res, 'data-copy-text="REPORT-00"')
        self.assertContains(res, 'data-copy-target="picking-order-codes" disabled')
        self.assertEqual(res.context["sections"][5]["copy_codes"].splitlines(),
                         [f"REPORT-{i:02}" for i in range(22)])
        self.assertEqual(res.context["sections"][3]["copy_codes"], "QUEUE-OTHER")
        self.assertNotContains(res, "FILTERED-OUT")
        self.assertEqual(len(res.context["sections"][5]["orders"]), 22)
        self.assertEqual(self.codes(res)[3], ["QUEUE-OTHER"])
        self.assertNotContains(res, "dispatch_page=")
        self.assertNotContains(res, "daily_page=")
        self.assertContains(res, "请选择有效的日期范围")
        unauthorized = get_user_model().objects.create_user(username="daily-no-permission")
        grant_wms_access(unauthorized, self.warehouse, "view_inbound_orders")
        unauthorized.groups.clear()  # The fixture helper assigns a shared permission group.
        self.client.force_login(unauthorized)
        self.assertEqual(self.client.get(self.url).status_code, 403)
