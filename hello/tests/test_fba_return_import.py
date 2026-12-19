from io import BytesIO
import zipfile
import xml.etree.ElementTree as ET

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from hello.models import Customer, FBABoxGroup, FBAImportBatch, FBAReturnDocument, InventoryTransaction, OperationLog, Warehouse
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
    return xlsx({"按箱出库": [OUT_HEADERS, [*first, "FRST1-F1", 2, 2, "B", "NEW2", "60.000x40.250x40.000 cm", "12.700 kg"],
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

    def test_outbound_status_choices_include_absent_states_but_do_not_change_relabel_choices(self):
        names = ["待处理", "待拣货", "待贴箱标", "待出库", "已出库", "已取消"]
        url = reverse("fba_outbound_list")
        empty = self.client.get(url)
        self.assertEqual(empty.context["statuses"], names)
        for name in names:
            self.assertContains(empty, f">{name}</option>")
        pre = self.preview("fba_outbound", outbound())
        self.assertEqual(self.confirm("fba_outbound", pre).status_code, 302)
        for name in names:
            with self.subTest(status=name):
                result = self.client.get(url, {"status": name})
                self.assertEqual(result.context["page_obj"].paginator.count, int(name == "待贴箱标"))
        preview = self.preview("fba_relabel", relabel())
        self.assertEqual(self.confirm("fba_relabel", preview).status_code, 302)
        self.assertEqual(self.client.get(reverse("fba_relabel_list")).context["statuses"], ["已处理"])

    def test_copy_all_outbound_codes_filters_across_pages_without_relabel(self):
        pre = self.preview("fba_outbound", outbound())
        self.assertEqual(self.confirm("fba_outbound", pre).status_code, 302)
        sample = FBAReturnDocument.objects.get(kind="OUT")
        FBAReturnDocument.objects.bulk_create([
            FBAReturnDocument(
                kind="OUT", method="BOX", code=f"COPY-OUT-{index:02}",
                warehouse=self.warehouse, customer=self.customer, source_status=sample.source_status,
                source_created_at=sample.source_created_at, last_batch=sample.last_batch,
            ) for index in range(28)
        ])
        FBAReturnDocument.objects.create(
            kind="OUT", method="FNSKU", code="COPY-OUT-OTHER-METHOD", warehouse=self.warehouse,
            customer=self.customer, source_status=sample.source_status,
            source_created_at=sample.source_created_at, last_batch=sample.last_batch,
        )
        url = reverse("fba_outbound_list")
        params = dict(order_code="COPY-OUT", method="BOX", page=2)
        response = self.client.get(url, params)
        self.assertEqual(len(response.context["page_obj"]), 3)
        expected = "\n".join(f"COPY-OUT-{index:02}" for index in reversed(range(28)))
        self.assertEqual(response.context["filtered_order_codes"], expected)
        self.assertContains(response, f'<textarea id="filtered-order-codes" hidden readonly>{expected}</textarea>', html=True)
        self.assertContains(response, 'data-copy-target="filtered-order-codes">')
        empty = self.client.get(url, dict(params, order_code="NOT-FOUND"))
        self.assertEqual(empty.context["filtered_order_codes"], "")
        self.assertContains(empty, 'data-copy-target="filtered-order-codes" disabled>')
        self.assertNotContains(self.client.get(reverse("fba_relabel_list")), 'data-copy-target="filtered-order-codes"')

    def test_import_both_and_cross_link_without_double_count_or_stock_change(self):
        pre = self.preview("fba_outbound", outbound())
        self.assertContains(pre, "确认导入")
        header = pre.content.decode().split('预检查结果', 1)[1].split('</div>', 1)[0]
        self.assertIn('确认导入', header)
        self.assertIn('正在导入…', header)
        self.assertContains(pre, 'data-import-spinner aria-hidden="true"', count=2)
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
        self.assertContains(detail, 'class="table table-sm align-middle mb-0 outbound-box-table"')
        packing_section = detail.content.decode().split(">装箱明细", 1)[1].split("仅用于查询", 1)[0]
        self.assertIn("<span>2 箱</span><span>10 件</span>", packing_section)
        self.assertIn("<span>总重量（kg）：25.4</span>", packing_section)
        products_section = detail.content.decode().split(">商品明细", 1)[1].split(">装箱明细", 1)[0]
        self.assertIn("<span>2 SKU</span><span>10 件</span>", products_section)
        self.assertIn(">总重量（kg）：25.4</span>", products_section)
        for section in (products_section, packing_section):
            for sku in ("A", "B"):
                self.assertEqual(section.count(f'data-copy-text="{sku}"'), 1)
        self.assertNotIn("<details", packing_section)
        self.assertNotIn("新条码标签文件", packing_section)
        self.assertContains(detail, "<th>新 FNSKU</th>", html=True)
        self.assertContains(detail, '<th scope="col">尺寸（cm）</th>', html=True)
        self.assertContains(detail, '<th scope="col">重量（kg）</th>', html=True)
        self.assertIn('>60x40.25x40</td>', packing_section)
        self.assertIn('>12.7</td>', packing_section)
        self.assertNotIn("60x40.25x40 cm", packing_section)
        self.assertNotIn("12.7 kg", packing_section)
        self.assertNotContains(detail, "12.700 kg")
        self.assertContains(detail, 'rowspan="2"', count=4)
        self.assertContains(detail, '<th scope="col">箱内件数</th>', html=True)
        self.assertContains(detail, '<th scope="col">新FNSKU</th>', html=True)
        self.assertContains(detail, '<td class="text-nowrap">NEW1</td>', html=True)
        self.assertContains(detail, '<td class="text-nowrap">NEW2</td>', html=True)
        label_doc = FBAReturnDocument.objects.get(kind="LABEL")
        label_detail = self.client.get(reverse("fba_relabel_detail", args=(label_doc.pk,)))
        self.assertNotContains(label_detail, '<details class="border rounded p-2 mb-2" open>')
        listing = self.client.get(reverse("fba_outbound_list"), {"wms_tab": 1})
        detail_url = reverse("fba_outbound_detail", args=(doc.pk,)) + "?wms_tab=1"
        self.assertContains(listing, f'<a data-wms-tab-link href="{detail_url}">FRO1</a>', html=True)
        self.assertContains(detail, "<title>FRO1</title>", html=True)
        self.assertContains(detail, 'data-wms-return-to-list href="' + reverse("fba_outbound_list") + '">返回出库单</a>')
        self.assertContains(self.client.get(reverse("fba_relabel_list")), "FRS1")
        duplicate = self.preview("fba_outbound", outbound())
        self.assertEqual(duplicate.context["preview"]["unchanged"], 1)
        self.assertFalse(duplicate.context["token"])
        self.assertEqual(FBAImportBatch.objects.count(), 2)
        self.assertFalse(InventoryTransaction.objects.exists())

    def test_outbound_detail_shows_lingxing_times_in_order(self):
        headers = ["退货出库单号", "客户", "状态", "创建时间", "仓库", "产品数量", "总箱数",
                   "FNSKU", "SKU", "数量", "提交时间", "出库时间"]
        contents = xlsx({"按FNSKU出库": [
            headers,
            ["FRO-TIME", "旧名(OWNER1)", "待出库", "2026-11-20 11:15:38 UTC+01:00",
             "仓库(W01)", 1, 0, "FNSKU1", "SKU-A", 1, "2026-11-20 12:00:00 UTC+01:00", ""],
        ]})
        preview = self.preview("fba_outbound", contents)
        self.assertEqual(preview.context["preview"]["error_count"], 0)
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        doc = FBAReturnDocument.objects.get(kind="OUT")
        response = self.client.get(reverse("fba_outbound_detail", args=(doc.pk,)))
        for text in ("2026-11-20 11:15:38", "2026-11-20 12:00:00", '<span class="visually-hidden">未记录时间</span>'):
            self.assertContains(response, text)
        body = response.content.decode()
        self.assertLess(body.index(">创建时间<"), body.index(">提交时间<"))
        self.assertLess(body.index(">提交时间<"), body.index(">出库时间<"))
        self.assertLess(body.index(">出库时间<"), body.index(">基本信息<"))
        self.assertNotContains(response, "领星 FBA 出库单 ·")
        self.assertContains(response, 'class="outbound-step is-done"', count=2)
        self.assertContains(response, 'data-copy-text="FRO-TIME"')
        self.assertLess(body.index(">FRO-TIME</h1>"), body.index('data-copy-text="FRO-TIME"'))
        self.assertLess(body.index('data-copy-text="FRO-TIME"'), body.index('badge text-bg-secondary fs-6'))
        for label in ("基本信息", "商品明细", "装箱明细"):
            self.assertContains(response, f'<h2 class="outbound-section-title">{label}</h2>', html=True)
        info = body.split(">基本信息<", 1)[1].split("</dl>", 1)[0]
        self.assertIn('<dl class="outbound-info mb-0">', info)
        for label in ("客户", "出库方式", "总件数 / 总箱数", "FBA 货件 / 参考单号", "物流渠道 / 跟踪号"):
            self.assertIn(f">{label}<", info)
        for label in ("仓库", "领星创建时间", "提交时间", "导入文件"):
            self.assertNotIn(f">{label}<", info)
        self.assertIn("按 FNSKU 出库", info)
        self.assertIn('<dt>备注</dt>', info)
        self.assertTrue(info.rstrip().endswith("—</dd></div>"))
        self.assertLess(body.index(">备注<"), body.index(">收件人信息<"))
        self.assertContains(response, "当前未导入收件人信息。")

    def test_recipient_import_and_display_with_sparse_reimport(self):
        recipient_headers = ["Recipient/收件人", "Telephone/电话", "Country/Region/国家/地区",
                             "Province/State/省/州", "Address1/地址1"]
        head = ["FRO-RECIP", "旧名(OWNER1)", "待出库", "2026-11-20 11:15:38 UTC+01:00", "仓库(W01)", 1, 0]
        headers = ["退货出库单号", "客户", "状态", "创建时间", "仓库", "产品数量", "总箱数",
                   "FNSKU", "SKU", "数量", *recipient_headers]

        def upload(data):
            return self.preview("fba_outbound", xlsx({"按FNSKU出库": [
                headers, [*head, "FNSKU1", "SKU1", 1, *data],
            ]}))

        preview = upload(["<Test Recipient>", "+49 0123", "DE", "Test Province", "Example Street 123"])
        self.assertNotContains(preview, "Example Street 123")
        self.assertEqual(preview.context["preview"]["error_count"], 0)
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        doc = FBAReturnDocument.objects.get()
        self.assertEqual(doc.recipient_info["country"], "DE")
        self.assertEqual(doc.recipient_info["province"], "Test Province")
        url = reverse("fba_outbound_detail", args=(doc.pk,))
        detail = self.client.get(url)
        self.assertContains(detail, "&lt;Test Recipient&gt;")
        self.assertContains(detail, "Example Street 123")
        self.assertIn("no-store", detail.headers["Cache-Control"])
        self.assertNotContains(self.client.get(reverse("fba_outbound_list")), "Example Street 123")
        self.assertEqual(upload(["", "＊＊", "", "", ""]).context["preview"]["unchanged"], 1)
        self.assertEqual(self.confirm("fba_outbound", upload(["", "+49 0456", "", "", ""])).status_code, 302)
        doc.refresh_from_db()
        self.assertEqual(doc.recipient_info["phone"], "+49 0456")
        self.assertEqual(doc.recipient_info["address1"], "Example Street 123")

    def test_box_outbound_merges_recipient_rows_and_rejects_conflicts(self):
        headers = [*OUT_HEADERS, "Company name/公司名称", "Post code/邮编"]
        head = ["FRO-BOX", "旧名(OWNER1)", "待出库", "2026-11-20 11:15:38 UTC+01:00", "仓库(W01)", 5, 1]

        def upload(second_company):
            return self.preview("fba_outbound", xlsx({"按箱出库": [
                headers, [*head, "BOX1", 1, 2, "B", "NEW2", "", "", "Mock Company", ""],
                [head[0], "", "", "", "", "", "", "BOX1", "", 3, "A", "NEW1", "", "", second_company, "00123"],
            ]}))

        rejected = upload("Different Synthetic Company")
        self.assertTrue(any("company" in x for x in rejected.context["preview"]["errors"]))
        self.assertNotContains(rejected, "Different Synthetic Company")
        self.assertFalse(rejected.context["token"])
        preview = upload("")
        self.assertEqual(preview.context["preview"]["error_count"], 0)
        self.assertEqual(self.confirm("fba_outbound", preview).status_code, 302)
        self.assertEqual(FBAReturnDocument.objects.get().recipient_info, {"company": "Mock Company", "postcode": "00123"})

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
                  "shipping_service": "truck", "item_query": "NEW1", "status": "待贴箱标"}
        result = self.client.get(url, params)
        self.assertEqual([x.pk for x in result.context["page_obj"]], [doc.pk])
        self.assertContains(result, '<td class="outbound-method-col">换标装箱</td>')
        self.assertContains(result, "按换标装箱出库")
        self.assertContains(result, "按 FNSKU 出库")
        for heading in ("总件数", "总箱数"):
            self.assertContains(result, f'<th scope="col" class="text-nowrap">{heading}</th>', html=True)
        for full_name in ("客户 (OWNER1)", "客户（OWNER1）"):
            self.customer.name = full_name
            self.customer.save(update_fields=["name"])
            self.assertContains(self.client.get(url, params), f'<span class="outbound-customer-name" title="{full_name}">客户</span>', html=True)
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
        self.assertContains(result, 'id="fba-customer-label">客户名称或代码</div>')
        for name, code in (("015马甲(5Q2P015)", "015马甲(5Q2P015)"), ("015马甲（5Q2P015）", "5Q2P015")):
            self.customer.name, self.customer.code = name, code
            self.customer.save(update_fields=["name", "code"])
            slim = self.client.get(reverse("fba_outbound_list"))
            self.assertEqual(slim.context["customer_choices"], [{"value": str(self.customer.pk), "label": name}])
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
        self.assertContains(listing, '<th scope="col">SKU</th><th scope="col">FNSKU</th><th scope="col" class="outbound-method-col">出库方式</th>', html=True)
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
        badge = '<span class="badge text-bg-danger fs-6">需要换标</span>'
        for doc in listing.context["page_obj"]:
            detail = self.client.get(reverse("fba_outbound_detail", args=[doc.pk]))
            if doc == row:
                self.assertContains(detail, badge, html=True)
                body = detail.content.decode()
                self.assertLess(body.index('badge text-bg-secondary fs-6'), body.index(badge))
            else:
                self.assertNotContains(detail, badge, html=True)
        self.assertContains(listing, '<td class="text-nowrap"></td><td></td>', html=True, count=2)
        self.assertNotContains(self.client.get(reverse("fba_relabel_list")), '<th scope="col">新条码</th>', html=True)

        url = reverse("fba_outbound_list")
        def codes(response):
            return {doc.code for doc in response.context["page_obj"]}
        self.assertEqual(codes(listing), {"FRO1", "FRO-NEW", "FRO-BLANK"})
        required = self.client.get(url, {"relabel": "yes", "status": "待贴箱标", "q": "OLD1"})
        self.assertEqual(codes(required), {"FRO-NEW"})
        self.assertContains(required, '<option value="yes" selected>需要</option>', html=True)
        self.assertEqual(codes(self.client.get(url, {"relabel": "no"})), {"FRO1", "FRO-BLANK"})
        self.assertEqual(codes(self.client.get(url, {"relabel": "yes", "q": "FRO-BLANK"})), set())
        self.assertEqual(codes(self.client.get(url, {"relabel": "invalid"})), codes(listing))
        self.assertNotContains(self.client.get(reverse("fba_relabel_list"), {"relabel": "yes"}), 'id="fba-relabel"')

    def test_carton_label_confirm_repeat_undo_restart_and_audit(self):
        grant_wms_access(self.user, self.warehouse, "manage_outbound_carton_labels")
        pre = self.preview("fba_outbound", outbound())
        self.confirm("fba_outbound", pre)
        doc = FBAReturnDocument.objects.get()
        url = reverse("fba_outbound_carton_label", args=[doc.pk])
        detail = reverse("fba_outbound_detail", args=[doc.pk]) + "?wms_tab=1"
        self.assertContains(self.client.get(detail), 'value="confirm">提交贴箱标</button>')
        self.assertEqual(self.client.get(url).status_code, 405)
        confirmed = self.client.post(url + "?wms_tab=1", {"action": "confirm"}, follow=True)
        self.assertEqual(confirmed.redirect_chain, [(detail, 302)])
        self.assertContains(confirmed, "确认贴箱标成功。", count=1)
        doc.refresh_from_db()
        first = doc.carton_labeled_at
        self.assertEqual(doc.carton_labeled_by, self.user)
        self.assertEqual(doc.display_status, "待出库")
        self.assertEqual(self.client.get(reverse("fba_outbound_list"), {"status": "待出库"}).context["page_obj"].paginator.count, 1)
        self.assertContains(self.client.get(detail), 'value="undo"')
        self.client.post(url, {"action": "confirm"})
        doc.refresh_from_db()
        self.assertEqual(doc.carton_labeled_at, first)
        self.assertEqual(OperationLog.objects.filter(module="OUTBOUND").count(), 1)
        self.client.post(url, {"action": "undo", "labeled_revision": "stale"})
        doc.refresh_from_db()
        self.assertEqual(doc.carton_labeled_at, first)
        self.client.post(url, {"action": "undo", "labeled_revision": first.isoformat()})
        doc.refresh_from_db()
        self.assertIsNone(doc.carton_labeled_at)
        self.assertIsNone(doc.carton_labeled_by)
        self.assertEqual(doc.display_status, "待贴箱标")
        audit = OperationLog.objects.get(operation_type="CARTON_LABEL_UNDO")
        self.assertEqual(audit.before_state["carton_labeled_at"], first.isoformat())
        self.assertEqual(audit.operator, self.user)
        self.assertEqual(audit.scope.warehouse_links.get().warehouse_id, self.warehouse.pk)
        self.client.post(url, {"action": "confirm"})
        doc.refresh_from_db()
        self.assertGreater(doc.carton_labeled_at, first)

    def test_list_submits_only_pending_orders_and_preserves_filters(self):
        listing = reverse("fba_outbound_list")
        relabel_list = reverse("fba_relabel_list")
        self.confirm("fba_outbound", self.preview("fba_outbound", outbound()))
        doc = FBAReturnDocument.objects.get()
        endpoint = reverse("fba_outbound_carton_label", args=[doc.pk])
        self.assertNotContains(self.client.get(listing), endpoint)
        grant_wms_access(self.user, self.warehouse, "manage_outbound_carton_labels")
        query = "page=1&wms_tab=1&order_code=FRO"
        page = self.client.get(listing + "?" + query)
        self.assertContains(page, 'value="confirm">提交贴箱标</button>', count=1)
        self.assertContains(page, endpoint + "?page=1&amp;wms_tab=1&amp;order_code=FRO")
        self.assertNotContains(self.client.get(relabel_list), "提交贴箱标")
        result = self.client.post(endpoint + "?" + query, {"action": "confirm", "return_to": "list"}, follow=True)
        self.assertEqual(result.redirect_chain, [(listing + "?" + query, 302)])
        self.assertContains(result, "确认贴箱标成功。", count=1)
        self.assertNotContains(result, 'value="confirm">提交贴箱标</button>')
        self.assertNotContains(result, 'value="undo"')
        doc.refresh_from_db()
        self.assertEqual(doc.display_status, "待出库")

    def test_carton_label_survives_import_and_terminal_status_blocks_undo(self):
        grant_wms_access(self.user, self.warehouse, "manage_outbound_carton_labels")
        self.confirm("fba_outbound", self.preview("fba_outbound", outbound()))
        doc = FBAReturnDocument.objects.get()
        url = reverse("fba_outbound_carton_label", args=[doc.pk])
        self.client.post(url, {"action": "confirm"})
        doc.refresh_from_db()
        first = doc.carton_labeled_at
        duplicate = self.preview("fba_outbound", outbound())
        self.assertEqual(duplicate.context["preview"]["unchanged"], 1)
        shipped = self.preview("fba_outbound", outbound("已出库"))
        self.assertEqual(self.confirm("fba_outbound", shipped).status_code, 302)
        doc.refresh_from_db()
        self.assertEqual(doc.display_status, "已出库")
        self.assertEqual(doc.carton_labeled_at, first)
        self.assertEqual(doc.carton_labeled_by, self.user)
        self.client.post(url, {"action": "undo", "labeled_revision": first.isoformat()})
        doc.refresh_from_db()
        self.assertEqual(doc.carton_labeled_at, first)
        self.assertNotContains(self.client.get(reverse("fba_outbound_detail", args=[doc.pk])), 'value="undo"')
        self.assertEqual(OperationLog.objects.filter(module="OUTBOUND").count(), 1)

    def test_carton_label_permission_and_warehouse_are_enforced(self):
        self.confirm("fba_outbound", self.preview("fba_outbound", outbound()))
        doc = FBAReturnDocument.objects.get()
        url = reverse("fba_outbound_carton_label", args=[doc.pk])
        self.assertEqual(self.client.post(url, {"action": "confirm"}).status_code, 403)
        self.assertNotContains(self.client.get(reverse("fba_outbound_detail", args=[doc.pk])), 'value="confirm"')
        other_warehouse = Warehouse.objects.create(
            name="Warehouse 2", code="W02", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Test 2",
        )
        other = get_user_model().objects.create_user(username="fba-other-warehouse")
        grant_wms_access(other, other_warehouse, "view_outbound_orders", "manage_outbound_carton_labels")
        self.client.force_login(other)
        self.assertEqual(self.client.post(url, {"action": "confirm"}).status_code, 404)
        doc.refresh_from_db()
        self.assertIsNone(doc.carton_labeled_at)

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
