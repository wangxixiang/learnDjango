import gc
import importlib
import sqlite3
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.db import DatabaseError, connection, transaction
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse
from unittest.mock import patch

from hello.audit_context import _operation_log_write_context
from hello.models import (
    OperationLog, OperationLogScope, OperationLogWarehouse, UserProfile,
    Warehouse, WarehouseCodeReservation, WMSInstallationState,
)
from hello.services.management_audit import ALLOWED_EVENTS, create_management_audit
from hello.services.operation_log import (
    EVENT_SCOPE_MAP, SYSTEM_LOG_VISIBILITY_ALLOWLIST,
    create_operation_log, visible_operation_logs,
)


User = get_user_model()


class OperationLogScopeTests(TestCase):
    def setUp(self):
        self.actor = User.objects.create_user(username="scope-actor", password="ValidPass12345!")
        self.warehouse_a = self.make_warehouse("A")
        self.warehouse_b = self.make_warehouse("B")

    @staticmethod
    def make_warehouse(code):
        return Warehouse.objects.create(
            name=f"Warehouse {code}", code=f"SCOPE-{code}", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Test 1",
        )

    def make_log(self, *, scope_type="WAREHOUSE", warehouses=(), operation_type="TEST_EVENT", module="TEST", object_type="Test", description="scope test"):
        if scope_type == OperationLogScope.ScopeType.UNRESOLVED:
            scope = OperationLogScope.objects.create(scope_type=scope_type)
            scope.sealed = True
            scope.save(update_fields=["sealed"])
            log = OperationLog(
                scope=scope, operation_type=operation_type, module=module,
                object_type=object_type, object_id=1,
                object_code=f"{operation_type}-{OperationLog.objects.count()}",
                description=description, operator=self.actor,
            )
            with _operation_log_write_context():
                log.save(force_insert=True)
            return log
        if scope_type == OperationLogScope.ScopeType.WAREHOUSE and module != "INBOUND":
            operation_type, module, object_type = "USER_WAREHOUSES", "USER", "User"
        warehouse_ids = [warehouse.pk for warehouse in warehouses]
        before_state = {"warehouse_ids": []} if operation_type == "USER_WAREHOUSES" else None
        after_state = {"warehouse_ids": warehouse_ids} if operation_type == "USER_WAREHOUSES" else None
        return create_operation_log(
            operation_type=operation_type, module=module, object_type=object_type,
            object_id=1, object_code=f"{operation_type}-{OperationLog.objects.count()}",
            description=description, operator=self.actor, scope_type=scope_type,
            warehouse_ids=warehouse_ids, before_state=before_state, after_state=after_state,
        )

    def test_scope_and_link_triggers_reject_mutations_and_preserve_rows(self):
        log = self.make_log(warehouses=[self.warehouse_a])
        scope_id = log.scope_id
        link = log.scope.warehouse_links.get()
        operations = (
            ("scope-update", "UPDATE hello_operationlogscope SET scope_type = 'SYSTEM' WHERE id = %s", [scope_id]),
            ("scope-delete", "DELETE FROM hello_operationlogscope WHERE id = %s", [scope_id]),
            ("link-update", "UPDATE hello_operationlogwarehouse SET warehouse_id = %s WHERE id = %s", [self.warehouse_b.pk, link.pk]),
            ("link-delete", "DELETE FROM hello_operationlogwarehouse WHERE id = %s", [link.pk]),
            ("link-append", "INSERT INTO hello_operationlogwarehouse (scope_id, warehouse_id) VALUES (%s, %s)", [scope_id, self.warehouse_b.pk]),
            ("unseal", "UPDATE hello_operationlogscope SET sealed = 0 WHERE id = %s", [scope_id]),
            ("parent-delete", "DELETE FROM hello_operationlog WHERE id = %s", [log.pk]),
        )
        for label, sql, params in operations:
            with self.subTest(operation=label):
                with self.assertRaises(DatabaseError):
                    with transaction.atomic():
                        with connection.cursor() as cursor:
                            cursor.execute(sql, params)
                log.refresh_from_db()
                self.assertEqual(log.scope.scope_type, OperationLogScope.ScopeType.WAREHOUSE)
                self.assertTrue(log.scope.sealed)
                self.assertEqual(list(log.scope.warehouse_links.values_list("warehouse_id", flat=True)), [self.warehouse_a.pk])
                self.assertTrue(OperationLog.objects.filter(pk=log.pk).exists())

    def test_non_warehouse_scopes_cannot_be_sealed_with_links(self):
        scope = OperationLogScope.objects.create(scope_type=OperationLogScope.ScopeType.SYSTEM)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO hello_operationlogwarehouse (scope_id, warehouse_id) VALUES (%s, %s)",
                        [scope.pk, self.warehouse_a.pk],
                    )
        scope.refresh_from_db()
        self.assertFalse(scope.sealed)
        self.assertFalse(scope.warehouse_links.exists())

    def test_parent_requires_a_sealed_scope(self):
        scope = OperationLogScope.objects.create(scope_type=OperationLogScope.ScopeType.UNRESOLVED)
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO hello_operationlog "
                        "(operation_type,module,object_type,object_id,object_code,description,details,before_state,after_state,scope_id,created_at) "
                        "VALUES ('X','X','X',1,'x','x','{}','{}','{}',%s,CURRENT_TIMESTAMP)",
                        [scope.pk],
                    )
        self.assertFalse(OperationLog.objects.exists())

    def test_database_rejects_direct_insertion_of_already_sealed_scope(self):
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO hello_operationlogscope (scope_type, sealed, created_at) "
                        "VALUES ('WAREHOUSE', 1, CURRENT_TIMESTAMP)"
                    )
        self.assertEqual(OperationLogScope.objects.count(), 0)

    def test_operation_log_insert_must_use_the_unified_service(self):
        scope = OperationLogScope.objects.create(scope_type=OperationLogScope.ScopeType.SYSTEM)
        scope.sealed = True
        scope.save(update_fields=["sealed"])
        with self.assertRaises(ValueError):
            OperationLog.objects.create(
                scope=scope, operation_type="USER_CREATE", module="USER", object_type="User",
                object_id=1, object_code="direct", description="direct insert",
            )
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO hello_operationlog "
                        "(operation_type,module,object_type,object_id,object_code,description,details,before_state,after_state,scope_id,created_at) "
                        "VALUES ('USER_CREATE','USER','User',1,'direct','direct','{}','{}','{}',%s,CURRENT_TIMESTAMP)",
                        [scope.pk],
                    )
        self.assertFalse(OperationLog.objects.exists())

    def test_service_rolls_back_scope_links_and_parent_as_one_unit(self):
        with patch.object(OperationLog, "save", side_effect=RuntimeError("simulated log insert failure")):
            with self.assertRaises(RuntimeError):
                self.make_log(warehouses=[self.warehouse_a])
        self.assertEqual(OperationLogScope.objects.count(), 0)
        self.assertEqual(OperationLogWarehouse.objects.count(), 0)
        self.assertEqual(OperationLog.objects.count(), 0)

    def test_sqlite_guards_exist_on_the_expected_tables(self):
        with connection.cursor() as cursor:
            cursor.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger' ORDER BY name")
            rows = {name: (table, sql.lower()) for name, table, sql in cursor.fetchall()}
        expected = {
            "hello_operationlog_no_update": "hello_operationlog",
            "hello_operationlog_no_delete": "hello_operationlog",
            "hello_operationlogscope_validate_seal": "hello_operationlogscope",
            "hello_operationlogscope_validate_insert": "hello_operationlogscope",
            "hello_operationlogscope_no_update": "hello_operationlogscope",
            "hello_operationlogscope_no_delete": "hello_operationlogscope",
            "hello_operationlogwarehouse_no_insert_sealed": "hello_operationlogwarehouse",
            "hello_operationlogwarehouse_no_update_sealed": "hello_operationlogwarehouse",
            "hello_operationlogwarehouse_no_delete_sealed": "hello_operationlogwarehouse",
            "hello_operationlog_require_sealed_scope": "hello_operationlog",
            "hello_operationlog_service_only_insert": "hello_operationlog",
        }
        for name, table in expected.items():
            with self.subTest(trigger=name):
                self.assertIn(name, rows)
                self.assertEqual(rows[name][0], table)
                self.assertIn("raise(abort", rows[name][1])

    def test_system_and_multiwarehouse_visibility_use_current_grants(self):
        system_admin = User.objects.create_user(username="scope-admin", password="ValidPass12345!")
        profile = system_admin.wms_profile
        profile.user_type = UserProfile.UserType.SYSTEM_ADMIN
        profile.last_warehouse = self.warehouse_a
        profile.save(update_fields=["user_type", "last_warehouse"])
        profile.warehouses.add(self.warehouse_a)

        allowed_system = self.make_log(
            scope_type="SYSTEM", operation_type="USER_CREATE", module="USER", object_type="User"
        )
        private_system = self.make_log(
            scope_type="SYSTEM", operation_type="USER_PROFILE_UPDATE", module="USER", object_type="User"
        )
        single_warehouse = self.make_log(warehouses=[self.warehouse_a])
        multi_warehouse = self.make_log(warehouses=[self.warehouse_a, self.warehouse_b])
        unresolved = self.make_log(scope_type="UNRESOLVED")

        visible_ids = set(visible_operation_logs(system_admin).values_list("pk", flat=True))
        self.assertIn(allowed_system.pk, visible_ids)
        self.assertIn(single_warehouse.pk, visible_ids)
        self.assertNotIn(private_system.pk, visible_ids)
        self.assertNotIn(multi_warehouse.pk, visible_ids)
        self.assertNotIn(unresolved.pk, visible_ids)

        profile.warehouses.add(self.warehouse_b)
        visible_ids = set(visible_operation_logs(system_admin).values_list("pk", flat=True))
        self.assertIn(multi_warehouse.pk, visible_ids)
        profile.warehouses.remove(self.warehouse_b)
        visible_ids = set(visible_operation_logs(system_admin).values_list("pk", flat=True))
        self.assertNotIn(multi_warehouse.pk, visible_ids)

    def test_inactive_authorized_warehouse_history_remains_visible(self):
        admin = User.objects.create_user(username="inactive-scope-admin", password="ValidPass12345!")
        profile = admin.wms_profile
        profile.user_type = UserProfile.UserType.SYSTEM_ADMIN
        profile.warehouses.add(self.warehouse_a)
        profile.save(update_fields=["user_type"])
        log = self.make_log(warehouses=[self.warehouse_a])
        self.warehouse_a.is_active = False
        self.warehouse_a.save(update_fields=["is_active"])
        self.assertTrue(visible_operation_logs(admin).filter(pk=log.pk).exists())

    def test_super_admin_can_see_all_scope_types(self):
        WMSInstallationState.objects.update_or_create(singleton=1, defaults={"initialized": True})
        super_admin = User.objects.create_user(username="canonical-scope-root", password="ValidPass12345!", is_staff=True, is_superuser=True)
        super_admin.wms_profile.user_type = UserProfile.UserType.SUPER_ADMIN
        super_admin.wms_profile.save(update_fields=["user_type"])
        logs = [
            self.make_log(scope_type="SYSTEM", operation_type="USER_CREATE", module="USER", object_type="User"),
            self.make_log(scope_type="UNRESOLVED"),
            self.make_log(warehouses=[self.warehouse_a, self.warehouse_b]),
        ]
        visible_ids = set(visible_operation_logs(super_admin).values_list("pk", flat=True))
        self.assertTrue({log.pk for log in logs}.issubset(visible_ids))

    def test_log_list_applies_scope_before_filters_and_pagination(self):
        WMSInstallationState.objects.update_or_create(singleton=1, defaults={"initialized": True})
        admin = User.objects.create_user(username="scope-list-admin", password="ValidPass12345!")
        profile = admin.wms_profile
        profile.user_type = UserProfile.UserType.SYSTEM_ADMIN
        profile.last_warehouse = self.warehouse_a
        profile.save(update_fields=["user_type", "last_warehouse"])
        profile.warehouses.add(self.warehouse_a)
        self.make_log(
            scope_type="SYSTEM", operation_type="USER_CREATE", module="USER", object_type="User",
            description="VISIBLE_SYSTEM_MARKER",
        )
        self.make_log(
            scope_type="SYSTEM", operation_type="USER_PROFILE_UPDATE", module="USER", object_type="User",
            description="HIDDEN_PROFILE_MARKER",
        )
        self.make_log(warehouses=[self.warehouse_b], description="HIDDEN_WAREHOUSE_MARKER")
        self.make_log(scope_type="UNRESOLVED", description="HIDDEN_UNRESOLVED_MARKER")

        client = Client()
        client.force_login(admin)
        response = client.get(reverse("operation_log_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "VISIBLE_SYSTEM_MARKER")
        self.assertNotContains(response, "HIDDEN_PROFILE_MARKER")
        self.assertNotContains(response, "HIDDEN_WAREHOUSE_MARKER")
        self.assertNotContains(response, "HIDDEN_UNRESOLVED_MARKER")
        self.assertEqual(response.context["paginator"].count, 1)

    def test_historical_classifier_requires_reliable_warehouse_evidence(self):
        migration = importlib.import_module("hello.migrations.0012_operationlog_warehouse_scope")
        WarehouseCodeReservation.objects.create(warehouse=self.warehouse_a, code="OLD-SCOPE-A")
        user_grant_log = SimpleNamespace(
            module="USER", operation_type="USER_WAREHOUSES", object_type="User", object_id=7,
            before_state={"warehouses": ["OLD-SCOPE-A"]}, after_state={"warehouses": ["SCOPE-B"]},
        )
        scope_type, ids = migration.classify_log(user_grant_log, Warehouse, WarehouseCodeReservation, "default")
        self.assertEqual(scope_type, "UNRESOLVED")  # The second historical code has no reservation proof.
        WarehouseCodeReservation.objects.create(warehouse=self.warehouse_b, code="SCOPE-B")
        scope_type, ids = migration.classify_log(user_grant_log, Warehouse, WarehouseCodeReservation, "default")
        self.assertEqual(scope_type, "WAREHOUSE")
        self.assertEqual(ids, {self.warehouse_a.pk, self.warehouse_b.pk})

        old_receive = SimpleNamespace(
            module="INBOUND", operation_type="INBOUND_RECEIVE", object_type="InboundOrder",
            before_state={}, after_state={"warehouse_id": self.warehouse_a.pk},
        )
        self.assertEqual(
            migration.classify_log(old_receive, Warehouse, WarehouseCodeReservation, "default"),
            ("UNRESOLVED", set()),
        )

    def test_log_service_requires_an_explicit_classified_scope(self):
        required = {
            "operation_type": "USER_PROFILE_UPDATE", "module": "USER", "object_type": "User",
            "object_id": self.actor.pk, "object_code": self.actor.username,
            "description": "scope policy test",
        }
        with self.assertRaises(TypeError):
            create_operation_log(**required)

        with self.assertRaises(ValueError):
            create_operation_log(
                operation_type="INBOUND_RECEIVE", module="INBOUND", object_type="InboundOrder",
                object_id=1, object_code="IN-1", description="missing warehouse",
                scope_type="WAREHOUSE",
            )
        with self.assertRaises(ValueError):
            create_operation_log(
                operation_type="UNREGISTERED", module="USER", object_type="User",
                object_id=self.actor.pk, object_code=self.actor.username, description="unknown",
                scope_type="SYSTEM",
            )
        with self.assertRaises(ValueError):
            create_operation_log(
                operation_type="USER_PROFILE_UPDATE", module="USER", object_type="User",
                object_id=self.actor.pk, object_code=self.actor.username, description="unresolved",
                scope_type="UNRESOLVED",
            )

        warehouse_log = create_operation_log(
            operation_type="INBOUND_RECEIVE", module="INBOUND", object_type="InboundOrder",
            object_id=1, object_code="IN-1", description="warehouse event",
            before_state={"warehouse_id": self.warehouse_a.pk},
            after_state={"warehouse_id": self.warehouse_a.pk},
            scope_type="WAREHOUSE", warehouse_ids=[self.warehouse_a.pk],
        )
        system_log = create_operation_log(**required, scope_type="SYSTEM")
        self.assertEqual(warehouse_log.scope.scope_type, OperationLogScope.ScopeType.WAREHOUSE)
        self.assertEqual(system_log.scope.scope_type, OperationLogScope.ScopeType.SYSTEM)

    def test_management_audit_classifies_every_registered_event_exactly(self):
        mapped_management_events = {
            event: scope for event, scope in EVENT_SCOPE_MAP.items()
            if event[1] in ALLOWED_EVENTS
        }
        self.assertEqual({event[1] for event in mapped_management_events}, ALLOWED_EVENTS)
        for (module, operation_type, object_type), scope_type in mapped_management_events.items():
            with self.subTest(event=operation_type):
                object_id = self.warehouse_a.pk if module == "WAREHOUSE" else self.actor.pk
                before, after, warehouse_ids = {}, {}, ()
                if operation_type == "USER_WAREHOUSES":
                    before = {"warehouse_ids": []}
                    after = {"warehouse_ids": [self.warehouse_a.pk]}
                    warehouse_ids = [self.warehouse_a.pk]
                log = create_management_audit(
                    operation_type=operation_type, module=module, object_type=object_type,
                    object_id=object_id, object_code=f"event-{operation_type}",
                    description="event mapping test", operator=self.actor,
                    before=before, after=after, warehouse_ids=warehouse_ids,
                )
                self.assertEqual(log.scope.scope_type, scope_type)
                expected_links = {self.warehouse_a.pk} if scope_type == OperationLogScope.ScopeType.WAREHOUSE else set()
                self.assertEqual(set(log.scope.warehouse_links.values_list("warehouse_id", flat=True)), expected_links)

        self.assertIn(("USER", "USER_PROFILE_UPDATE", "User"), EVENT_SCOPE_MAP)
        self.assertNotIn(("USER", "USER_PROFILE_UPDATE", "User"), SYSTEM_LOG_VISIBILITY_ALLOWLIST)

    def test_management_audit_rejects_unknown_or_mismatched_event_tuples(self):
        args = {
            "operation_type": "USER_CREATE", "module": "ROLE", "object_type": "User",
            "object_id": self.actor.pk, "object_code": self.actor.username,
            "description": "mismatched", "operator": self.actor,
        }
        with self.assertRaises(ValueError):
            create_management_audit(**args)


class OperationLogConnectionLifecycleTests(TransactionTestCase):
    def setUp(self):
        self.addCleanup(self.drop_operation_log_guards_for_test_teardown)
        self.user = User.objects.create_user(username="connection-guard-user", password="ValidPass12345!")
        self.warehouse = Warehouse.objects.create(
            name="Connection Test", code="CONNECTION-1", warehouse_type="OWNED",
            country="DE", postal_code="10115", city="Berlin", street_address="Test 1",
        )

    @staticmethod
    def drop_operation_log_guards_for_test_teardown():
        # Django's TransactionTestCase flush deletes rows. Drop guards only from
        # this disposable test database after all assertions have completed.
        with connection.cursor() as cursor:
            for name in (
                "hello_operationlog_no_update", "hello_operationlog_no_delete",
                "hello_operationlog_service_only_insert", "hello_operationlog_require_sealed_scope",
                "hello_operationlogscope_validate_seal", "hello_operationlogscope_validate_insert",
                "hello_operationlogscope_no_update", "hello_operationlogscope_no_delete",
                "hello_operationlogwarehouse_no_insert_sealed",
                "hello_operationlogwarehouse_no_update_sealed",
                "hello_operationlogwarehouse_no_delete_sealed",
            ):
                cursor.execute(f'DROP TRIGGER IF EXISTS "{name}"')

    def test_sqlite_guard_survives_gc_connection_reopen_and_audit_rollback(self):
        database_name = connection.settings_dict["NAME"]
        self.assertTrue(database_name.startswith("file:"), "This test must run against Django's memory SQLite test DB")
        keeper = sqlite3.connect(database_name, uri=True)
        self.addCleanup(keeper.close)

        with connection.cursor() as cursor:
            cursor.execute("SELECT wms_operation_log_write_allowed()")
            self.assertEqual(cursor.fetchone()[0], 0)
        connection.close()
        gc.collect()
        connection.ensure_connection()

        with connection.cursor() as cursor:
            cursor.execute("SELECT wms_operation_log_write_allowed()")
            self.assertEqual(cursor.fetchone()[0], 0)
            cursor.execute(
                "SELECT name FROM sqlite_master WHERE type='trigger' "
                "AND name='hello_operationlog_service_only_insert'"
            )
            self.assertIsNotNone(cursor.fetchone())

        log = create_operation_log(
            operation_type="USER_PROFILE_UPDATE", module="USER", object_type="User",
            object_id=self.user.pk, object_code=self.user.username, description="after reconnect",
            scope_type="SYSTEM",
        )
        self.assertTrue(OperationLog.objects.filter(pk=log.pk).exists())

        scope = OperationLogScope.objects.create(scope_type=OperationLogScope.ScopeType.SYSTEM)
        scope.sealed = True
        scope.save(update_fields=["sealed"])
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute(
                        "INSERT INTO hello_operationlog "
                        "(operation_type,module,object_type,object_id,object_code,description,details,before_state,after_state,scope_id,created_at) "
                        "VALUES ('USER_PROFILE_UPDATE','USER','User',1,'direct','direct','{}','{}','{}',%s,CURRENT_TIMESTAMP)",
                        [scope.pk],
                    )

        original_name = self.warehouse.name
        with patch(
            "hello.services.management_audit.create_operation_log",
            side_effect=RuntimeError("audit unavailable after connection reopen"),
        ):
            with self.assertRaises(RuntimeError):
                with transaction.atomic():
                    Warehouse.objects.filter(pk=self.warehouse.pk).update(name="must roll back")
                    create_management_audit(
                        operation_type="WAREHOUSE_UPDATE", module="WAREHOUSE", object_type="Warehouse",
                        object_id=self.warehouse.pk, object_code=self.warehouse.code,
                        description="rollback probe", operator=self.user,
                    )
        self.warehouse.refresh_from_db()
        self.assertEqual(self.warehouse.name, original_name)
