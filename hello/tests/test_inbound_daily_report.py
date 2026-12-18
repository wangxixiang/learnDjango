from datetime import date, datetime, timezone as datetime_timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import (
    Customer,
    CustomerProduct,
    InboundItem,
    InboundOrder,
    InboundStatus,
    Product,
    Warehouse,
)
from hello.tests.management_utils import grant_wms_access


BERLIN = ZoneInfo("Europe/Berlin")


class InboundDailyReportTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="daily_report_user", password="test-password"
        )
        self.user.wms_profile.user_type = "NORMAL_USER"
        self.user.wms_profile.save(update_fields=["user_type"])
        self.client.force_login(self.user)

        self.customer = Customer.objects.create(name="Report customer")
        self.product = Product.objects.create(name="Report product", weight=1000)
        self.warehouse = self.make_warehouse("REPORT-WH", "Report warehouse")
        grant_wms_access(self.user, self.warehouse, "view_inbound_orders")

    def test_all_exception_rows_are_rendered_even_with_old_page_parameter(self):
        day = "2026-07-04"
        timestamp = self.local_time(2026, 7, 4)
        for i in range(24):
            self.make_order(f"FULL-{i:02}", InboundStatus.SIGNED, timestamp,
                            [(5, 0, 0)])
        res = self.client.get(reverse("inbound_daily_report"), {"start_date": day, "end_date": day, "page": 2})
        self.assertEqual(res.context["missing_count"], 24)
        self.assertEqual(res.context["mismatch_count"], 24)
        self.assertContains(res, 'data-copy-text="FULL-00"', count=2)
        self.assertContains(res, 'data-copy-text="FULL-23"', count=2)

    @staticmethod
    def make_warehouse(code, name):
        return Warehouse.objects.create(
            name=name,
            code=code,
            warehouse_type="OWNED",
            country="DE",
            postal_code="10115",
            city="Berlin",
            street_address="Report street 1",
        )

    def make_product(self, sku):
        return CustomerProduct.objects.create(
            customer=self.customer,
            product=self.product,
            customer_sku=sku,
            name=f"Product {sku}",
        )

    def make_order(self, code, status, signed_at, item_rows=None, warehouse=None):
        order = InboundOrder.objects.create(
            code=code,
            customer=self.customer,
            warehouse=warehouse or self.warehouse,
            status=status,
            signed_at=signed_at,
        )
        for index, row in enumerate(item_rows or []):
            expected, received, putaway = row
            InboundItem.objects.create(
                inbound_order=order,
                customer_product=self.make_product(f"{code}-SKU-{index}"),
                quantity=1,
                expected_return_qty=expected,
                received_qty=received,
                putaway_qty=putaway,
            )
        return order

    @staticmethod
    def local_time(year, month, day, hour=12, minute=0, fold=0):
        return datetime(year, month, day, hour, minute, tzinfo=BERLIN, fold=fold)

    def report(self, params=None):
        return self.client.get(reverse("inbound_daily_report"), params or {})

    def test_forecast_uses_recent_local_creation_dates_and_only_expected_status(self):
        another = self.make_warehouse("FORECAST-OTHER", "Other warehouse")
        berlin_midnight = self.local_time(2026, 12, 10, 0)
        data = (
            ("FIRST", InboundStatus.EXPECTED, berlin_midnight, [12, 12], None, None),
            ("EXPECTED-TODAY", InboundStatus.EXPECTED, self.local_time(2026, 12, 16), [8], None, None),
            ("SIGNED", InboundStatus.SIGNED, self.local_time(2026, 12, 16), [999], self.local_time(2026, 12, 16), None),
            ("PUTAWAYED", InboundStatus.PUTAWAYED, self.local_time(2026, 12, 16), [999], self.local_time(2026, 12, 16), None),
            ("OLDER", InboundStatus.EXPECTED, self.local_time(2026, 12, 9, 23, 59), [999], None, None),
            ("FUTURE", InboundStatus.EXPECTED, self.local_time(2026, 12, 17, 0), [999], None, None),
            ("CANCELLED", InboundStatus.CANCELLED, berlin_midnight, [999], None, None),
            ("DRAFT", InboundStatus.DRAFT, berlin_midnight, [999], None, None),
            ("OTHER-WH", InboundStatus.EXPECTED, berlin_midnight, [999], None, another),
        )
        for code, status, created, quantities, signed, warehouse in data:
            order = self.make_order(code, status, signed, [(qty, 0, 0) for qty in quantities], warehouse)
            InboundOrder.objects.filter(pk=order.pk).update(created_at=created)
        old = InboundOrder.objects.get(code="OLDER")
        old.receiving_remark = "Re-imported but not newly created"
        old.save()

        with patch("hello.views.timezone.now", return_value=self.local_time(2026, 12, 16, 16)):
            response = self.report({"start_date": "2026-12-01", "end_date": "2026-12-01"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["signed_order_count"], 0)
        self.assertEqual(response.context["forecast_start"], date(2026, 12, 10))
        self.assertEqual(response.context["forecast_end"], date(2026, 12, 16))
        self.assertEqual(response.context["forecast_order_count"], 2)
        self.assertEqual(response.context["forecast_total"], 20)

    def test_defaults_to_today_in_berlin(self):
        report_day = date(2026, 9, 30)
        self.make_order(
            "TODAY-REPORT",
            InboundStatus.SIGNED,
            self.local_time(2026, 9, 30).astimezone(datetime_timezone.utc),
            [(1, 0, 0)],
        )
        with patch(
            "hello.views.timezone.now",
            return_value=datetime(2026, 9, 29, 22, 30, tzinfo=datetime_timezone.utc),
        ):
            response = self.report()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["start_date"], "2026-09-30")
        self.assertEqual(response.context["end_date"], "2026-09-30")
        self.assertEqual(response.context["signed_order_count"], 1)
        self.assertEqual(date.fromisoformat(response.context["start_date"]), report_day)

    def test_berlin_local_day_includes_previous_utc_date_and_excludes_end_boundary(self):
        self.make_order(
            "LOCAL-DAY-START",
            InboundStatus.SIGNED,
            self.local_time(2026, 9, 30, 0, 0).astimezone(datetime_timezone.utc),
            [(1, 0, 0)],
        )
        self.make_order(
            "LOCAL-DAY-END",
            InboundStatus.SIGNED,
            self.local_time(2026, 10, 1, 0, 0).astimezone(datetime_timezone.utc),
            [(1, 0, 0)],
        )

        response = self.report({"start_date": "2026-09-30", "end_date": "2026-09-30"})

        self.assertEqual(response.context["signed_order_count"], 1)
        self.assertEqual(response.context["missing_orders"][0].code, "LOCAL-DAY-START")

    def test_multi_day_range_includes_orders_from_each_selected_local_date(self):
        for code, local_dt in [
            ("RANGE-FIRST-DAY", self.local_time(2026, 9, 30, 8, 0)),
            ("RANGE-SECOND-DAY", self.local_time(2026, 10, 1, 8, 0)),
            ("RANGE-AFTER-END", self.local_time(2026, 10, 2, 0, 0)),
        ]:
            self.make_order(
                code,
                InboundStatus.SIGNED,
                local_dt.astimezone(datetime_timezone.utc),
                [(1, 0, 0)],
            )

        response = self.report({"start_date": "2026-09-30", "end_date": "2026-10-01"})

        self.assertEqual(response.context["signed_order_count"], 2)
        self.assertEqual(
            {order.code for order in response.context["missing_orders"]},
            {"RANGE-FIRST-DAY", "RANGE-SECOND-DAY"},
        )

    def test_dst_fall_back_day_uses_both_offsets_and_25_hour_range(self):
        expected = [
            ("DST-BEFORE", self.local_time(2026, 10, 25, 1, 30)),
            ("DST-FIRST-0230", self.local_time(2026, 10, 25, 2, 30, fold=0)),
            ("DST-SECOND-0230", self.local_time(2026, 10, 25, 2, 30, fold=1)),
            ("DST-LATE", self.local_time(2026, 10, 25, 23, 30)),
        ]
        for code, local_dt in expected:
            self.make_order(code, InboundStatus.SIGNED, local_dt.astimezone(datetime_timezone.utc), [(1, 0, 0)])
        self.make_order(
            "DST-NEXT-DAY",
            InboundStatus.SIGNED,
            self.local_time(2026, 10, 26, 0, 0).astimezone(datetime_timezone.utc),
            [(1, 0, 0)],
        )

        response = self.report({"start_date": "2026-10-25", "end_date": "2026-10-25"})

        self.assertEqual(response.context["signed_order_count"], 4)
        self.assertEqual(
            {order.code for order in response.context["missing_orders"]},
            {code for code, _local_dt in expected},
        )

    def test_both_exception_tables_show_berlin_operation_times_and_allow_missing_times(self):
        signed_only = self.make_order(
            "TIMES-SIGNED", InboundStatus.SIGNED,
            datetime(2026, 12, 18, 8, 15, tzinfo=datetime_timezone.utc), [(8, 0, 0)],
        )
        completed = self.make_order(
            "TIMES-COMPLETED", InboundStatus.PUTAWAYED,
            datetime(2026, 12, 18, 9, 15, tzinfo=datetime_timezone.utc), [(8, 7, 7)],
        )
        InboundOrder.objects.filter(pk=completed.pk).update(
            counting_at=datetime(2026, 12, 18, 10, 30, tzinfo=datetime_timezone.utc),
            putaway_at=datetime(2026, 12, 18, 11, 45, tzinfo=datetime_timezone.utc),
        )
        response = self.report({"start_date": "2026-12-18", "end_date": "2026-12-18"})
        self.assertContains(response, 'id="inbound-report-snapshot" data-start="2026-12-18" data-end="2026-12-18"')
        self.assertContains(response, 'data-snapshot-button')
        self.assertContains(response, "生成快照")
        self.assertContains(response, "hello/vendor/html2canvas-1.4.1.min.js")
        self.assertContains(response, "hello/report-snapshot.js")
        for heading in ("当日操作概况", "当日漏操作列表", "当日件数不一致列表"):
            self.assertContains(response, heading, count=1)
        for label in ("签收时间", "清点时间", "上架时间"):
            self.assertContains(response, f'<th class="text-nowrap">{label}</th>', count=2, html=True)
        tables = response.content.decode().split("<tbody>")
        signed_row = next(row for row in tables[1].split("</tr>") if signed_only.code in row)
        self.assertIn('>2026-12-18 09:15:00</td>', signed_row)
        self.assertEqual(signed_row.count('<td class="text-nowrap"></td>'), 2)
        completed_row = next(row for row in tables[2].split("</tr>") if completed.code in row)
        for value in ("10:15:00", "11:30:00", "12:45:00"):
            self.assertIn(f'>2026-12-18 {value}</td>', completed_row)

    def test_orders_without_signed_at_are_excluded(self):
        signed = self.local_time(2026, 12, 13).astimezone(datetime_timezone.utc)
        self.make_order("HAS-SIGNED-AT", InboundStatus.SIGNED, signed, [(1, 0, 0)])
        self.make_order("NO-SIGNED-AT", InboundStatus.SIGNED, None, [(100, 0, 0)])

        response = self.report({"start_date": "2026-12-13", "end_date": "2026-12-13"})

        self.assertEqual(response.context["signed_order_count"], 1)
        self.assertEqual(response.context["expected_total"], 1)
        self.assertNotContains(response, "NO-SIGNED-AT")

    def test_summary_status_mapping_null_quantities_and_cancelled_exclusion(self):
        signed = self.local_time(2026, 12, 13).astimezone(datetime_timezone.utc)
        rows = [
            ("REPORT-DRAFT", InboundStatus.DRAFT, [(None, None, None)]),
            ("REPORT-EXPECTED", InboundStatus.EXPECTED, [(5, 3, 2)]),
            ("REPORT-RECEIVING", InboundStatus.RECEIVING, [(7, 5, None)]),
            ("REPORT-SIGNED", InboundStatus.SIGNED, [(10, None, 0)]),
            ("REPORT-COUNTING", InboundStatus.COUNTING, [(10, 2, 1)]),
            ("REPORT-COUNTED", InboundStatus.COUNTED, [(10, 10, 3)]),
            ("REPORT-PUTAWAYING", InboundStatus.PUTAWAYING, [(10, 10, 9)]),
            ("REPORT-PUTAWAYED", InboundStatus.PUTAWAYED, [(20, 20, 20)]),
            ("REPORT-CANCELLED", InboundStatus.CANCELLED, [(100, 0, 0)]),
        ]
        for code, status, item_rows in rows:
            self.make_order(code, status, signed, item_rows)

        response = self.report({"start_date": "2026-12-13", "end_date": "2026-12-13"})

        self.assertEqual(response.context["signed_order_count"], 8)
        self.assertEqual(response.context["counted_order_count"], 3)
        self.assertEqual(response.context["putaway_order_count"], 1)
        self.assertEqual(response.context["expected_total"], 72)
        self.assertEqual(response.context["received_total"], 50)
        self.assertEqual(response.context["putaway_total"], 35)
        self.assertEqual(response.context["missing_count"], 4)
        self.assertEqual(response.context["mismatch_count"], 6)
        self.assertEqual(
            {order.code for order in response.context["missing_orders"]},
            {"REPORT-SIGNED", "REPORT-COUNTING", "REPORT-COUNTED", "REPORT-PUTAWAYING"},
        )
        self.assertNotContains(response, "REPORT-CANCELLED")

    def test_expected_quantity_uses_max_per_order_while_actuals_sum_items(self):
        signed = self.local_time(2026, 12, 13).astimezone(datetime_timezone.utc)
        self.make_order(
            "MULTI-SKU-ORDER",
            InboundStatus.PUTAWAYED,
            signed,
            [(100, 40, 45), (100, 60, 55)],
        )

        response = self.report({"start_date": "2026-12-13", "end_date": "2026-12-13"})

        self.assertEqual(response.context["signed_order_count"], 1)
        self.assertEqual(response.context["expected_total"], 100)
        self.assertEqual(response.context["received_total"], 100)
        self.assertEqual(response.context["putaway_total"], 100)
        self.assertEqual(response.context["mismatch_count"], 0)

    def test_mismatch_conditions_and_null_as_zero(self):
        signed = self.local_time(2026, 12, 13).astimezone(datetime_timezone.utc)
        values = [
            ("EQUAL", (10, 10, 10), False),
            ("FORECAST-COUNT-DIFF", (10, 8, 8), True),
            ("COUNT-OVER-FORECAST", (10, 12, 12), True),
            ("COUNT-PUTAWAY-DIFF", (10, 10, 8), True),
            ("ALL-DIFF", (10, 8, 6), True),
            ("NULL-EQUAL-ZERO", (None, None, None), False),
        ]
        for code, quantities, _expected_mismatch in values:
            self.make_order(code, InboundStatus.COUNTED, signed, [quantities])

        response = self.report({"start_date": "2026-12-13", "end_date": "2026-12-13"})

        mismatch_codes = {order.code for order in response.context["mismatch_orders"]}
        self.assertEqual(
            mismatch_codes,
            {code for code, _quantities, mismatch in values if mismatch},
        )
        self.assertEqual(response.context["mismatch_count"], 4)

    def test_other_warehouse_is_excluded_and_switching_workspace_changes_report(self):
        signed = self.local_time(2026, 12, 13).astimezone(datetime_timezone.utc)
        other_warehouse = self.make_warehouse("REPORT-WH-2", "Other report warehouse")
        self.user.wms_profile.warehouses.add(other_warehouse)
        self.make_order("WAREHOUSE-A", InboundStatus.SIGNED, signed, [(1, 0, 0)])
        self.make_order("WAREHOUSE-B", InboundStatus.SIGNED, signed, [(2, 0, 0)], warehouse=other_warehouse)

        response_a = self.report({"start_date": "2026-12-13", "end_date": "2026-12-13"})
        response_with_tampered_param = self.report({
            "start_date": "2026-12-13",
            "end_date": "2026-12-13",
            "warehouse_id": str(other_warehouse.pk),
        })
        self.user.wms_profile.last_warehouse = other_warehouse
        self.user.wms_profile.save(update_fields=["last_warehouse"])
        response_b = self.report({"start_date": "2026-12-13", "end_date": "2026-12-13"})

        self.assertEqual(response_a.context["signed_order_count"], 1)
        self.assertEqual(response_a.context["expected_total"], 1)
        self.assertEqual(response_with_tampered_param.context["signed_order_count"], 1)
        self.assertEqual(response_with_tampered_param.context["expected_total"], 1)
        self.assertEqual(response_b.context["signed_order_count"], 1)
        self.assertEqual(response_b.context["expected_total"], 2)

    def test_missing_current_warehouse_follows_existing_selection_flow(self):
        no_workspace_user = get_user_model().objects.create_user(
            username="daily_report_no_workspace", password="test-password"
        )
        no_workspace_user.wms_profile.user_type = "NORMAL_USER"
        no_workspace_user.wms_profile.save(update_fields=["user_type"])
        self.client.force_login(no_workspace_user)

        response = self.report()

        self.assertRedirects(response, reverse("warehouse_select"))

    def test_user_without_view_permission_is_denied(self):
        no_report_user = get_user_model().objects.create_user(
            username="no_daily_report_permission", password="test-password"
        )
        no_report_user.wms_profile.user_type = "NORMAL_USER"
        no_report_user.wms_profile.last_warehouse = self.warehouse
        no_report_user.wms_profile.save(update_fields=["user_type", "last_warehouse"])
        no_report_user.wms_profile.warehouses.add(self.warehouse)
        self.client.force_login(no_report_user)

        response = self.report()

        self.assertEqual(response.status_code, 403)

    def test_exception_tables_show_and_copy_all_rows_without_pagination(self):
        signed = self.local_time(2026, 12, 13).astimezone(datetime_timezone.utc)
        for index in range(21):
            self.make_order(f"ALL-ROWS-{index:02}", InboundStatus.SIGNED, signed, [(3, 0, 0)])

        response = self.report({
            "start_date": "2026-12-13",
            "end_date": "2026-12-13",
            "missing_page": "2",
            "mismatch_page": "2",
            "wms_tab": "1",
        })
        expected_codes = [f"ALL-ROWS-{index:02}" for index in range(21)]
        for kind in ("missing", "mismatch"):
            self.assertEqual([o.code for o in response.context[f"{kind}_orders"]], expected_codes)
            self.assertEqual(response.context[f"{kind}_count"], 21)
            self.assertEqual(response.context[f"{kind}_order_codes"].splitlines(), expected_codes)
            self.assertContains(response, f'data-copy-target="{kind}-order-codes"')
        self.assertNotContains(response, "missing_page=")
        self.assertNotContains(response, "mismatch_page=")
        self.assertContains(response, 'data-copy-text="ALL-ROWS-00"', count=2)
        self.assertContains(response, 'data-copy-text="ALL-ROWS-20"', count=2)
        self.assertContains(response, 'class="table-responsive inbound-report-table-scroll"', count=2)


    def test_invalid_or_reversed_dates_fall_back_to_today_with_message(self):
        with patch("hello.views.timezone.localdate", return_value=date(2026, 12, 13)):
            invalid = self.report({"start_date": "bad-date", "end_date": "2026-12-13"})
            reversed_range = self.report({"start_date": "2026-12-14", "end_date": "2026-12-13"})

        self.assertContains(invalid, "日期格式无效")
        self.assertContains(reversed_range, "开始日期不能晚于结束日期")
        self.assertEqual(invalid.context["start_date"], "2026-12-13")
        self.assertEqual(reversed_range.context["end_date"], "2026-12-13")

