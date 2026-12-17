from io import BytesIO
import zipfile
import xml.etree.ElementTree as ET

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from hello.models import Customer, FBABoxGroup, FBAImportBatch, FBAReturnDocument, InventoryTransaction, Warehouse
from hello.product_import import MAIN, DOC_REL, PKG_REL
from hello.tests.management_utils import grant_wms_access


OUT_HEADERS = ["退货出库单号", "客户", "状态", "创建时间", "仓库", "产品数量", "总箱数",
               "箱类型号", "出库箱数", "每箱数量", "SKU", "新FNSKU", "箱子尺寸", "箱子重量"]
LABEL_HEADERS = ["换标服务单号", "客户", "状态", "创建时间", "换标数量/预报数量", "装箱数量",
                 "箱类型号", "总箱数", "箱内产品数", "总数量", "SKU", "新FNSKU", "预报处理数量"]


def xlsx(tabs):
    wb = ET.Element(f"{{{MAIN}}}workbook")
    sheets = ET.SubElement(wb, f"{{{MAIN}}}sheets")
    rels = ET.Element(f"{{{PKG_REL}}}Relationships")
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for i, (name, rows) in enumerate(tabs.items(), 1):
            ET.SubElement(sheets, f"{{{MAIN}}}sheet", {"name": name, f"{{{DOC_REL}}}id": f"rId{i}"})
            ET.SubElement(rels, f"{{{PKG_REL}}}Relationship", {"Id": f"rId{i}", "Target": f"worksheets/sheet{i}.xml"})
            ws = ET.Element(f"{{{MAIN}}}worksheet")
            data = ET.SubElement(ws, f"{{{MAIN}}}sheetData")
            for n, values in enumerate(rows, 1):
                row = ET.SubElement(data, f"{{{MAIN}}}row", r=str(n))
                for j, value in enumerate(values):
                    assert j < 26
                    cell = ET.SubElement(row, f"{{{MAIN}}}c", r=f"{chr(j+65)}{n}", t="inlineStr")
                    ET.SubElement(ET.SubElement(cell, f"{{{MAIN}}}is"), f"{{{MAIN}}}t").text = str(value)
            archive.writestr(f"xl/worksheets/sheet{i}.xml", ET.tostring(ws))
        archive.writestr("xl/workbook.xml", ET.tostring(wb))
        archive.writestr("xl/_rels/.rels", ET.tostring(rels))
        archive.writestr("xl/_rels/workbook.xml.rels", ET.tostring(rels))
    return stream.getvalue()


def outbound(status="待出库", warehouse="W01"):
    first = ("FRO1", "旧名(OWNER1)", status, "2026-11-20 11:15:38 UTC+01:00", f"仓库({warehouse})", "10", "2")
    return xlsx({"按箱出库": [OUT_HEADERS, [*first, "FRST1-F1", 2, 2, "B", "NEW2", "60x40x40 cm", "12 kg"],
                                       [first[0], "", "", "", "", "", "", "FRST1-F1", "", 3, "A", "NEW1", "", ""]]})


def relabel():
    first = ["FRS1", "旧名(OWNER1)", "已处理", "2026-11-19 10:00:00 UTC+01:00", "11/11", 3]
    return xlsx({"Sheet1": [LABEL_HEADERS,
            [*first, "FRST1-F1", 2, 10, 5, "A", "NEW1", 3],
            [*first, "FRST1-F1", 2, 10, 5, "B", "NEW2", 2],
            [*first, "FRST1-F2", 1, 1, 1, "A", "NEW1", 1]]})


class FBAReturnImportTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="fba-test")
        self.warehouse = Warehouse.objects.create(
            name="Warehouse 1", code="W01", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Test 1",
        )
        grant_wms_access(self.user, self.warehouse, "view_outbound_orders", "edit_outbound_orders")
        self.client.force_login(self.user)
        self.customer = Customer.objects.create(code="OWNER1(客户)", name="客户")

    def preview(self, base, content):
        return self.client.post(reverse(base + "_import"), {
            "action": "preview", "file": SimpleUploadedFile("sample.xlsx", content),
        })

    def confirm(self, base, preview):
        return self.client.post(reverse(base + "_import"), {"action": "confirm", "token": preview.context["token"]})

    def test_import_both_and_cross_link_without_double_count_or_stock_change(self):
        pre = self.preview("fba_outbound", outbound())
        self.assertContains(pre, "确认导入")
        self.assertEqual(pre.context["preview"]["error_count"], 0)
        self.assertFalse(FBAReturnDocument.objects.exists())
        self.assertEqual(self.confirm("fba_outbound", pre).status_code, 302)
        doc = FBAReturnDocument.objects.get(kind="OUT")
        self.assertEqual((doc.box_count, doc.item_count, doc.boxes.get().items.count()), (2, 10, 2))
        pre2 = self.preview("fba_relabel", relabel())
        self.assertEqual(pre2.context["preview"]["error_count"], 0)
        self.assertEqual(self.confirm("fba_relabel", pre2).status_code, 302)
        self.assertEqual(FBABoxGroup.objects.filter(document__kind="LABEL").count(), 2)
        detail = self.client.get(reverse("fba_outbound_detail", args=(doc.pk,)))
        self.assertContains(detail, "FRS1")
        self.assertContains(detail, "FRST1-F1")
        listing = self.client.get(reverse("fba_outbound_list"), {"wms_tab": 1})
        detail_url = reverse("fba_outbound_detail", args=(doc.pk,)) + "?wms_tab=1"
        self.assertContains(listing, f'<a data-wms-tab-link href="{detail_url}">FRO1</a>', html=True)
        self.assertContains(detail, "<title>FRO1</title>", html=True)
        self.assertContains(detail, 'data-wms-tab-link href="' + reverse("fba_outbound_list") + '"')
        self.assertContains(self.client.get(reverse("fba_relabel_list")), "FRS1")
        duplicate = self.preview("fba_outbound", outbound())
        self.assertEqual(duplicate.context["preview"]["unchanged"], 1)
        self.assertFalse(duplicate.context["token"])
        self.assertEqual(FBAImportBatch.objects.count(), 2)
        self.assertFalse(InventoryTransaction.objects.exists())

    def test_outbound_list_displays_imported_shipment_and_reference(self):
        headers = ["退货出库单号", "客户", "状态", "创建时间", "仓库", "产品数量", "总箱数",
                   "FNSKU", "SKU", "数量", "FBA Shipment ID/FBA货件ID", "Reference No./参考单号"]
        head = ["旧名(OWNER1)", "待出库", "2026-11-20 11:15:38 UTC+01:00", "仓库(W01)"]
        contents = xlsx({"按FNSKU出库": [
            headers,
            ["FRO-REF", *head, 1, 0, "FNSKU1", "SKU-A", 1, "FBA-TEST-ID", "REF-TEST-42"],
            ["FRO-EMPTY", *head, 1, 0, "FNSKU1", "SKU-A", 1, "", ""],
        ]})
        preview = self.preview("fba_outbound", contents)
        self.assertEqual(preview.context["preview"]["error_count"], 0)
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        listing = self.client.get(reverse("fba_outbound_list"))
        self.assertContains(listing, '<th scope="col">物流跟踪号</th><th scope="col">FBA Shipment ID</th>'
                                     '<th scope="col">Reference Number</th>', html=True)
        self.assertContains(listing, '<td class="text-nowrap">FBA-TEST-ID</td><td class="text-nowrap">REF-TEST-42</td>', html=True)
        self.assertContains(listing, '<td class="text-nowrap">—</td><td class="text-nowrap">—</td>', html=True)
        self.assertNotContains(self.client.get(reverse("fba_relabel_list")), "Reference Number")

    def test_outbound_field_filters_combine(self):
        preview = self.preview("fba_outbound", outbound())
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        doc = FBAReturnDocument.objects.get(kind="OUT")
        FBAReturnDocument.objects.filter(pk=doc.pk).update(shipping_service="Sinotans Truck", tracking_no="TRACK12", shipment_id="SHIP12")
        url = reverse("fba_outbound_list")
        params = {"order_code": "RO1", "customer_query": "OWNER1", "method": "BOX",
                  "shipping_service": "truck", "item_query": "NEW1", "status": "待出库"}
        result = self.client.get(url, params)
        self.assertEqual([x.pk for x in result.context["page_obj"]], [doc.pk])
        for key, value in (("order_code", "NEW1"), ("customer_query", "TRACK12"),
                           ("method", "FNSKU"), ("shipping_service", "Unmatched"),
                           ("item_query", "RO1"), ("item_query", "TRACK12"), ("item_query", "SHIP12")):
            with self.subTest(key=key):
                filtered = self.client.get(url, {**params, key: value})
                self.assertEqual(filtered.context["page_obj"].paginator.count, 0)
        by_name = self.client.get(url, {"customer_query": self.customer.name, "item_query": "NEW1"})
        self.assertEqual([x.pk for x in by_name.context["page_obj"]], [doc.pk])
        for name in ("order_code", "customer_ids", "method", "shipping_channels", "item_query"):
            self.assertContains(result, f'name="{name}"')
            self.assertNotContains(self.client.get(reverse("fba_relabel_list")), f'name="{name}"')

    def test_outbound_customer_dropdown_uses_current_warehouse_orders(self):
        preview = self.preview("fba_outbound", outbound())
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        unused = Customer.objects.create(code="OWNER2", name="Not on these orders")
        url = reverse("fba_outbound_list")
        result = self.client.get(url, {"customer_ids": [str(self.customer.pk)], "item_query": "NEW1"})
        self.assertEqual([doc.code for doc in result.context["page_obj"]], ["FRO1"])
        self.assertContains(result, "客户 · OWNER1(客户)")
        self.assertContains(result, "已选 1 项")
        self.assertNotContains(result, unused.name)
        invalid = self.client.get(url, {"customer_ids": [str(unused.pk), "invalid"]})
        self.assertEqual(invalid.context["page_obj"].paginator.count, 0)

    def test_outbound_shipping_dropdown_combines_selected_channels(self):
        preview = self.preview("fba_outbound", outbound())
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        doc = FBAReturnDocument.objects.get(kind="OUT")
        FBAReturnDocument.objects.filter(pk=doc.pk).update(shipping_service="Sinotans Truck")
        for code, channel in [("FRO-DHL", "DHL-DO(DE-DHL)"), ("FRO-UPS", "UPS")]:
            doc.pk = None
            doc.code = code
            doc.shipping_service = channel
            doc.save(force_insert=True)
        url = reverse("fba_outbound_list")
        result = self.client.get(url, {"shipping_channels": ["DE-DHL", "Sinotans Truck"]})
        self.assertEqual({row.code for row in result.context["page_obj"]}, {"FRO1", "FRO-DHL"})
        self.assertContains(result, "已选 2 项")
        self.assertEqual([x["value"] for x in result.context["shipping_choices"]],
                         ["SPK", "DE-DHL", "DE-DHLIN", "Sinotans Truck"])
        self.assertContains(result, "客户自提")
        self.assertContains(result, "DHL-IN")
        self.assertContains(result, '<th scope="col">物流渠道</th>', html=True)
        self.assertContains(result, '<td>DHL-DO</td>', html=True)
        self.assertNotContains(result, '<td>DHL-DO(DE-DHL)</td>', html=True)
        self.assertNotContains(self.client.get(reverse("fba_relabel_list")),
                               '<th scope="col">物流渠道</th>', html=True)
        self.assertEqual(self.client.get(url, {"shipping_channels": ["DE-DHLIN"]}).context["page_obj"].paginator.count, 0)
        FBAReturnDocument.objects.filter(code="FRO-UPS").update(shipping_service="客户自提（SPK）")
        self.assertEqual([row.code for row in self.client.get(url, {"shipping_channels": ["SPK"]}).context["page_obj"]],
                         ["FRO-UPS"])
        exact = self.client.get(url, {"shipping_channels": ["DH"]})
        self.assertEqual(exact.context["page_obj"].paginator.count, 0)
        combined = self.client.get(url, {"shipping_channels": ["SPK", "DE-DHL"], "order_code": "FRO-DHL"})
        self.assertEqual([row.code for row in combined.context["page_obj"]], ["FRO-DHL"])

    def test_document_import_buttons_follow_search_and_reset(self):
        for base in ("fba_outbound", "fba_relabel"):
            with self.subTest(base=base):
                listing = self.client.get(reverse(base + "_list"))
                self.assertNotContains(listing, "导入领星 Excel")
                import_url = reverse(base + "_import")
                self.assertContains(listing, f'<a class="btn btn-outline-primary" href="{import_url}">导入 Excel</a>', html=True)
                body = listing.content.decode()
                self.assertLess(body.index(">搜索</button>"), body.index(">重置</a>"))
                self.assertLess(body.index(">重置</a>"), body.index(">导入 Excel</a>"))
                if base == "fba_relabel":
                    self.assertNotContains(listing, '<h1 class="h5 mb-0">换标单</h1>', html=True)
                    self.assertNotContains(listing, "FBA 退货 · W01")
                else:
                    self.assertNotContains(listing, '<h1 class="h5 mb-0">出库单</h1>', html=True)
                    self.assertNotContains(listing, "FBA 退货 · W01")

    def test_outbound_list_shows_distinct_skus_with_collapsed_disclosure(self):
        headers = ["退货出库单号", "客户", "状态", "创建时间", "仓库", "产品数量", "总箱数",
                   "FNSKU", "SKU", "数量"]
        head = ["旧名(OWNER1)", "待出库", "2026-11-20 11:15:38 UTC+01:00", "仓库(W01)"]
        contents = xlsx({"按FNSKU出库": [
            headers,
            ["FRO-MULTI", *head, 3, 0, "FNSKU2", "SKU-B", 1],
            ["FRO-MULTI", *head, 3, 0, "FNSKU1", "SKU-A", 1],
            ["FRO-MULTI", *head, 3, 0, "FNSKU3", "SKU-A", 1],
            ["FRO-SINGLE", *head, 1, 0, "FNSKU9", "SKU-ONLY", 1],
        ]})
        preview = self.preview("fba_outbound", contents)
        self.assertEqual(preview.context["preview"]["error_count"], 0)
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        boxed = self.preview("fba_outbound", outbound())
        self.assertEqual(self.confirm("fba_outbound", boxed).status_code, 302)

        url = reverse("fba_outbound_list")
        listing = self.client.get(url)
        self.assertContains(listing, '<th scope="col">SKU</th><th scope="col">FNSKU</th><th scope="col">出库方式</th>', html=True)
        self.assertEqual({doc.code: doc.fnskus for doc in listing.context["page_obj"]},
                         {"FRO-MULTI": ["FNSKU1", "FNSKU3", "FNSKU2"], "FRO-SINGLE": ["FNSKU9"], "FRO1": ["NEW1", "NEW2"]})
        self.assertContains(listing, '<details><summary>SKU-A <span class="text-body-secondary small">+1</span></summary>'
                                     '<div class="ps-3">SKU-B</div></details>', html=True, count=1)
        self.assertContains(listing, '<td class="text-nowrap">SKU-ONLY</td>', html=True)
        self.assertEqual({doc.code: doc.skus for doc in listing.context["page_obj"]},
                         {"FRO-MULTI": ["SKU-A", "SKU-B"], "FRO-SINGLE": ["SKU-ONLY"], "FRO1": ["A", "B"]})
        filtered = self.client.get(url, {"q": "SKU-B"})
        self.assertEqual([(doc.code, doc.skus) for doc in filtered.context["page_obj"]],
                         [("FRO-MULTI", ["SKU-A", "SKU-B"])])
        self.assertNotContains(self.client.get(reverse("fba_relabel_list")), '<th scope="col">SKU</th>', html=True)

    def test_outbound_list_uses_nonempty_new_barcode_for_relabel(self):
        headers = ["退货出库单号", "客户", "状态", "创建时间", "仓库", "产品数量", "总箱数",
                   "FNSKU", "SKU", "数量", "Whether to Replace Label/是否换标", "New Barcode/新条码"]
        head = ["旧名(OWNER1)", "待出库", "2026-11-20 11:15:38 UTC+01:00", "仓库(W01)"]
        contents = xlsx({"按FNSKU出库": [
            headers,
            ["FRO-NEW", *head, 3, 0, "OLD1", "A", 1, "否", " 0099 "],
            ["FRO-NEW", *head, 3, 0, "OLD2", "B", 1, "是", "NEW2"],
            ["FRO-NEW", *head, 3, 0, "OLD3", "C", 1, "是", "0099"],
            ["FRO-BLANK", *head, 1, 0, "OLD1", "A", 1, "是", "  "],
        ]})
        preview = self.preview("fba_outbound", contents)
        self.assertEqual(preview.context["preview"]["error_count"], 0)
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        boxed = self.preview("fba_outbound", outbound())
        self.assertEqual(self.confirm("fba_outbound", boxed).status_code, 302)
        listing = self.client.get(reverse("fba_outbound_list"))
        self.assertContains(listing, '<th scope="col">换标</th>', html=True)
        self.assertContains(listing, '<th scope="col">新条码</th>', html=True)
        self.assertContains(listing, '<td class="text-nowrap">需要</td><td>0099、NEW2</td>', html=True, count=1)
        row = next(doc for doc in listing.context["page_obj"] if doc.code == "FRO-NEW")
        self.assertEqual(row.fnskus, ["OLD1", "OLD2", "OLD3"])
        self.assertContains(listing, '<td class="text-nowrap"></td><td></td>', html=True, count=2)
        self.assertNotContains(self.client.get(reverse("fba_relabel_list")), '<th scope="col">新条码</th>', html=True)

        url = reverse("fba_outbound_list")
        def codes(response):
            return {doc.code for doc in response.context["page_obj"]}
        self.assertEqual(codes(listing), {"FRO1", "FRO-NEW", "FRO-BLANK"})
        required = self.client.get(url, {"relabel": "yes", "status": "待出库", "q": "OLD1"})
        self.assertEqual(codes(required), {"FRO-NEW"})
        self.assertContains(required, '<option value="yes" selected>需要</option>', html=True)
        self.assertEqual(codes(self.client.get(url, {"relabel": "no"})), {"FRO1", "FRO-BLANK"})
        self.assertEqual(codes(self.client.get(url, {"relabel": "yes", "q": "FRO-BLANK"})), set())
        self.assertEqual(codes(self.client.get(url, {"relabel": "invalid"})), codes(listing))
        self.assertNotContains(self.client.get(reverse("fba_relabel_list"), {"relabel": "yes"}), 'id="fba-relabel"')

    def test_old_export_cannot_reopen_shipped_order(self):
        pre = self.preview("fba_outbound", outbound("已出库"))
        self.assertEqual(self.confirm("fba_outbound", pre).status_code, 302)
        old = self.preview("fba_outbound", outbound("待出库"))
        self.assertEqual(old.context["preview"]["skipped"], 1)
        self.assertFalse(old.context["token"])
        self.assertEqual(FBAReturnDocument.objects.get().source_status, "已出库")

    def test_wrong_warehouse_and_wrong_export_are_blocked(self):
        pre = self.preview("fba_outbound", outbound(warehouse="W02"))
        self.assertGreater(pre.context["preview"]["error_count"], 0)
        self.assertFalse(pre.context["token"])
        cross = self.preview("fba_relabel", outbound())
        self.assertIsNone(cross.context["preview"])
        self.assertFalse(FBAReturnDocument.objects.exists())

    def test_view_permission_does_not_grant_import_and_cross_warehouse_detail(self):
        pre = self.preview("fba_outbound", outbound())
        self.assertEqual(self.confirm("fba_outbound", pre).status_code, 302)
        other = get_user_model().objects.create_user(username="fba-read-only")
        warehouse2 = Warehouse.objects.create(
            name="Warehouse 2", code="W02", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Test 2",
        )
        grant_wms_access(other, warehouse2, "view_outbound_orders")
        # The shared helper reuses one test group; remove its edit grant now.
        from django.contrib.auth.models import Permission
        other.groups.get().permissions.remove(Permission.objects.get(codename="edit_outbound_orders"))
        self.client.logout()
        self.client.force_login(other)
        self.assertEqual(self.client.get(reverse("fba_outbound_import")).status_code, 403)
        self.assertEqual(self.client.get(reverse("fba_outbound_detail", args=(FBAReturnDocument.objects.get().pk,))).status_code, 404)
