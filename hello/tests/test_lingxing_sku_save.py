from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from hello.models import Customer, CustomerProduct, CustomerProductFNSKU, Product, UserProfile, WMSInstallationState
from hello.services.lingxing_sku_save import build_plan, normalize_rows


class LingxingSaveTests(TestCase):
    def setUp(self):
        WMSInstallationState.objects.update_or_create(singleton=1, defaults={"initialized": True})
        self.user = get_user_model().objects.create_user("test-admin", is_staff=True, is_superuser=True)
        self.user.wms_profile.user_type = UserProfile.UserType.SUPER_ADMIN
        self.user.wms_profile.save(update_fields=["user_type"])
        self.client.force_login(self.user)
        self.customer = Customer.objects.create(code="A100(客户)", name="客户")
        self.base = Product.objects.create(name="Base name", barcode="base-barcode", weight=50)
        self.item = CustomerProduct.objects.create(
            product=self.base, customer=self.customer, customer_sku="A", name="Original",
            oms_weight=Decimal("3.000"), wms_length=Decimal("10.000"),
            product_barcode="previous", dangerous_goods_type="LIQUID",
        )
        CustomerProductFNSKU.objects.create(customer_product=self.item, fnsku="OLD")
        self.url = reverse("lingxing_sku_preview")
        self.rows = [
            {"customerCode": "A100", "sku": "A", "productName": "Revised",
             "fnsku": ",NEW", "wmsLength": 11.5, "wmsSizeUnit": "cm", "weight": 0,
             "weightUnit": "kg", "dangerousCargo": 1, "mainCode": "not-ean"},
            {"customerCode": "A100", "sku": "B", "productName": "Brand new"},
            {"customerCode": "UNRELATED", "sku": "C", "productName": "Skip"},
        ]

    def _preview(self):
        with patch("hello.product_views.configured_credentials", return_value=("mock-key", "mock-secret")), patch(
            "hello.product_views.fetch_catalog", return_value=(self.rows, 1)
        ):
            response = self.client.post(self.url)
        return response

    def test_preview_and_confirm_reuses_review_without_overwriting_other_fields(self):
        response = self._preview()
        self.assertContains(response, "保存 SKU")
        self.assertContains(response, "Revised")
        self.assertEqual(CustomerProduct.objects.count(), 1)
        self.item.refresh_from_db()
        self.assertEqual(self.item.name, "Original")
        nonce = response.context["nonce"]
        with patch("hello.product_views.fetch_catalog", side_effect=AssertionError("unexpected network")):
            saved = self.client.post(self.url, {"action": "save", "nonce": nonce})
        self.assertContains(saved, "新增 1 条，更新 1 条")
        self.item.refresh_from_db()
        self.base.refresh_from_db()
        self.assertEqual(self.item.name, "Revised")
        self.assertEqual(self.item.wms_length, Decimal("11.500"))
        self.assertEqual(self.item.oms_weight, Decimal("3.000"))
        self.assertEqual(self.item.product_barcode, "previous")
        self.assertEqual(self.item.dangerous_goods_type, "LIQUID")
        self.assertEqual(self.base.name, "Base name")
        self.assertEqual(set(self.item.fnskus.values_list("fnsku", flat=True)), {"OLD", "NEW"})
        self.assertEqual(CustomerProduct.objects.count(), 2)
        self.assertEqual(self.client.post(self.url, {"action": "save", "nonce": nonce}).status_code, 409)

    def test_external_change_blocks_entire_write(self):
        response = self._preview()
        self.item.name = "Changed locally"
        self.item.save()
        self.assertEqual(self.client.post(self.url, {"action": "save", "nonce": response.context["nonce"]}).status_code, 409)
        self.item.refresh_from_db()
        self.assertEqual(self.item.name, "Changed locally")
        self.assertFalse(CustomerProduct.objects.filter(customer_sku="B").exists())

    def test_skips_duplicates_and_never_uses_unknown_units(self):
        rows = [self.rows[0], self.rows[0], {"customerCode": "A100", "sku": "B", "productName": "New",
               "weight": 20, "weightUnit": "lb", "length": 30, "sizeUnit": "inch"}]
        plan, _ = build_plan(normalize_rows(rows))
        self.assertEqual(plan["skipped"]["领星商品重复"], 2)
        self.assertEqual(plan["changes"][0]["fields"], {"name": "New"})

    def test_non_ascii_or_missing_confirmation_token_is_rejected(self):
        self.assertEqual(self.client.post(self.url, {"action": "save", "nonce": "\u4e0d"}).status_code, 409)
        self.assertEqual(CustomerProduct.objects.count(), 1)
