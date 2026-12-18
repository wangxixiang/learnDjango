from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import Customer, InboundOrder, InboundStatus, Warehouse
from hello.tests.management_utils import grant_wms_access


class InboundListTest(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="inbound_list_user",
            password="test-password",
        )
        user.wms_profile.user_type = "NORMAL_USER"
        user.wms_profile.save(update_fields=["user_type"])
        self.client.force_login(user)

        self.customer_a = Customer.objects.create(name="Customer A")
        self.customer_b = Customer.objects.create(name="Customer B")
        self.warehouse_a = Warehouse.objects.create(name="Warehouse A",code="WH-A",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="A 1")
        self.warehouse_b = Warehouse.objects.create(name="Warehouse B",code="WH-B",warehouse_type="OWNED",country="DE",postal_code="10115",city="Berlin",street_address="B 1")
        grant_wms_access(user, self.warehouse_a, "view_inbound_orders")

        self.orders_a = []
        for index in range(6):
            self.orders_a.append(
                InboundOrder.objects.create(
                    code=f"INB-A-{index:03}",
                    customer=self.customer_a,
                    warehouse=self.warehouse_a,
                    status=InboundStatus.DRAFT,
                )
            )
        for index in range(6):
            InboundOrder.objects.create(
                code=f"INB-B-{index:03}",
                customer=self.customer_b,
                warehouse=self.warehouse_b,
                status=InboundStatus.SIGNED,
            )

    def get_list(self, params=None):
        return self.client.get(reverse("inbound_list"), params or {})

    def test_default_page_has_up_to_fifty_records(self):
        response = self.get_list()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["inbound_orders"]), 6)
        self.assertEqual(response.context["paginator"].per_page, 50)
        self.assertEqual(response.context["paginator"].count, 6)

    def test_copy_all_codes_matches_filters_across_every_page(self):
        for index in range(25):
            InboundOrder.objects.create(
                code=f"COPY-IN-{index:02}", customer=self.customer_a,
                warehouse=self.warehouse_a, status=InboundStatus.DRAFT,
            )
        InboundOrder.objects.create(
            code="COPY-IN-OTHER-WAREHOUSE", customer=self.customer_a,
            warehouse=self.warehouse_b, status=InboundStatus.DRAFT,
        )
        InboundOrder.objects.create(
            code="COPY-IN-OTHER-STATUS", customer=self.customer_a,
            warehouse=self.warehouse_a, status=InboundStatus.SIGNED,
        )
        params = dict(inbound_number="COPY-IN", status=InboundStatus.DRAFT, page_size=20, page=2)
        response = self.get_list(params)
        self.assertEqual(len(response.context["page_obj"]), 5)
        expected = "\n".join(f"COPY-IN-{index:02}" for index in reversed(range(25)))
        self.assertEqual(response.context["filtered_order_codes"], expected)
        self.assertContains(response, f'<textarea id="filtered-order-codes" hidden readonly>{expected}</textarea>', html=True)
        self.assertContains(response, 'data-copy-target="filtered-order-codes">')
        empty = self.get_list(dict(params, inbound_number="NOT-FOUND"))
        self.assertEqual(empty.context["filtered_order_codes"], "")
        self.assertContains(empty, 'data-copy-target="filtered-order-codes" disabled>')

    def test_tab_mode_is_preserved_when_submitting_filters(self):
        response = self.get_list({"wms_tab": "1"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            '<input type="hidden" name="wms_tab" value="1">',
            html=True,
        )

    def test_list_hides_redundant_warehouse_and_add_item_controls(self):
        response = self.get_list()
        self.assertNotContains(response, '<th scope="col">仓库</th>', html=True)
        self.assertNotContains(response, "添加明细")
        self.assertNotContains(response, 'id="warehouse_id"')

    def test_second_page_shows_next_distinct_batch(self):
        for index in range(15):
            InboundOrder.objects.create(
                code=f"INB-EXTRA-{index:03}",
                customer=self.customer_a,
                warehouse=self.warehouse_a,
                status=InboundStatus.DRAFT,
            )
        first = self.get_list({"page_size": "20"})
        second = self.get_list({"page_size": "20", "page": "2"})
        first_ids = {order.id for order in first.context["inbound_orders"]}
        second_ids = {order.id for order in second.context["inbound_orders"]}

        self.assertEqual(len(second_ids), 1)
        self.assertFalse(first_ids & second_ids)

    def test_inbound_number_uses_contains_match(self):
        response = self.get_list({"inbound_number": "A-002"})
        self.assertEqual(response.context["paginator"].count, 1)
        self.assertEqual(response.context["inbound_orders"][0].code, "INB-A-002")

    def test_customer_filter(self):
        response = self.get_list({"customer_id": self.customer_a.id})
        self.assertEqual(response.context["paginator"].count, 6)
        self.assertTrue(all(o.customer_id == self.customer_a.id for o in response.context["inbound_orders"]))

    def test_status_filter(self):
        response = self.get_list({"status": InboundStatus.SIGNED})
        self.assertEqual(response.context["paginator"].count, 0)
        self.assertEqual(len(response.context["inbound_orders"]), 0)

    def test_filters_combine_with_and_logic(self):
        response = self.get_list({
            "inbound_number": "INB-A",
            "customer_id": self.customer_a.id,
            "status": InboundStatus.DRAFT,
        })
        self.assertEqual(response.context["paginator"].count, 6)
        self.assertTrue(all(o.code.startswith("INB-A") for o in response.context["inbound_orders"]))

    def test_pagination_links_preserve_all_filters(self):
        for index in range(15):
            InboundOrder.objects.create(
                code=f"INB-A-EXTRA-{index:03}", customer=self.customer_a,
                warehouse=self.warehouse_a, status=InboundStatus.DRAFT,
            )
        response = self.get_list({
            "inbound_number": "INB-A",
            "customer_id": self.customer_a.id,
            "status": InboundStatus.DRAFT,
            "page_size": "20",
        })
        expected = (
            f"?inbound_number=INB-A&amp;customer_id={self.customer_a.id}"
            f"&amp;status=1&amp;page_size=20&amp;page=2"
        )
        self.assertContains(response, expected)

    def test_invalid_and_out_of_range_pages_are_handled(self):
        invalid = self.get_list({"page": "abc"})
        out_of_range = self.get_list({"page": "9999"})
        self.assertEqual(invalid.status_code, 200)
        self.assertEqual(invalid.context["page_obj"].number, 1)
        self.assertEqual(out_of_range.status_code, 200)
        self.assertEqual(out_of_range.context["page_obj"].number, 1)

    def test_allowed_and_invalid_page_sizes(self):
        for size in (20, 50, 100, 200):
            response = self.get_list({"page_size": str(size)})
            self.assertEqual(response.context["page_size"], size)
            self.assertEqual(response.context["paginator"].per_page, size)
        for value in ("5", "abc", ""):
            response = self.get_list({"page_size": value})
            self.assertEqual(response.context["page_size"], 50)
            self.assertEqual(response.context["paginator"].per_page, 50)

    def test_page_size_change_starts_at_first_page_and_keeps_filters(self):
        for index in range(15):
            InboundOrder.objects.create(
                code=f"INB-A-CHANGE-{index:03}", customer=self.customer_a,
                warehouse=self.warehouse_a, status=InboundStatus.DRAFT,
            )
        response = self.get_list({
            "page_size": "20", "inbound_number": "INB-A",
            "customer_id": str(self.customer_a.id),
            "status": str(InboundStatus.DRAFT),
        })
        self.assertEqual(response.context["page_obj"].number, 1)
        self.assertIn("page_size=20", response.context["filter_query"])
        self.assertIn("inbound_number=INB-A", response.context["filter_query"])
        self.assertNotIn("page=", response.context["filter_query"])
        self.assertContains(response, 'value="20" selected')

    def test_compact_navigation_ranges(self):
        for index in range(400):
            InboundOrder.objects.create(
                code=f"INB-NAV-{index:03}", customer=self.customer_a,
                warehouse=self.warehouse_a, status=InboundStatus.DRAFT,
            )
        expected = {
            1: [1, 2, 3, "ellipsis", 21],
            2: [1, 2, 3, 4, "ellipsis", 21],
            5: [1, 2, 3, 4, 5, 6, 7, "ellipsis", 21],
            11: [1, "ellipsis", 9, 10, 11, 12, 13, "ellipsis", 21],
            17: [1, "ellipsis", 15, 16, 17, 18, 19, 20, 21],
            20: [1, "ellipsis", 18, 19, 20, 21],
            21: [1, "ellipsis", 19, 20, 21],
        }
        for page, numbers in expected.items():
            response = self.get_list({"page_size": "20", "page": str(page)})
            self.assertEqual(response.context["page_numbers"], numbers)

    def test_small_result_set_shows_all_pages_without_ellipsis(self):
        response = self.get_list({"page_size": "20"})
        self.assertEqual(response.context["page_numbers"], [1])
        self.assertNotContains(response, '<span class="page-link" aria-hidden="true">…</span>', html=True)

    def test_seven_pages_show_every_page_number(self):
        for index in range(115):
            InboundOrder.objects.create(
                code=f"INB-SEVEN-{index:03}", customer=self.customer_a,
                warehouse=self.warehouse_a, status=InboundStatus.DRAFT,
            )
        response = self.get_list({"page_size": "20"})
        self.assertEqual(response.context["paginator"].num_pages, 7)
        self.assertEqual(response.context["page_numbers"], list(range(1, 8)))
        self.assertNotContains(response, '<span class="page-link" aria-hidden="true">…</span>', html=True)

    def test_empty_results_show_friendly_message(self):
        response = self.get_list({"inbound_number": "DOES-NOT-EXIST"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["paginator"].count, 0)
        self.assertContains(response, "没有找到符合条件的入库单")
