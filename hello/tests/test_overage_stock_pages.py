from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import (
    Customer, CustomerProduct, CustomerProductFNSKU, Inventory, InventorySnapshotRow,
    Location, LocationLock, OverageBalance, OverageMovement, Product, Warehouse, WarehouseZone,
)
from hello.tests.management_utils import grant_wms_access


class OverageStockPageTests(TestCase):
    def setUp(self):
        def warehouse(code):
            return Warehouse.objects.create(
                name=code, code=code, country="DE", city="Neuss",
                postal_code="41460", street_address="Test 1", warehouse_type="OWNED",
            )
        self.wh = warehouse("WARE1")
        self.foreign_wh = warehouse("WARE2")
        self.user = get_user_model().objects.create_user(username="overage-clerk")
        grant_wms_access(self.user, self.wh, "view_inventory_wms", "manage_overage_stock")
        self.client.force_login(self.user)
        self.zone = WarehouseZone.objects.create(warehouse=self.wh, code="OV", name="盘盈区", zone_type="OVERAGE")
        self.ov1 = Location.objects.create(warehouse=self.wh, warehouse_zone=self.zone, code="OV01", priority=66)
        self.ov2 = Location.objects.create(warehouse=self.wh, warehouse_zone=self.zone, code="OV02", priority=65)
        self.ov3 = Location.objects.create(warehouse=self.wh, warehouse_zone=self.zone, code="OV03", priority=64)
        self.other = Location.objects.create(warehouse=self.wh, code="G01")
        foreign_zone = WarehouseZone.objects.create(warehouse=self.foreign_wh, code="OV", name="盘盈区", zone_type="OVERAGE")
        Location.objects.create(warehouse=self.foreign_wh, warehouse_zone=foreign_zone, code="OV04", priority=66)
        self.customer = Customer.objects.create(name="Test client", code="C1")
        self.product = CustomerProduct.objects.create(
            customer=self.customer, product=Product.objects.create(name="Test item", weight=500),
            customer_sku="SKU-ABC", name="Test item",
        )
        CustomerProductFNSKU.objects.create(customer_product=self.product, fnsku="B0TEST1")
        self.page = reverse("overage_stock")
        self.lookup = reverse("overage_stock_lookup")
        self.save = reverse("overage_stock_movement")

    def move(self, action="IN", location="OV02", good=3, defective=1, **overrides):
        payload = dict(
            action=action, location=location, good_qty=good, defective_qty=defective,
            customer_product=self.product.pk, request_id=str(uuid4()),
        )
        return self.client.post(self.save, dict(payload, **overrides), content_type="application/json")

    def test_manual_scanner_checkout_and_visible_balance(self):
        original = (Inventory.objects.count(), InventorySnapshotRow.objects.count())
        page = self.client.get(self.page)
        self.assertContains(page, "盘盈库存")
        self.assertNotContains(page, 'id="ov-use-recommended"')
        first = self.client.get(self.lookup, {"sku": "sku-abc", "action": "IN"}).json()
        self.assertNotIn("recommendation", first)
        self.assertIn("OV01", [row["code"] for row in first["locations"]])
        self.assertNotIn("OV04", [row["code"] for row in first["locations"]])
        self.assertTrue(self.move().json()["ok"])
        self.assertEqual(self.move("OUT", good=2, defective=0).status_code, 200)
        for action in ("IN", "OUT"):
            lookup = self.client.get(self.lookup, {"sku": "b0test1", "action": action}).json()
            self.assertNotIn("recommendation", lookup)
            self.assertIn("OV02", [row["code"] for row in lookup["locations"]])
            if action == "OUT":
                self.assertEqual([row["code"] for row in lookup["locations"]], ["OV02"])
        for query in ("SKU-ab", "b0test"):
            result = self.client.get(self.page, {"q": query, "customer": self.customer.pk})
            self.assertContains(result, "SKU-ABC")
        response = self.client.get(self.page, {"q": "B0TEST1", "customer": self.customer.pk})
        self.assertContains(response, "SKU-ABC")
        balance = response.context["page_obj"].object_list.get()
        self.assertEqual((balance.good_qty, balance.defective_qty), (1, 1))
        recent = response.content.decode().split('id="ov-movement-heading"', 1)[1]
        heading, rows = recent.split("</thead>", 1)
        columns = ["库位", "SKU", "FNSKU", "商品名称", "客户", "操作类型", "操作时间", "正品件数", "次品件数", "操作"]
        positions = [heading.index(f">{label}</th>") for label in columns]
        self.assertEqual(positions, sorted(positions))
        self.assertIn(">B0TEST1</td>", rows)
        self.assertEqual(OverageMovement.objects.count(), 2)
        self.assertEqual((Inventory.objects.count(), InventorySnapshotRow.objects.count()), original)

    def test_duplicate_requests_reversal_and_location_guard(self):
        token = str(uuid4())
        a = self.move(request_id=token).json()
        b = self.move(request_id=token).json()
        self.assertEqual(a["movement_id"], b["movement_id"])
        self.assertEqual(self.move(request_id=token, good=99).status_code, 409)
        self.assertEqual(self.move("OUT", good=4).status_code, 409)
        self.assertEqual(self.move(location="OV04").status_code, 409)
        self.assertEqual(self.move(location="G01").status_code, 409)
        response = self.move(action="REVERSE", reverses=a["movement_id"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.move(action="REVERSE", reverses=a["movement_id"]).status_code, 409)
        balance = OverageBalance.objects.get()
        self.assertEqual((balance.good_qty, balance.defective_qty), (0, 0))

    def test_reversal_labels_identify_the_original_action(self):
        incoming = self.move().json()["movement_id"]
        outgoing = self.move("OUT", good=1, defective=0).json()["movement_id"]
        self.assertIn("撤销下架", self.move("REVERSE", reverses=outgoing).json()["message"])
        self.assertIn("撤销上架", self.move("REVERSE", reverses=incoming).json()["message"])
        page = self.client.get(self.page)
        for label in ("撤销上架", "撤销下架"):
            self.assertContains(page, f"<td>{label}</td>", html=True)

    def test_ambiguous_sku_and_locked_slots(self):
        other_customer = Customer.objects.create(name="Second client", code="C2")
        CustomerProduct.objects.create(
            customer=other_customer, product=self.product.product, customer_sku=self.product.customer_sku,
            name="Other product",
        )
        ambiguity = self.client.get(self.lookup, {"sku": self.product.customer_sku, "action": "IN"}).json()
        self.assertIsNone(ambiguity["product"])
        self.assertEqual(len(ambiguity["products"]), 2)
        LocationLock.objects.create(location=self.ov1, locked_by=self.user)
        resolved = self.client.get(self.lookup, {
            "sku": self.product.customer_sku, "action": "IN", "customer_product": self.product.pk,
        }).json()
        self.assertNotIn("OV01", [row["code"] for row in resolved["locations"]])
        self.assertIn("OV02", [row["code"] for row in resolved["locations"]])
        self.assertEqual(self.move(location="OV01").status_code, 409)

    def test_multi_fnsku_balances_are_isolated_and_legacy_is_not_allocated(self):
        CustomerProductFNSKU.objects.create(customer_product=self.product, fnsku="B0TEST2")
        legacy = OverageBalance.objects.create(
            location=self.ov2, customer_product=self.product, good_qty=60, defective_qty=10,
        )
        def lookup(code, **params):
            return self.client.get(self.lookup, {"sku": code, "action": "OUT", **params}).json()

        choices = lookup("SKU-ABC")
        self.assertIsNone(choices["product"])
        self.assertEqual([x["fnsku"] for x in choices["products"]], ["B0TEST1", "B0TEST2"])
        self.assertEqual(lookup("B0TEST1")["locations"], [])
        self.assertTrue(lookup("B0TEST1")["unassigned_balance"])
        self.assertEqual(self.move().status_code, 409)
        self.assertEqual(self.move(fnsku="B0UNREGISTERED").status_code, 409)
        request_id = str(uuid4())
        self.assertEqual(self.move(fnsku="B0TEST1", request_id=request_id, good=2, defective=0).status_code, 200)
        self.assertEqual(self.move(fnsku="B0TEST2", request_id=request_id, good=2, defective=0).status_code, 409)
        incoming = self.move(fnsku="b0test2", good=5, defective=0).json()["movement_id"]
        resolved = lookup("SKU-ABC", customer_product=self.product.pk, fnsku="B0TEST2")
        self.assertEqual(resolved["product"]["fnsku"], "B0TEST2")
        self.assertEqual(resolved["locations"][0]["good_qty"], 5)
        self.assertEqual(lookup("B0TEST1")["locations"][0]["good_qty"], 2)
        self.assertEqual(self.move("OUT", fnsku="B0TEST1", good=3, defective=0).status_code, 409)
        result = self.client.get(self.page, {"q": "B0TEST2"})
        self.assertEqual(list(result.context["rows"].values_list("fnsku", flat=True)), ["B0TEST2"])
        self.assertEqual(self.move("REVERSE", reverses=incoming).status_code, 200)
        self.assertEqual(lookup("B0TEST2")["locations"], [])
        self.assertEqual(lookup("B0TEST1")["locations"][0]["good_qty"], 2)
        legacy.refresh_from_db()
        self.assertEqual((legacy.fnsku, legacy.good_qty, legacy.defective_qty), ("", 60, 10))

    def test_home_places_overage_under_business_operations(self):
        response = self.client.get(reverse("home"))
        html = response.content.decode()
        data = html.index('id="workbench-business-data"')
        operations = html.index('id="workbench-business-operations"')
        tools = html.index('id="workbench-tools"')
        self.assertLess(data, operations)
        self.assertLess(operations, tools)
        self.assertIn(f'href="{self.page}"', html[operations:tools])
        permissions = self.user.groups.get().permissions
        from django.contrib.auth.models import Permission
        permissions.remove(*Permission.objects.filter(codename__in=("view_inventory_wms", "manage_overage_stock")))
        self.assertNotContains(self.client.get(reverse("home")), 'id="workbench-business-operations"')

    def test_no_write_role_cannot_mutate(self):
        permissions = self.user.groups.get().permissions
        permissions.remove(permissions.get(codename="manage_overage_stock"))
        self.assertEqual(self.client.get(self.page).status_code, 200)
        self.assertEqual(self.move().status_code, 403)
        self.assertFalse(OverageMovement.objects.exists())
