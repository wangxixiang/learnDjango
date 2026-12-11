from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import Warehouse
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
            '<a class="btn btn-sm btn-outline-secondary" data-wms-product-list-link href="?wms_tab=1&amp;page=1" title="刷新" aria-label="刷新"><i class="bi bi-arrow-clockwise"></i></a>',
            html=True,
        )
