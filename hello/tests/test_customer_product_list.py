from datetime import datetime, timedelta
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hello.models import (
    Customer, CustomerProduct, CustomerProductFNSKU, InboundItem, InboundOrder,
    InboundStatus, InventorySnapshot, InventorySnapshotRow, Product, Warehouse,
)
from hello.tests.management_utils import grant_wms_access


class CustomerProductListTest(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="customer_product_list_user",
            password="test-password",
        )
        warehouse = Warehouse.objects.create(
            name="测试仓库",
            code="PRODUCT-LIST-TEST",
            warehouse_type="OWNED",
            country="DE",
            postal_code="10115",
            city="Berlin",
            street_address="Test 1",
        )
        self.warehouse = warehouse
        self.customer = Customer.objects.create(name="测试客户")
        self.product = Product.objects.create(barcode="PRODUCT-LIST-TEST", name="测试商品", weight=100)
        grant_wms_access(user, warehouse, "view_customer_products")
        self.client.force_login(user)

    def test_reset_and_refresh_reuse_product_list_tab(self):
        response = self.client.get(reverse("customer_product_list"), {"wms_tab": "1"})

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, '<div class="app-content-header">', html=True)
        self.assertContains(response, "customer-product-table-scroll")
        self.assertContains(response, 'class="col-12 col-md-2"', count=2)
        self.assertContains(
            response,
            '<a class="btn btn-outline-secondary" data-wms-product-list-link href="/products/">重置</a>',
            html=True,
        )
        self.assertContains(
            response,
            '<a class="btn btn-sm btn-outline-secondary" data-wms-product-list-link href="?wms_tab=1&amp;page_size=20&amp;page=1" title="刷新" aria-label="刷新"><i class="bi bi-arrow-clockwise"></i></a>',
            html=True,
        )

    def test_pagination_keeps_filters_and_selected_page_size(self):
        for index in range(21):
            CustomerProduct.objects.create(
                customer=self.customer,
                product=self.product,
                customer_sku=f"SKU-{index:03}",
                name=f"商品 {index}",
            )

        response = self.client.get(
            reverse("customer_product_list"),
            {
                "sku": "SKU-",
                "customer": str(self.customer.pk),
                "page_size": "20",
                "page": "2",
                "wms_tab": "1",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["paginator"].count, 21)
        self.assertEqual(response.context["paginator"].per_page, 20)
        self.assertEqual(response.context["page_obj"].number, 2)
        self.assertEqual(response.context["page_numbers"], [1, 2])
        self.assertContains(response, 'value="20" selected')
        self.assertContains(
            response,
            f'?sku=SKU-&amp;customer={self.customer.pk}&amp;page_size=20&amp;wms_tab=1&amp;page=1',
        )

    def test_default_and_invalid_page_size_use_20(self):
        default_response = self.client.get(reverse("customer_product_list"))
        invalid_response = self.client.get(
            reverse("customer_product_list"), {"page_size": "5"}
        )

        self.assertEqual(default_response.context["page_size"], 20)
        self.assertEqual(invalid_response.context["page_size"], 20)

    def test_table_scroll_is_enabled_only_when_page_has_more_than_ten_rows(self):
        empty_response = self.client.get(reverse("customer_product_list"))
        self.assertNotContains(
            empty_response, "customer-product-table-scroll has-more-than-ten"
        )

        for index in range(12):
            CustomerProduct.objects.create(
                customer=self.customer,
                product=self.product,
                customer_sku=f"SCROLL-{index:03}",
                name=f"滚动测试商品 {index}",
            )

        response = self.client.get(
            reverse("customer_product_list"), {"page_size": "20", "wms_tab": "1"}
        )

        self.assertContains(response, "wms-tab-page")
        self.assertContains(
            response, 'class="table-responsive customer-product-table-scroll has-more-than-ten"'
        )
        self.assertContains(
            response,
            ".customer-product-table-scroll.has-more-than-ten { max-height: 440px; overflow-y: scroll; }",
        )
        self.assertContains(
            response,
            "body.wms-tab-page .customer-product-table-scroll.has-more-than-ten { flex: 0 0 auto; max-height: 440px; overflow-y: scroll; }",
        )

    def test_available_stock_uses_latest_warehouse_snapshot_and_deduplicates_aliases(self):
        item = self.make_item("SAME-SKU")
        other_customer = Customer.objects.create(name="另一个客户")
        same_sku = self.make_item("SAME-SKU", customer=other_customer)
        other_warehouse = Warehouse.objects.create(
            name="Other warehouse", code="OTHER", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Other 2",
        )
        now = timezone.now()

        def snapshot(number, at):
            return InventorySnapshot.objects.create(
                snapshot_no=str(number), snapshot_at=at,
                source_file="stock.xlsx", source_sha256=str(number),
            )

        def row(stock, quantity, *, product=item, warehouse=None, location="A-01",
                fnsku="X001", stock_property="正品", linked=True):
            InventorySnapshotRow.objects.create(
                snapshot=stock, warehouse=self.warehouse if warehouse is None else warehouse,
                customer=product.customer, customer_product=product if linked else None,
                source_sku=product.customer_sku, source_fn_sku=fnsku,
                source_location=location, source_stock_property=stock_property,
                source_total_stock=quantity + 100, source_unboxed_inventory=quantity,
                source_locked_inventory=100,
            )

        row(snapshot(1, now - timedelta(days=1)), 900)
        latest = snapshot(2, now)
        row(latest, 7)
        row(latest, 7, fnsku="X002")
        row(latest, 7, location="B-01", linked=False)
        row(latest, 7, stock_property="次品")
        row(latest, 19, product=same_sku)
        row(latest, 800, warehouse=other_warehouse)
        row(snapshot(3, now + timedelta(days=1)), 700, warehouse=other_warehouse)

        response = self.client.get(reverse("customer_product_list"))
        by_id = {product.pk: product for product in response.context["page_obj"]}
        self.assertEqual(by_id[item.pk].available_stock, 21)
        self.assertEqual(by_id[same_sku.pk].available_stock, 19)
        self.assertContains(response, '<td class="text-end text-nowrap" data-stock="available">21</td>', html=True)

    def test_in_transit_scope_and_unallocated_multi_sku_orders(self):
        item, another, missing = [self.make_item(sku) for sku in ("A-SKU", "Z-SKU", "UNKNOWN-SKU")]
        other_warehouse = Warehouse.objects.create(
            name="Other warehouse", code="OTHER", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Other 2",
        )
        now = datetime(2026, 12, 16, 20, tzinfo=ZoneInfo("Europe/Berlin"))
        start = datetime(2026, 12, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))

        def order(code, lines, *, created_at=now, status=InboundStatus.EXPECTED,
                  signed_at=None, warehouse=self.warehouse):
            entry = InboundOrder.objects.create(
                code=code, warehouse=warehouse, customer=self.customer,
                status=status, signed_at=signed_at,
            )
            InboundOrder.objects.filter(pk=entry.pk).update(created_at=created_at)
            for product, expected, manual, stock_property in lines:
                InboundItem.objects.create(
                    inbound_order=entry, customer_product=product, expected_return_qty=expected,
                    quantity=manual, inventory_properties=stock_property,
                )

        order("start", [(item, 7, 0, "正品"), (item, 7, 0, "次品")], created_at=start)
        order("today", [(item, 3, 0, "正品")])
        order("manual", [(item, None, 2, "正品"), (another, None, 4, "正品")])
        order("ambiguous", [(item, 88, 0, "正品"), (missing, 88, 0, "正品")])
        order("earlier", [(item, 100, 0, "正品")], created_at=start - timedelta(seconds=1))
        order("future", [(item, 100, 0, "正品")], created_at=now + timedelta(days=1))
        order("signed", [(item, 100, 0, "正品")], status=InboundStatus.SIGNED)
        order("cancelled", [(item, 100, 0, "正品")], status=InboundStatus.CANCELLED)
        order("draft", [(item, 100, 0, "正品")], status=InboundStatus.DRAFT)
        order("has-signature", [(item, 100, 0, "正品")], signed_at=now)
        order("other-warehouse", [(item, 100, 0, "正品")], warehouse=other_warehouse)

        with patch("hello.services.product_stock.timezone.now", return_value=now):
            response = self.client.get(reverse("customer_product_list"), {"sku": "A-SKU"})
        result = response.context["page_obj"][0]
        self.assertEqual(result.in_transit_stock, 12)
        self.assertEqual(result.in_transit_incomplete_orders, 1)
        self.assertContains(response, "有未分配件数")

    def test_units_in_header_and_extra_fnskus_remain_searchable(self):
        item = self.make_item(
            "SKU-LAYOUT", oms_length=30, oms_width=20, oms_height=5, wms_weight=0.83,
            dangerous_goods_type=CustomerProduct.DangerousGoodsType.BUILT_IN_BATTERY,
        )
        for code in ("FIRST-001", "OTHER-002", "OTHER-003"):
            CustomerProductFNSKU.objects.create(customer_product=item, fnsku=code)
        response = self.client.get(reverse("customer_product_list"), {"fnsku": "OTHER-003"})
        self.assertEqual(response.context["paginator"].count, 1)
        self.assertContains(response, "OMS 尺寸（cm）")
        self.assertContains(response, "WMS 尺寸（cm）")
        self.assertContains(response, "OMS 重量（kg）")
        self.assertContains(response, "WMS 重量（kg）")
        self.assertContains(response, "<td>30 × 20 × 5</td>", html=True)
        self.assertContains(response, "<td>0.83</td>", html=True)
        self.assertNotContains(response, "<th>危险品类型</th>", html=True)
        self.assertContains(response, "危险品类型：内置电池(电池不可拆)")
        self.assertContains(response, 'class="product-fnskus"')
        self.assertContains(response, "FIRST-001")
        self.assertContains(response, "+2")
        self.assertContains(response, "OTHER-002")

    def make_item(self, sku, customer=None, **fields):
        return CustomerProduct.objects.create(
            customer=customer or self.customer, product=self.product,
            customer_sku=sku, name=sku, **fields,
        )
