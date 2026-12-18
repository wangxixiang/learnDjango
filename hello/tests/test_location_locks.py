from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from hello.models import InventorySnapshot, InventorySnapshotRow, Location, LocationLock, OperationLog, Warehouse
from hello.tests.management_utils import grant_wms_access


class LocationLocksTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        def warehouse(code):
            return Warehouse.objects.create(
                name=code, code=code, warehouse_type="OWNED",
                country="DE", postal_code="10115", city="Berlin", street_address="Test 1",
            )
        cls.warehouse = warehouse("DEDUS001")
        cls.other = warehouse("OTHER")
        cls.local = Location.objects.create(warehouse=cls.warehouse, code="H105-28-L01")
        cls.local_second = Location.objects.create(warehouse=cls.warehouse, code="H105-28-L03")
        cls.foreign = Location.objects.create(warehouse=cls.other, code=cls.local.code)
        cls.viewer = get_user_model().objects.create_user(username="location-viewer")
        cls.manager = get_user_model().objects.create_user(username="location-manager")
        grant_wms_access(cls.viewer, cls.warehouse, "view_inventory_wms")
        # Give write authority to the manager without modifying the viewer's role.
        from django.contrib.auth.models import Group, Permission
        from hello.models import WMSRole
        manager_group = Group.objects.create(name="location-manager-role")
        WMSRole.objects.create(group=manager_group, role_type=WMSRole.RoleType.BUSINESS)
        manager_group.permissions.add(*Permission.objects.filter(
            content_type__app_label="hello", content_type__model="wmspermissionanchor",
            codename__in=["view_inventory_wms", "manage_location_locks"],
        ))
        grant_wms_access(cls.manager, cls.warehouse, "view_inventory_wms")
        cls.manager.groups.set([manager_group])
        cls.manager.wms_profile.warehouses.add(cls.other)
        cls.snapshots = []
        for number, day, quantity in [("20261216000000", 2, 0), ("20261217000000", 1, 2)]:
            snapshot = InventorySnapshot.objects.create(
                source_system="TEST", snapshot_no=number, snapshot_at=timezone.now() - timedelta(days=day),
                source_file="test.xlsx", source_sha256=number.ljust(64, "0"),
            )
            InventorySnapshotRow.objects.create(
                snapshot=snapshot, warehouse=cls.warehouse, location=cls.local,
                source_warehouse=cls.warehouse.code, source_location=cls.local.code,
                source_sku="SAMPLE", source_total_stock=quantity, source_unboxed_inventory=quantity,
                source_locked_inventory=0,
            )
            cls.snapshots.append(snapshot)

    def setUp(self):
        self.client.force_login(self.manager)
        self.page = reverse("warehouse_visualization")
        self.endpoint = reverse("warehouse_location_locks", args=[self.warehouse.pk])

    def post(self, action, code=None, **data):
        if code is not None:
            data["code"] = code
        return self.client.post(self.endpoint, {"action": action, **data})

    def test_lock_unlock_are_idempotent_and_audited(self):
        for _ in range(2):
            self.assertEqual(self.post("lock", self.local.code).json()["codes"], [self.local.code])
        lock = LocationLock.objects.get(location=self.local)
        self.assertEqual(lock.locked_by, self.manager)
        self.assertIsNotNone(lock.locked_at)
        for _ in range(2):
            self.assertEqual(self.post("unlock", self.local.code).json()["codes"], [])
        logs = list(OperationLog.objects.filter(module="INVENTORY").order_by("pk"))
        self.assertEqual([log.operation_type for log in logs], ["LOCATION_LOCK", "LOCATION_UNLOCK"])
        self.assertTrue(all(log.scope.warehouse_links.get().warehouse_id == self.warehouse.pk for log in logs))

    def test_live_lock_persists_across_snapshot_and_filters_without_changing_stock(self):
        self.post("lock", self.local.code)
        for snapshot, quantity in zip(self.snapshots, [0, 2]):
            response = self.client.get(self.page, {"snapshot": snapshot.pk, "status": "locked", "rack": "H105"})
            self.assertContains(response, 'value="locked"')
            self.assertContains(response, "warehouse-location-lock-data")
            self.assertEqual(response.context["location_locks"]["codes"], [self.local.code])
            slot = response.context["payload"]["slots"][self.local.code]
            self.assertEqual(slot["total_quantity"], quantity)
            self.assertEqual(slot["status"], "normal" if quantity else "empty")
        self.post("unlock", self.local.code)
        self.assertEqual(self.client.get(self.page).context["payload"]["slots"][self.local.code]["total_quantity"], 2)

    def test_bulk_unlock_is_warehouse_scoped_and_rejects_stale_confirmation(self):
        LocationLock.objects.create(location=self.foreign)
        stale = self.post("lock", self.local.code).json()["revision"]
        fresh = self.post("lock", self.local_second.code).json()["revision"]
        self.assertEqual(self.post("unlock_all", revision=stale).status_code, 409)
        self.assertEqual(LocationLock.objects.count(), 3)
        response = self.post("unlock_all", revision=fresh, customer="unrelated", snapshot=self.snapshots[0].pk)
        self.assertEqual(response.json()["codes"], [])
        self.assertEqual(list(LocationLock.objects.values_list("location_id", flat=True)), [self.foreign.pk])
        log = OperationLog.objects.get(operation_type="LOCATION_UNLOCK_ALL")
        self.assertEqual(log.before_state["locked_codes"], [self.local.code, self.local_second.code])
        self.assertEqual(log.after_state["locked_codes"], [])

    def test_viewer_cannot_write_and_warehouse_changes_do_not_cross_scope(self):
        self.client.force_login(self.viewer)
        view = self.client.get(self.page)
        self.assertContains(view, "warehouse-location-lock-data")
        self.assertNotContains(view, 'id="warehouse-lock-form"')
        self.assertEqual(self.post("lock", self.local.code).status_code, 403)
        status = self.client.get(self.endpoint)
        self.assertEqual(status.json()["codes"], [])
        self.assertIn("no-store", status["Cache-Control"])
        self.client.force_login(self.manager)
        foreign_endpoint = reverse("warehouse_location_locks", args=[self.other.pk])
        self.assertEqual(self.client.post(foreign_endpoint, {"action": "lock", "code": self.foreign.code}).status_code, 403)
        self.assertEqual(self.client.put(self.endpoint).status_code, 405)
        self.assertFalse(LocationLock.objects.exists())

    def test_csrf_and_invalid_or_nonstorage_locations(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.manager)
        self.assertEqual(strict.post(self.endpoint, {"action": "lock", "code": self.local.code}).status_code, 403)
        strict.get(self.page)
        token = strict.cookies["csrftoken"].value
        response = strict.post(self.endpoint, {"action": "lock", "code": self.local.code}, HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.post("lock", "H105-99-L01").status_code, 404)
        invalid_code = "H107-01-L01"  # Structural pillar, not a storage slot.
        invalid_slot = Location.objects.create(warehouse=self.warehouse, code=invalid_code)
        self.assertEqual(self.post("lock", invalid_slot.code).status_code, 400)
        self.assertFalse(LocationLock.objects.filter(location=invalid_slot).exists())
        self.assertEqual(self.post("unexpected", self.local.code).status_code, 400)
