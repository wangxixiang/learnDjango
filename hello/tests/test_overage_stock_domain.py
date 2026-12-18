from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import connections
from django.test import TestCase, TransactionTestCase

from hello.models import (
    Customer, CustomerProduct, Inventory, InventorySnapshotRow, Location, LocationLock,
    OverageBalance, OverageMovement, Product, Warehouse, WarehouseZone,
)
from hello.services.overage_stock import OverageStockError, eligible_locations, move_stock
from hello.tests.management_utils import grant_wms_access


class OverageStockDomainTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def warehouse(code):
            return Warehouse.objects.create(
                name=code, code=code, warehouse_type="OWNED",
                country="DE", postal_code="10115", city="Berlin", street_address="Test 1",
            )
        cls.warehouse = warehouse("DEDUS001")
        cls.other = warehouse("OTHER")
        cls.zone = WarehouseZone.objects.create(
            warehouse=cls.warehouse, code="OV", name="Overage", zone_type=WarehouseZone.ZoneType.OVERAGE,
        )
        cls.location = Location.objects.create(warehouse=cls.warehouse, warehouse_zone=cls.zone, code="OV01")
        cls.invalid = Location.objects.create(warehouse=cls.warehouse, warehouse_zone=cls.zone, code="OV67")
        cls.rack = Location.objects.create(
            warehouse=cls.warehouse, warehouse_zone=cls.zone, code="OV02", location_type=Location.LocationType.RACK,
        )
        cls.actor = get_user_model().objects.create_user(username="overage-manager")
        grant_wms_access(cls.actor, cls.warehouse, "view_inventory_wms", "manage_overage_stock")
        cls.product = CustomerProduct.objects.create(
            customer=Customer.objects.create(name="Test client"),
            product=Product.objects.create(name="Test product", weight=1), customer_sku="SAMPLE", name="Sample",
        )

    def move(self, action, good=0, defective=0, request_id=None, **options):
        return move_stock(
            options.pop("warehouse", self.warehouse), self.actor, options.pop("location_code", "OV01"), self.product,
            action, good, defective, request_id or uuid4(), **options,
        )

    def balance(self):
        return OverageBalance.objects.values_list("good_qty", "defective_qty").get()

    def test_in_out_isolated_and_atomic_when_one_quality_insufficient(self):
        normal = Inventory.objects.create(location=self.location, customer_product=self.product, quantity=4, status=1)
        self.move("IN", 10, 4)
        self.move("OUT", 3, 1)
        self.assertEqual(self.balance(), (7, 3))
        with self.assertRaises(OverageStockError):
            self.move("OUT", 2, 4)
        self.assertEqual(self.balance(), (7, 3))
        self.assertEqual(OverageMovement.objects.count(), 2)
        normal.refresh_from_db()
        self.assertEqual(normal.quantity, 4)
        self.assertFalse(InventorySnapshotRow.objects.exists())

    def test_retry_returns_same_movement_and_rejects_reused_id_with_different_data(self):
        request_id = uuid4()
        first = self.move("IN", 10, request_id=request_id, reason="counted")
        second = self.move("IN", 10, request_id=request_id, reason="counted")
        self.assertEqual(first.pk, second.pk)
        with self.assertRaises(OverageStockError):
            self.move("IN", 20, request_id=request_id, reason="counted")
        self.assertEqual(self.balance(), (10, 0))
        self.assertEqual(OverageMovement.objects.count(), 1)

    def test_reverses_only_once_and_only_when_balance_allows_it(self):
        incoming = self.move("IN", 4, 1)
        outgoing = self.move("OUT", 3)
        with self.assertRaises(OverageStockError):
            self.move("REVERSE", reverses=incoming)
        self.assertEqual(self.balance(), (1, 1))
        reversed_out = self.move("REVERSE", reverses=outgoing)
        self.assertEqual((reversed_out.good_delta, reversed_out.defective_delta, reversed_out.reverses_id),
                         (3, 0, outgoing.pk))
        self.assertEqual(self.balance(), (4, 1))
        with self.assertRaises(OverageStockError):
            self.move("REVERSE", reverses=outgoing)
        with self.assertRaises(OverageStockError):
            self.move("REVERSE", reverses=reversed_out)
        self.move("REVERSE", reverses=incoming)
        self.assertEqual(self.balance(), (0, 0))
        self.assertEqual(OverageMovement.objects.count(), 4)
        with self.assertRaises(ValueError):
            incoming.save()
        with self.assertRaises(ValueError):
            incoming.delete()
        with self.assertRaises(ValueError):
            OverageMovement.objects.filter(pk=incoming.pk).update(reason="rewritten")

    def test_only_eligible_unlocked_locations_and_authorized_warehouse(self):
        self.assertEqual(list(eligible_locations(self.warehouse)), [self.location])
        with self.assertRaises(PermissionDenied):
            self.move("IN", 1, warehouse=self.other)
        for code in (self.invalid.code, self.rack.code, "NG01"):
            with self.assertRaises(OverageStockError):
                self.move("IN", 1, location_code=code)
        LocationLock.objects.create(location=self.location, locked_by=self.actor)
        with self.assertRaises(OverageStockError):
            self.move("IN", 1)
        self.actor.groups.clear()
        with self.assertRaises(PermissionDenied):
            self.move("IN", 1)
        self.assertFalse(OverageBalance.objects.exists())
        self.assertFalse(OverageMovement.objects.exists())


class OverageStockConcurrencyTests(TransactionTestCase):
    def setUp(self):
        OverageStockDomainTests.setUpTestData.__func__(self.__class__)

    def test_two_simultaneous_decrements_cannot_overdraw(self):
        move_stock(self.warehouse, self.actor, "OV01", self.product, "IN", 5, 0, uuid4())
        barrier = Barrier(2)

        def decrement():
            # Fetch the operator independently so profile caches aren't shared.
            actor = get_user_model().objects.get(pk=self.actor.pk)
            barrier.wait(timeout=5)
            try:
                move_stock(self.warehouse, actor, "OV01", self.product, "OUT", 4, 0, uuid4())
                return True
            except OverageStockError:
                return False
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: decrement(), range(2)))
        self.assertEqual(sorted(outcomes), [False, True])
        self.assertEqual(OverageBalance.objects.get().good_qty, 1)
        self.assertEqual(OverageMovement.objects.filter(action=OverageMovement.Action.OUT).count(), 1)
