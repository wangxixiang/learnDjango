from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import Customer, Warehouse
from hello.tests.management_utils import grant_wms_access


class CustomerDirectoryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="customer-directory")
        warehouse = Warehouse.objects.create(
            name="Directory warehouse", code="DIR-TEST", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Test 1",
        )
        grant_wms_access(self.user, warehouse, "view_customer_products")
        self.client.force_login(self.user)
        Customer.objects.create(code="ABC-1", name="First Customer")
        Customer.objects.create(code="DEF-2", name="Second Customer")
        self.url = reverse("customer_directory")

    def test_sidebar_search_and_read_only(self):
        response = self.client.get(self.url, {"q": "ABC"})
        self.assertContains(response, f'href="{self.url}"')
        self.assertContains(response, "First Customer")
        self.assertNotContains(response, "Second Customer")
        self.assertEqual(self.client.post(self.url, {"name": "Bad"}).status_code, 405)
        self.assertEqual(Customer.objects.count(), 2)

    @patch("hello.product_views.has_wms_permission", return_value=False)
    def test_requires_existing_view_or_system_permission(self, _):
        self.assertEqual(self.client.get(self.url).status_code, 403)
