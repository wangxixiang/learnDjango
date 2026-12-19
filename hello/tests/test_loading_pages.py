from datetime import date
import json
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from hello.models import Customer, CustomerProduct, FBAImportBatch, FBAReturnDocument, FBAReturnItem, FBABoxContent, FBABoxGroup, OutboundLoading, OutboundLoadingLine, Product, Warehouse
from hello.services.loading_photo_storage import LoadingPhotoStorageError
from hello.tests.management_utils import grant_wms_access


class LoadingPagesTests(TestCase):
    def setUp(self):
        def warehouse(code):
            return Warehouse.objects.create(
                code=code, name=code, country="DE", city="Neuss", postal_code="41460",
                street_address="Test 1", warehouse_type="OWNED",
            )
        self.wh = warehouse("WH1")
        self.foreign = warehouse("WH2")
        self.manager = get_user_model().objects.create_user(username="loading-manager")
        grant_wms_access(self.manager, self.wh, "view_outbound_orders", "manage_outbound_loading")
        self.client.force_login(self.manager)
        customer = Customer.objects.create(name="Test client", code="LOAD1")
        batch = FBAImportBatch.objects.create(warehouse=self.wh, kind="OUT", filename="test.xlsx", sha256="a"*64)
        self.order = FBAReturnDocument.objects.create(
            warehouse=self.wh, last_batch=batch, customer=customer, kind="OUT", method="BOX",
            code="DOC-1", source_status="待出库", source_created_at=timezone.now(), item_count=9,
            box_count=3, payload_sha256="b"*64,
        )
        self.box = FBABoxGroup.objects.create(document=self.order, code="BOX-A", count=3, size="30.00×20×10.0 cm")
        FBABoxContent.objects.create(box=self.box, sku="SKU-1", per_box=3)

    def json_post(self, name, args=(), **data):
        return self.client.post(reverse(name, args=args), data=json.dumps(data), content_type="application/json")

    def create(self, groups=None, remark="", ship_date="2026-12-18"):
        response = self.json_post("loading_match", order_numbers=[self.order.code, self.order.code, "MISSING"])
        self.assertEqual(response.status_code, 200)
        results = response.json()
        self.assertEqual(len(results["orders"]), 1)
        self.assertEqual(len(results["issues"]), 1)
        order = results["orders"][0]
        self.assertEqual(order["number"], self.order.code)
        self.assertEqual(order["cartons"][0]["pieces"], 3)
        self.assertEqual(order["cartons"][0]["dimensions_display"], "30×20×10")
        props = {"order_id": order["id"], "version": order["version"], "groups": groups}
        return self.client.post(reverse("loading_create"), data={
            "ship_date": ship_date, "plate": "NE-A 123", "carrier": "Test carrier", "driver": "Test Driver",
            "remark": remark, "selection": json.dumps([props]), "request_id": str(uuid4()),
        })

    def test_home_loading_tile_uses_outbound_permission(self):
        page = self.client.get(reverse("home"))
        body = page.content.decode()
        operations = body.split('aria-labelledby="workbench-business-operations">', 1)[1].split("</section>", 1)[0]
        self.assertIn(f'href="{reverse("loading_list")}"', operations)
        self.assertIn("出库装车", operations)
        self.assertNotIn("盘盈库存", operations)
        permissions = self.manager.groups.get().permissions
        permissions.remove(permissions.get(codename="view_outbound_orders"))
        self.assertNotContains(self.client.get(reverse("home")), 'id="workbench-business-operations"')

    def test_outbound_names_fall_back_to_same_customer_sku_only(self):
        target = self.order.customer
        other = Customer.objects.create(name="Other client", code="LOAD2")
        product = Product.objects.create(name="Base product", weight=500)
        match = CustomerProduct.objects.create(customer=target, product=product, customer_sku="sku-1", name="本客户品名")
        CustomerProduct.objects.create(customer=other, product=product, customer_sku="SKU-1", name="别的客户品名")
        CustomerProduct.objects.create(customer=other, product=product, customer_sku="UNMATCHED", name="不得串客户")
        item = FBAReturnItem.objects.create(document=self.order, sku="SKU-1", quantity=9, product=match)
        self.order.parcels = [{"size": "30.000×20×10 cm", "weight": "2.50 KG"}]
        self.order.save(update_fields=["parcels"])
        FBABoxContent.objects.create(box=self.box, sku="UNMATCHED", per_box=1)
        url = reverse("fba_outbound_detail", args=[self.order.pk])
        response = self.client.get(url)
        self.assertContains(response, "<td>本客户品名</td>", count=2)
        self.assertNotContains(response, "别的客户品名")
        self.assertContains(response, "<th>包裹尺寸（cm）</th><th>包裹重量（kg）</th>")
        self.assertContains(response, "<td>30×20×10</td><td>2.5</td>")
        self.assertNotContains(response, ">2.5 KG<")
        self.assertNotContains(response, "不得串客户")
        item.name = "领星原品名"
        item.save(update_fields=["name"])
        response = self.client.get(url)
        self.assertContains(response, "<td>领星原品名</td>", count=1)
        self.assertContains(response, "<td>本客户品名</td>", count=1)
        self.assertEqual(self.box.items.get(sku="SKU-1").name, "")

    def test_list_collapses_extra_partial_orders_and_excludes_full_orders(self):
        self.assertEqual(self.create([{"id": self.box.code, "count": 1}]).status_code, 302)
        loading = OutboundLoading.objects.get()
        for code, full in (("DOC-2", False), ("DOC-3", False), ("FULL-DOC", True)):
            order = FBAReturnDocument.objects.get(pk=self.order.pk)
            order.pk = None
            order.code = code
            order.save(force_insert=True)
            OutboundLoadingLine.objects.create(
                loading=loading, order=order, order_number=code, box_count=1, pieces=3, is_full_load=full,
            )
        page = self.client.get(reverse("loading_list"))
        self.assertContains(page, ">部分装车出库单</th>")
        self.assertContains(page, ">+2</summary>")
        html = page.content.decode()
        first, rest = html.split("data-loading-partial-more", 1)
        self.assertIn(">DOC-1</a>", first)
        self.assertNotIn(">DOC-2</a>", first)
        self.assertIn(">DOC-2</a>", rest)
        self.assertIn(">DOC-3</a>", rest)
        self.assertNotContains(page, ">FULL-DOC</a>")
        self.order.shipment_id = "FBA-FIRST"
        self.order.reference_no = "REF-FIRST"
        self.order.save(update_fields=["shipment_id", "reference_no"])
        FBAReturnDocument.objects.filter(code="DOC-3", warehouse=self.wh).update(shipment_id="FBA-FIRST")
        FBAReturnDocument.objects.filter(code="FULL-DOC", warehouse=self.wh).update(reference_no="REF-LAST")
        detail = self.client.get(reverse("loading_detail", args=[loading.pk]))
        self.assertEqual([col["text"] for col in detail.context["copy_columns"]], [
            "DOC-1\nDOC-2\nDOC-3\nFULL-DOC", "FBA-FIRST\nFBA-FIRST", "REF-FIRST\nREF-LAST",
        ])
        self.assertContains(detail, 'data-copy-target="loading-copy-orders"')
        self.assertContains(detail, 'data-copy-target="loading-copy-shipments"')
        self.assertContains(detail, 'data-copy-target="loading-copy-references"')

    def test_loading_list_shows_newly_created_backdated_orders_first(self):
        older = self.create([{"id": self.box.code, "count": 1}], ship_date="2026-12-18")
        newest = self.create(ship_date="2026-12-17")
        self.assertEqual((older.status_code, newest.status_code), (302, 302))
        response = self.client.get(reverse("loading_list"), {"q": "NE-A", "page": 1})
        self.assertEqual([row.number for row in response.context["rows"]], [
            "SINO-OUT-20261217-001", "SINO-OUT-20261218-001",
        ])
        self.assertEqual(response.context["q"], "NE-A")

    def test_loading_list_long_remarks_have_expandable_previews(self):
        note = "一二三四五六七八九十一二三四五六后续备注"
        self.assertEqual(self.create([{"id": self.box.code, "count": 1}], remark=note).status_code, 302)
        short_note = "1234567890123456"
        self.assertEqual(self.create(remark=short_note).status_code, 302)
        response = self.client.get(reverse("loading_list"))
        self.assertContains(response, '>备注</th>')
        self.assertContains(response, f'>{note[:16]}...</span>')
        before, after = response.content.decode().split("</table>", 1)
        self.assertIn('data-loading-remark-toggle', before)
        self.assertIn('data-loading-remark-anchor', before)
        self.assertIn('bi-chevron-down', before)
        self.assertNotIn('btn-link', before.split('data-loading-remark', 1)[1])
        self.assertNotIn(note, before)
        self.assertIn(note, after)
        self.assertIn('loading-remark-popover', after)
        self.assertIn('hidden>'+note+'</div>', after)
        self.assertNotContains(response, ">装车备注</h2>")
        self.assertContains(response, short_note)
        self.assertNotContains(response, f"{short_note}...")

    def test_sidebar_create_and_detail(self):
        response = self.client.get(reverse("loading_list"))
        self.assertContains(response, reverse("loading_create"))
        self.assertContains(response, "新建装车单")
        self.assertContains(self.client.get(reverse("loading_create")), "request_id")
        first = self.create([{"id": self.box.code, "count": 1}], remark="走 2 号门\n装完拍铅封")
        self.assertEqual(first.status_code, 302)
        matched = self.json_post("loading_match", order_numbers=[self.order.code]).json()["orders"][0]["cartons"][0]
        self.assertEqual((matched["total_count"], matched["count"]), (3, 2))
        second = self.create()
        self.assertEqual(second.status_code, 302)
        a, b = list(OutboundLoading.objects.order_by("pk"))
        self.assertEqual(a.number, "SINO-OUT-20261218-001")
        self.assertEqual(b.number, "SINO-OUT-20261218-002")
        self.assertEqual(a.ship_date, date(2026, 12, 18))
        self.assertEqual(a.remark, "走 2 号门\n装完拍铅封")
        self.assertEqual(b.remark, "")
        self.assertEqual((a.lines.get().pieces, b.lines.get().pieces), (3, 6))
        self.order.shipment_id = "FBA-TEST-CARGO"
        self.order.reference_no = "REF-TEST-CARGO"
        self.order.save(update_fields=["shipment_id", "reference_no"])
        detail = self.client.get(first.url)
        self.assertContains(detail, "<th scope=\"col\">FBA 货件号</th><th scope=\"col\">Reference ID</th>")
        self.assertContains(detail, "<td class=\"text-nowrap\">FBA-TEST-CARGO</td><td class=\"text-nowrap\">REF-TEST-CARGO</td>")
        self.assertContains(detail, self.order.code)
        order_url = reverse("fba_outbound_detail", args=[self.order.pk])
        self.assertContains(detail, f'data-wms-tab-link href="{order_url}">{self.order.code}</a>')
        self.assertEqual(self.client.get(order_url).status_code, 200)
        self.assertContains(detail, 'data-loading-scope="partial">部分')
        self.assertContains(self.client.get(second.url), 'data-loading-scope="partial">部分')
        self.assertContains(detail, "走 2 号门<br>装完拍铅封")
        self.assertContains(detail, f'data-bs-target="#loading-cartons-{a.lines.get().pk}"')
        self.assertContains(detail, f"装箱明细 · {self.order.code}")
        self.assertContains(detail, ">箱子尺寸（cm）</th>")
        self.assertContains(detail, ">箱子内装数</th>")
        self.assertContains(self.client.get(second.url), "data-pieces-per-carton>3</td>")
        self.assertContains(detail, ">总箱数</th>")
        self.assertContains(detail, "data-source-box-count>3</td>")
        self.assertContains(self.client.get(second.url), "data-source-box-count>3</td>")
        self.box.count = 4
        self.box.save(update_fields=["count"])
        self.assertContains(self.client.get(first.url), "data-source-box-count>4</td>")
        self.assertContains(self.client.get(second.url), "data-source-box-count>4</td>")
        self.assertEqual((a.lines.get().box_count, b.lines.get().box_count), (1, 2))
        self.box.delete()
        self.assertContains(self.client.get(first.url), "data-source-box-count>—</td>")
        self.assertContains(self.client.get(second.url), "data-source-box-count>—</td>")
        self.assertNotContains(detail, "<summary>查看箱组</summary>")
        html = detail.content.decode()
        self.assertLess(html.index('id="loading-photos-heading"'), html.index('id="loading-line-heading"'))
        self.assertContains(detail, f'data-wms-loading-number="{a.number}"')
        self.assertContains(detail, f'data-wms-return-to-list href="{reverse("loading_list")}"')
        self.assertContains(self.client.get(reverse("loading_list")), f'href="{first.url}">{a.number}</a>')
        self.assertContains(self.client.get(reverse("loading_list")), a.number)

    @patch("hello.outbound_loading_views.LoadingPhotoStorage.from_settings")
    def test_photo_requires_verification_and_warehouse_access(self, storage):
        client = storage.return_value
        client.upload_url.return_value = "https://example.test/put"
        client.download_url.return_value = "https://example.test/get"
        response = self.create()
        self.assertEqual(response.status_code, 302)
        loading = OutboundLoading.objects.get()
        self.assertContains(self.client.get(response.url), ">全部</td>")
        loading.lines.update(is_full_load=None)
        self.assertContains(self.client.get(response.url), ">全部</td>")
        begin = self.json_post("loading_photo_begin", [loading.pk], content_type="image/jpeg", size_bytes=20)
        self.assertEqual(begin.status_code, 201)
        pk = begin.json()["id"]
        self.assertEqual(loading.photos.get(pk=pk).category, "")
        self.assertEqual(begin.json()["headers"]["If-None-Match"], "*")
        view = reverse("loading_photo_view", args=[loading.pk, pk])
        self.assertEqual(self.client.get(view).status_code, 404)
        client.verify_upload.side_effect = LoadingPhotoStorageError
        self.assertEqual(self.json_post("loading_photo_complete", [loading.pk, pk]).status_code, 409)
        self.assertEqual(self.client.get(view).status_code, 404)
        client.verify_upload.side_effect = None
        self.assertEqual(self.json_post("loading_photo_complete", [loading.pk, pk]).status_code, 200)
        self.assertEqual(self.client.get(view).url, "https://example.test/get")
        other = get_user_model().objects.create_user(username="loading-other")
        grant_wms_access(other, self.foreign, "view_outbound_orders", "manage_outbound_loading")
        self.client.force_login(other)
        self.assertEqual(self.client.get(view).status_code, 404)
        self.assertEqual(self.client.get(response.url).status_code, 404)

    @patch("hello.outbound_loading_views.PHOTO_WARN_BYTES", 50)
    @patch("hello.outbound_loading_views.PHOTO_LIMIT_BYTES", 90)
    @patch("hello.outbound_loading_views.LoadingPhotoStorage.from_settings")
    def test_photo_quota_includes_pending_and_other_warehouses_without_blocking_reads(self, storage):
        client = storage.return_value
        client.upload_url.return_value = "https://example.test/put"
        client.download_url.return_value = "https://example.test/get"
        self.assertEqual(self.create().status_code, 302)
        loading = OutboundLoading.objects.get()
        existing = loading.photos.create(
            category="", content_type="image/jpeg", size_bytes=40,
            object_key="outbound-loading/existing.jpg", confirmed_at=timezone.now(),
        )
        other = OutboundLoading.objects.create(
            warehouse=self.foreign, ship_date=loading.ship_date, number="QUOTA-OTHER",
            carrier="Test", plate="Test", driver="Test", order_count=0, box_count=0, pieces=0,
        )
        other.photos.create(
            category="", content_type="image/jpeg", size_bytes=9,
            object_key="outbound-loading/other-pending.jpg",
        )
        detail = reverse("loading_detail", args=[loading.pk])
        self.assertNotContains(self.client.get(detail), "容量已达 5 GB")
        def begin(size):
            return self.json_post("loading_photo_begin", [loading.pk], content_type="image/jpeg", size_bytes=size)
        warning = begin(1)
        self.assertEqual(warning.status_code, 201)
        self.assertIn("5 GB", warning.json()["quota_notice"])
        self.assertContains(self.client.get(detail), "容量已达 5 GB")
        blocked = begin(41)
        self.assertEqual(blocked.status_code, 409)
        self.assertIn("9 GB", blocked.json()["error"])
        self.assertEqual(client.upload_url.call_count, 1)
        self.assertEqual(loading.photos.count(), 2)
        exact = begin(40)
        self.assertEqual(exact.status_code, 201)
        self.assertIn("已暂停上传", exact.json()["quota_notice"])
        self.assertEqual(begin(1).status_code, 409)
        self.assertContains(self.client.get(detail), "容量已达 9 GB")
        self.assertEqual(
            self.client.get(reverse("loading_photo_view", args=[loading.pk, existing.pk])).status_code, 302,
        )

    def test_photo_gallery_shows_four_before_expand_and_keeps_old_photos(self):
        self.assertEqual(self.create().status_code, 302)
        loading = OutboundLoading.objects.get()
        for i in range(6):
            loading.photos.create(
                category="seal" if i == 0 else "", object_key=f"outbound-loading/{i}.jpg",
                content_type="image/jpeg", size_bytes=20, confirmed_at=timezone.now(),
            )
        loading.photos.create(category="", object_key="outbound-loading/pending.jpg",
                              content_type="image/jpeg", size_bytes=20)
        url = reverse("loading_detail", args=[loading.pk])
        with patch("hello.outbound_loading_views._storage_available", return_value=True):
            page = self.client.get(url)
        body = page.content.decode()
        first, rest = body.split('id="loading-photo-more"', 1)
        self.assertEqual(first.count("data-loading-photo-tile"), 4)
        self.assertEqual(rest.count("data-loading-photo-tile"), 2)
        self.assertContains(page, "展开其余照片（2）")
        self.assertContains(page, 'type="file" id="loading-photo-files" class="form-control" multiple')
        self.assertNotContains(page, "loading-photo-category")
        self.assertNotContains(page, "空车厢")
        self.assertNotContains(page, 'src="https://')

    def test_read_only_permission_cannot_create_or_upload(self):
        self.assertEqual(self.create().status_code, 302)
        loading = OutboundLoading.objects.get()
        reader = get_user_model().objects.create_user(username="loading-reader")
        manager_group = self.manager.groups.get()
        manager_group.name = "test-loading-original-manager"
        manager_group.save(update_fields=["name"])
        grant_wms_access(reader, self.wh, "view_outbound_orders")
        self.client.force_login(reader)
        self.assertEqual(self.client.get(reverse("loading_detail", args=[loading.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("loading_create")).status_code, 403)
        self.assertEqual(self.json_post("loading_photo_begin", [loading.pk]).status_code, 403)
