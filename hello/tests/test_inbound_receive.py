from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import (
    Customer, CustomerProduct, InboundItem, InboundOrder, InboundStatus,
    Inventory, InventoryTransaction, Product, Warehouse,
)
from hello.tests.management_utils import grant_wms_access


class InboundReceiveTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="inbound_sync_user", password="test-password")
        self.user.wms_profile.user_type = "NORMAL_USER"
        self.user.wms_profile.save(update_fields=["user_type"])
        self.client.force_login(self.user)
        self.customer = Customer.objects.create(name="Test customer")
        self.product = Product.objects.create(name="Test product", weight=1000)
        self.customer_product = CustomerProduct.objects.create(
            customer=self.customer, product=self.product, customer_sku="TEST-SKU", name="Test product",
        )
        self.warehouse = Warehouse.objects.create(
            name="Test warehouse", code="TEST-INBOUND", warehouse_type="OWNED",
            country="DE", postal_code="00000", city="Test", street_address="Test 1",
        )
        grant_wms_access(self.user, self.warehouse, "view_inbound_orders", "edit_inbound_orders", "receive_inbound_orders")
        self.order = InboundOrder.objects.create(code="TEST-IN-001", customer=self.customer, warehouse=self.warehouse)
        InboundItem.objects.create(inbound_order=self.order, customer_product=self.customer_product, quantity=1)

    def test_legacy_receive_route_does_not_change_inventory_or_order_state(self):
        response = self.client.post(reverse("inbound_receive", args=[self.order.pk]))
        self.assertRedirects(response, reverse("inbound_detail", args=[self.order.pk]))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, InboundStatus.DRAFT)
        self.assertEqual(Inventory.objects.count(), 0)
        self.assertEqual(InventoryTransaction.objects.count(), 0)
