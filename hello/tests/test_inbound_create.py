from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import Customer, CustomerProduct, InboundItem, InboundOrder, Product, Warehouse
from hello.tests.management_utils import grant_wms_access


class InboundCreateTest(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username="inbound_create_user", password="test-password")
        self.customer = Customer.objects.create(name="客户甲")
        self.other_customer = Customer.objects.create(name="客户乙")
        product_a = Product.objects.create(barcode="CREATE-A", name="商品甲", weight=100)
        product_b = Product.objects.create(barcode="CREATE-B", name="商品乙", weight=200)
        product_other = Product.objects.create(barcode="CREATE-C", name="其他客户商品", weight=300)
        self.customer_product_a = CustomerProduct.objects.create(customer=self.customer, product=product_a, customer_sku="SKU-A", name="商品甲")
        self.customer_product_b = CustomerProduct.objects.create(customer=self.customer, product=product_b, customer_sku="SKU-B", name="商品乙")
        self.other_customer_product = CustomerProduct.objects.create(customer=self.other_customer, product=product_other, customer_sku="SKU-C", name="其他客户商品")
        self.warehouse = Warehouse.objects.create(name="测试仓库", code="CREATE-TEST", warehouse_type="OWNED", country="DE", postal_code="10115", city="Berlin", street_address="Test 1")
        grant_wms_access(user, self.warehouse, "create_inbound_orders", "view_inbound_orders")
        self.client.force_login(user)
        self.url = reverse("inbound_create")

    def test_create_order_with_multiple_items(self):
        response = self.client.post(self.url, {
            "code": "IN-CREATE-001",
            "customer": str(self.customer.pk),
            "customer_product": [str(self.customer_product_a.pk), str(self.customer_product_b.pk)],
            "quantity": ["5", "3"],
        })

        order = InboundOrder.objects.get(code="IN-CREATE-001")
        self.assertRedirects(response, reverse("inbound_list"), fetch_redirect_response=False)
        self.assertEqual(order.items.count(), 2)
        self.assertEqual(order.items.get(customer_product=self.customer_product_a).quantity, 5)
        self.assertEqual(order.items.get(customer_product=self.customer_product_b).quantity, 3)

    def test_tab_submission_returns_to_embedded_inbound_list(self):
        response = self.client.post(self.url, {
            "code": "IN-CREATE-TAB-001",
            "customer": str(self.customer.pk),
            "customer_product": [str(self.customer_product_a.pk)],
            "quantity": ["2"],
            "wms_tab": "1",
        })

        self.assertRedirects(
            response,
            f"{reverse('inbound_list')}?wms_tab=1",
            fetch_redirect_response=False,
        )
        self.assertTrue(InboundOrder.objects.filter(code="IN-CREATE-TAB-001").exists())

    def test_rejects_product_from_another_customer_without_creating_order(self):
        response = self.client.post(self.url, {
            "code": "IN-CREATE-002",
            "customer": str(self.customer.pk),
            "customer_product": [str(self.other_customer_product.pk)],
            "quantity": ["1"],
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "商品不属于所选客户")
        self.assertFalse(InboundOrder.objects.filter(code="IN-CREATE-002").exists())

    def test_rejects_invalid_quantity_without_creating_order(self):
        response = self.client.post(self.url, {
            "code": "IN-CREATE-003",
            "customer": str(self.customer.pk),
            "customer_product": [str(self.customer_product_a.pk)],
            "quantity": ["0"],
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "数量必须大于 0")
        self.assertFalse(InboundOrder.objects.filter(code="IN-CREATE-003").exists())

    def test_rejects_duplicate_products_in_same_order(self):
        response = self.client.post(self.url, {
            "code": "IN-CREATE-004",
            "customer": str(self.customer.pk),
            "customer_product": [str(self.customer_product_a.pk), str(self.customer_product_a.pk)],
            "quantity": ["1", "2"],
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "重复")
        self.assertFalse(InboundOrder.objects.filter(code="IN-CREATE-004").exists())

    def test_same_product_can_be_added_once_per_inventory_property(self):
        response = self.client.post(self.url, {
            "code": "IN-CREATE-005",
            "customer": str(self.customer.pk),
            "customer_product": [str(self.customer_product_a.pk), str(self.customer_product_a.pk)],
            "quantity": ["1", "2"],
            "inventory_properties": ["正品", "次品"],
        })

        self.assertRedirects(response, reverse("inbound_list"), fetch_redirect_response=False)
        order = InboundOrder.objects.get(code="IN-CREATE-005")
        self.assertEqual(order.items.count(), 2)
        self.assertSetEqual(
            set(order.items.values_list("inventory_properties", flat=True)),
            {"正品", "次品"},
        )

    def test_get_displays_inline_item_row(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "商品明细")
        self.assertContains(response, 'name="customer_product"')
        self.assertContains(response, 'name="quantity"')
        tab_response = self.client.get(self.url, {"wms_tab": "1"})
        self.assertContains(tab_response, '<input type="hidden" name="wms_tab" value="1">', html=True)
