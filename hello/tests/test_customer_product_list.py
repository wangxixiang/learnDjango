from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import Customer, CustomerProduct, Product, Warehouse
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
