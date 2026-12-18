from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from hello.inbound_import import HEADER_KEYS, confirm_inbound_import, precheck_inbound_import
from hello.models import (
    Customer, CustomerProduct, CustomerProductFNSKU, InboundItem, InboundOrder,
    InboundStatus, Product, Warehouse,
)
from hello.tests.management_utils import grant_wms_access
from hello.tests.test_inventory_snapshot_import import make_workbook


class InboundInventoryPropertyImportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="inbound-property-user", password="password")
        self.customer = Customer.objects.create(code="C-PROPERTY", name="Property customer")
        self.product = Product.objects.create(name="Property product", barcode="PROP-1", weight=100)
        self.customer_product = CustomerProduct.objects.create(
            customer=self.customer, product=self.product, customer_sku="SKU-PROP", name="Property product",
        )
        CustomerProductFNSKU.objects.create(customer_product=self.customer_product, fnsku="FN-PROP")
        self.warehouse = Warehouse.objects.create(
            name="Property warehouse", code="W-PROPERTY", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Test 1",
        )
        grant_wms_access(
            self.user, self.warehouse, "create_inbound_orders", "view_inbound_orders", "edit_inbound_orders",
        )
        self.client.force_login(self.user)
        self.headers = list(HEADER_KEYS)
        self.base_row = {
            "Warehouse/": self.warehouse.code,
            "Client/": self.customer.code,
            "Removal inbound No./": "IN-PROPERTY-001",
            "Status/": "待入库",
            "Order ID/": "",
            "Remark/": "",
            "Tracking No/": "",
            "Shipping carrier/": "",
            "Signing time/": "",
            "Receiving time/": "",
            "Putaway time/": "",
            "FNSKU": "FN-PROP",
            "SKU": "SKU-PROP",
            "Number of returned goods/": "2",
            "Receive Qty/": "",
            "Putaway Qty/": "",
            "Inventory Properties/": "正品",
        }

    def make_row(self, inventory_property, code="IN-PROPERTY-001", status="待入库"):
        values = dict(self.base_row)
        values["Removal inbound No./"] = code
        values["Status/"] = status
        values["Inventory Properties/"] = inventory_property
        return [values.get(header, "") for header in self.headers]

    def precheck(self, rows):
        temp_dir = TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        path = Path(temp_dir.name) / "InboundProperties.xlsx"
        path.write_bytes(make_workbook(rows, headers=self.headers))
        return precheck_inbound_import(path, path.name, self.user)

    def test_successful_workbench_import_returns_to_inbound_list(self):
        url = reverse("inbound_import") + "?wms_tab=1"
        data = make_workbook([self.make_row("正品")], headers=self.headers)
        preview = self.client.post(url, {
            "action": "upload", "workbook": SimpleUploadedFile("inbound.xlsx", data),
        })
        self.assertEqual(preview.context["preview"]["error_count"], 0)
        self.assertNotContains(preview, 'data-wms-import-complete="')
        failed = self.client.post(url, {"action": "confirm", "token": "invalid"})
        self.assertNotContains(failed, 'data-wms-import-complete="', status_code=400)
        done = self.client.post(url, {"action": "confirm", "token": preview.context["token"]})
        self.assertContains(done, 'data-wms-import-complete="' + reverse("inbound_list") + '"')
        self.assertTrue(InboundOrder.objects.filter(code="IN-PROPERTY-001").exists())

    def test_imports_good_and_defective_rows_for_same_product(self):
        preview = self.precheck([self.make_row("正品"), self.make_row("次品")])
        self.assertEqual(preview["error_count"], 0)
        self.assertEqual(preview["new_items"], 2)

        confirm_inbound_import(preview, self.user)
        order = InboundOrder.objects.get(code="IN-PROPERTY-001")
        self.assertSetEqual(set(order.items.values_list("inventory_properties", flat=True)), {"正品", "次品"})
        self.assertSetEqual(set(order.items.values_list("fnsku", flat=True)), {"FN-PROP"})
        detail = self.client.get(reverse("inbound_detail", args=[order.pk]))
        self.assertContains(detail, "正品")
        self.assertContains(detail, "次品")
        listing = self.client.get(reverse("inbound_list"))
        self.assertContains(listing, "FN-PROP × 4")

    def test_blank_or_unknown_inventory_property_blocks_import(self):
        for value in ("", "良品"):
            with self.subTest(value=value):
                preview = self.precheck([self.make_row(value, code=f"IN-PROP-{len(value)}")])
                self.assertEqual(preview["error_count"], 1)
                self.assertIn("库存属性", preview["errors"][0])
                self.assertEqual(InboundOrder.objects.count(), 0)

    def test_duplicate_same_property_is_rejected_but_other_property_is_allowed(self):
        preview = self.precheck([self.make_row("正品"), self.make_row("正品")])
        self.assertEqual(preview["error_count"], 1)
        self.assertIn("重复", preview["errors"][0])
        preview = self.precheck([self.make_row("正品"), self.make_row("次品")])
        self.assertEqual(preview["error_count"], 0)

    def test_import_syncs_cancelled_status_for_an_existing_later_state_order(self):
        order = InboundOrder.objects.create(
            code="IN-PROPERTY-001", warehouse=self.warehouse, customer=self.customer,
            status=InboundStatus.PUTAWAYED,
        )
        preview = self.precheck([self.make_row("正品", status="已取消")])
        self.assertEqual(preview["error_count"], 0)

        confirm_inbound_import(preview, self.user)

        order.refresh_from_db()
        self.assertEqual(order.status, InboundStatus.CANCELLED)

    def test_database_enforces_property_choices_and_three_field_unique_key(self):
        order = InboundOrder.objects.create(code="IN-CONSTRAINT", warehouse=self.warehouse, customer=self.customer)
        InboundItem.objects.create(
            inbound_order=order, customer_product=self.customer_product, quantity=1,
            inventory_properties=InboundItem.InventoryProperty.GOOD,
        )
        InboundItem.objects.create(
            inbound_order=order, customer_product=self.customer_product, quantity=1,
            inventory_properties=InboundItem.InventoryProperty.DEFECTIVE,
        )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                InboundItem.objects.create(
                    inbound_order=order, customer_product=self.customer_product, quantity=1,
                    inventory_properties=InboundItem.InventoryProperty.GOOD,
                )
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                InboundItem.objects.create(
                    inbound_order=order, customer_product=self.customer_product, quantity=1,
                    inventory_properties="invalid",
                )
