from datetime import date
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from hello.models import (
    Customer, FBABoxContent, FBABoxGroup, FBAImportBatch, FBAReturnDocument,
    OutboundLoading, OutboundLoadingSequence, Warehouse,
)
from hello.services.outbound_loading import LoadingError, create_loading, match_orders


class OutboundLoadingDomainTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.actor = get_user_model().objects.create_user(username="truck-operator")
        cls.customer = Customer.objects.create(name="Loading Customer", code="LOAD")
        cls.wh = cls.make_warehouse("LOAD-A")
        cls.other = cls.make_warehouse("LOAD-B")

    @staticmethod
    def make_warehouse(code):
        return Warehouse.objects.create(
            name=code, code=code, warehouse_type="OWNED", country="DE",
            postal_code="10115", city="Berlin", street_address="Example",
        )

    def make_order(self, code, warehouse=None, groups=(("MT-A", 6, 3), ("MT-B", 4, 5)), **overrides):
        warehouse = warehouse or self.wh
        batch = FBAImportBatch.objects.create(
            warehouse=warehouse, kind="OUT", filename="test.xlsx", sha256="test",
        )
        order = FBAReturnDocument.objects.create(**{
            "code": code, "kind": "OUT", "method": "BOX", "source_customer": "Example",
            "source_status": "待出库", "source_created_at": timezone.now(),
            "box_count": sum(group[1] for group in groups),
            "item_count": sum(group[1] * group[2] for group in groups),
            "warehouse": warehouse, "customer": self.customer, "last_batch": batch, **overrides,
        })
        self.replace_groups(order, groups)
        return order

    @staticmethod
    def replace_groups(order, groups):
        order.boxes.all().delete()
        for code, count, per_box in groups:
            box = FBABoxGroup.objects.create(document=order, code=code, count=count, size="60×40×40")
            FBABoxContent.objects.create(box=box, sku=f"SKU-{code}", fnsku="FNSKU", per_box=per_box)

    def save_load(self, selection, **changes):
        return create_loading(**{
            "warehouse": self.wh, "actor": self.actor, "ship_date": date(2026, 12, 18),
            "carrier": "Truck Inc.", "plate": "NE-A 123", "driver": "Driver",
            "selection": selection, **changes,
        })

    def test_match_deduplicates_and_scopes_and_omits_cancelled(self):
        order = self.make_order("FIRST")
        self.make_order("OTHER", warehouse=self.other)
        self.make_order("CANCELLED", source_status="已取消")
        result = match_orders(self.wh, [" first ", "", "FIRST", "OTHER", "CANCELLED", "MISSING"])
        self.assertEqual([row["id"] for row in result["orders"]], [order.pk])
        self.assertEqual([row["number"] for row in result["issues"]], ["OTHER", "CANCELLED", "MISSING"])
        row = result["orders"][0]
        self.assertEqual((row["box_count"], row["pieces"]), (10, 38))
        self.assertEqual((row["cartons"][0]["id"], row["cartons"][0]["pieces"]), ("MT-A", 3))

    def test_one_truck_many_orders_then_residual_boxes_go_on_second_truck(self):
        first, second = self.make_order("FIRST"), self.make_order("SECOND")
        preview = match_orders(self.wh, ["FIRST"])["orders"][0]
        a = self.save_load([
            {"order_id": first.pk, "version": preview["version"], "groups": [{"id": "MT-B", "count": 2}]},
            {"order_id": second.pk, "groups": None},
        ])
        self.assertEqual((a.order_count, a.box_count, a.pieces), (2, 12, 48))
        line = a.lines.get(order=first)
        self.assertEqual((line.box_count, line.pieces), (2, 10))
        carton = line.cartons.get()
        self.assertEqual((carton.count, carton.pieces, carton.carton_number), (2, 10, "MT-B"))
        self.assertEqual(carton.contents, [["SKU-MT-B", "FNSKU", "", 5]])
        self.assertEqual(a.number, "SINO-OUT-20261218-001")
        b = self.save_load([{"order_id": first.pk, "groups": None}])
        self.assertEqual((b.number, b.box_count, b.pieces), ("SINO-OUT-20261218-002", 8, 28))
        self.assertIn("已装完", match_orders(self.wh, ["FIRST"])["issues"][0]["message"])
        first.refresh_from_db()
        self.assertEqual((first.box_count, first.item_count, first.source_status), (10, 38, "待出库"))

    def test_sequences_global_across_warehouses_and_reset_by_date(self):
        first = self.make_order("MAIN")
        foreign = self.make_order("FOREIGN", warehouse=self.other)
        new_day = self.make_order("NEXT")
        self.assertEqual(self.save_load([{"order_id": first.pk}]).number, "SINO-OUT-20261218-001")
        self.assertEqual(self.save_load([{"order_id": foreign.pk}], warehouse=self.other).number,
                         "SINO-OUT-20261218-002")
        self.assertEqual(self.save_load([{"order_id": new_day.pk}], ship_date="2026-12-19").number,
                         "SINO-OUT-20261219-001")
        OutboundLoadingSequence.objects.filter(ship_date=date(2026, 12, 18)).update(last_number=999)
        with self.assertRaisesRegex(LoadingError, "序号已用完"):
            self.save_load([{"order_id": self.make_order("OVERFLOW").pk}])

    def test_missing_breakdown_full_only_and_totals_not_invented(self):
        summary = self.make_order("SUMMARY", groups=(), box_count=6, item_count=12)
        self.make_order("NO-BOX", groups=(), box_count=None, item_count=12)
        result = match_orders(self.wh, ["SUMMARY", "NO-BOX"])
        self.assertEqual(result["issues"][0]["number"], "NO-BOX")
        self.assertFalse(result["orders"][0]["can_split"])
        with self.assertRaisesRegex(LoadingError, "只能整单"):
            self.save_load([{"order_id": summary.pk, "groups": [{"id": "MT-A", "count": 1}]}])
        out = self.save_load([{"order_id": summary.pk, "groups": None}])
        self.assertEqual((out.box_count, out.pieces), (6, 12))
        self.assertFalse(out.lines.get().cartons.exists())

    def test_reimport_identical_rows_is_allowed_but_changed_contents_fail_closed(self):
        order = self.make_order("FIRST")
        self.save_load([{"order_id": order.pk, "groups": [{"id": "MT-A", "count": 1}]}])
        self.replace_groups(order, (("MT-B", 4, 5), ("MT-A", 6, 3)))
        self.assertEqual(match_orders(self.wh, ["FIRST"])["orders"][0]["box_count"], 9)
        self.replace_groups(order, (("MT-B", 4, 5), ("MT-C", 6, 3)))
        with self.assertRaisesRegex(LoadingError, "已变更"):
            self.save_load([{"order_id": order.pk}])

    def test_stale_preview_and_invalid_allocation_roll_back_whole_load(self):
        order, second = self.make_order("FIRST"), self.make_order("SECOND")
        matched = match_orders(self.wh, ["FIRST"])["orders"][0]
        self.save_load([{"order_id": order.pk, "groups": [{"id": "MT-A", "count": 5}]}])
        with self.assertRaisesRegex(LoadingError, "已变更"):
            self.save_load([{"order_id": order.pk, "version": matched["version"]}])
        with self.assertRaisesRegex(LoadingError, "超过余量"):
            self.save_load([{"order_id": second.pk},
                            {"order_id": order.pk, "groups": [{"id": "MT-A", "count": 2}]}])
        self.assertEqual(OutboundLoading.objects.count(), 1)
        self.assertEqual(self.save_load([{"order_id": second.pk}]).number, "SINO-OUT-20261218-002")

    def test_uuid_replay_and_cross_warehouse_rejection(self):
        order = self.make_order("FIRST")
        request_id = str(uuid4())
        selection = [{"order_id": order.pk, "groups": None}]
        original = self.save_load(selection, request_id=request_id)
        self.assertEqual(original.pk, self.save_load(selection, request_id=request_id).pk)
        with self.assertRaisesRegex(LoadingError, "此提交标识已使用"):
            self.save_load(selection, request_id=request_id, warehouse=self.other)
        with self.assertRaisesRegex(LoadingError, "不属于当前仓库"):
            self.save_load(selection, warehouse=self.other)
        with self.assertRaisesRegex(LoadingError, "此提交标识已使用"):
            self.save_load(selection, request_id=request_id, plate="DIFF")
        self.assertEqual(OutboundLoading.objects.count(), 1)
