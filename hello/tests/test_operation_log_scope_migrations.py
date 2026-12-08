import importlib
from unittest.mock import patch
from uuid import uuid4

from django.conf import settings
from django.db import DatabaseError, connections, transaction
from django.db.backends.sqlite3.base import DatabaseWrapper
from django.db.migrations.executor import MigrationExecutor
from django.test import SimpleTestCase


MIGRATION_0011 = ("hello", "0011_restore_operationlog_guards")
MIGRATION_0012 = ("hello", "0012_operationlog_warehouse_scope")


class OperationLogScopeMigrationTests(SimpleTestCase):
    """Exercise the real upgrade on a separate, in-memory SQLite connection."""

    databases = {"default"}

    def open_memory_database(self):
        alias = "default"
        original_db = connections[alias]
        config = dict(original_db.settings_dict)
        original_options = dict(config.get("OPTIONS", {}))
        original_db.close()
        self.assertTrue(
            config["NAME"] == ":memory:" or "mode=memory" in str(config["NAME"]),
            f"Expected an in-memory Django test database, got {config['NAME']!r}",
        )
        config["NAME"] = f"file:m2scope_{uuid4().hex}?mode=memory&cache=shared"
        config["OPTIONS"] = {**original_options, "uri": True}
        db = DatabaseWrapper(config, alias)
        connections._connections.default = db
        db.ensure_connection()
        with db.cursor() as cursor:
            cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='django_migrations'")
            self.assertIsNone(cursor.fetchone(), "Migration test database must start empty")
        self.addCleanup(self.close_memory_database, db, original_db)
        return alias, db

    @staticmethod
    def close_memory_database(db, original_db):
        db.close()
        connections._connections.default = original_db

    def migrate_to_0011(self, alias, db):
        executor = MigrationExecutor(db)
        executor.migrate([MIGRATION_0011])
        return executor, executor.loader.project_state([MIGRATION_0011]).apps

    @staticmethod
    def seed_legacy_rows(apps, alias):
        Warehouse = apps.get_model("hello", "Warehouse")
        Reservation = apps.get_model("hello", "WarehouseCodeReservation")
        OperationLog = apps.get_model("hello", "OperationLog")

        warehouse_a = Warehouse.objects.using(alias).create(
            name="Legacy A", code="LEGACY-A", warehouse_type="OWNED", country="DE",
            postal_code="10115", city="Berlin", street_address="A 1",
        )
        warehouse_b = Warehouse.objects.using(alias).create(
            name="Legacy B", code="LEGACY-B", warehouse_type="OWNED", country="DE",
            postal_code="10115", city="Berlin", street_address="B 1",
        )
        Reservation.objects.using(alias).create(warehouse=warehouse_a, code="OLD-A", is_current=False)
        Reservation.objects.using(alias).create(warehouse=warehouse_b, code="OLD-B", is_current=True)

        rows = [
            dict(module="WAREHOUSE", operation_type="WAREHOUSE_CODE", object_type="Warehouse",
                 object_id=warehouse_a.pk, object_code="LEGACY-A", description="warehouse code",
                 before_state={"code": "OLD-A"}, after_state={"code": "LEGACY-A"}),
            dict(module="INBOUND", operation_type="INBOUND_RECEIVE", object_type="InboundOrder",
                 object_id=31, object_code="IN-31", description="receipt",
                 before_state={"warehouse_id": warehouse_a.pk}, after_state={"warehouse_id": warehouse_a.pk}),
            dict(module="USER", operation_type="USER_WAREHOUSES", object_type="User",
                 object_id=41, object_code="worker", description="grant change",
                 before_state={"warehouses": ["OLD-A"]}, after_state={"warehouses": ["OLD-B"]}),
            dict(module="ROLE", operation_type="ROLE_CREATE", object_type="WMSRole",
                 object_id=51, object_code="Picker", description="role created",
                 before_state={}, after_state={"name": "Picker"}),
            dict(module="LEGACY", operation_type="UNKNOWN_EVENT", object_type="Unknown",
                 object_id=61, object_code="unknown", description="unknown event",
                 before_state={"secret": "preserve"}, after_state={"state": "unknown"}),
            dict(module="INBOUND", operation_type="INBOUND_RECEIVE", object_type="InboundOrder",
                 object_id=71, object_code="IN-71", description="legacy incomplete receipt",
                 before_state={}, after_state={"warehouse_id": warehouse_a.pk}),
            dict(module="USER", operation_type="USER_WAREHOUSES", object_type="User",
                 object_id=81, object_code="unmapped-worker", description="unmapped grant change",
                 before_state={"warehouses": ["MISSING-CODE"]}, after_state={"warehouses": []}),
        ]
        created = []
        for row in rows:
            created.append(OperationLog.objects.using(alias).create(
                **row, details={"record": len(created)}, operator=None,
            ))
        return warehouse_a.pk, warehouse_b.pk, created

    @staticmethod
    def legacy_snapshot(logs):
        return {
            row.pk: (
                row.module, row.operation_type, row.object_type, row.object_id,
                row.object_code, row.description, row.details,
                row.before_state, row.after_state, row.operator_id,
            )
            for row in logs
        }

    def test_0011_to_0012_backfills_rows_scopes_links_and_all_guards(self):
        alias, db = self.open_memory_database()
        _, old_apps = self.migrate_to_0011(alias, db)
        warehouse_a_id, warehouse_b_id, old_logs = self.seed_legacy_rows(old_apps, alias)
        before = self.legacy_snapshot(old_logs)
        count_before = len(old_logs)

        executor = MigrationExecutor(db)
        executor.migrate([MIGRATION_0012])
        new_apps = executor.loader.project_state([MIGRATION_0012]).apps
        OperationLog = new_apps.get_model("hello", "OperationLog")
        Scope = new_apps.get_model("hello", "OperationLogScope")
        Link = new_apps.get_model("hello", "OperationLogWarehouse")
        logs = list(OperationLog.objects.using(alias).order_by("pk"))
        scopes = list(Scope.objects.using(alias).order_by("pk"))

        self.assertEqual(len(logs), count_before)
        self.assertEqual(len(scopes), count_before)
        self.assertEqual(len({log.scope_id for log in logs}), count_before)
        self.assertEqual(len({scope.pk for scope in scopes}), count_before)
        self.assertTrue(all(scope.sealed for scope in scopes))

        scope_by_log = {log.pk: log.scope for log in logs}
        self.assertEqual(scope_by_log[old_logs[0].pk].scope_type, "WAREHOUSE")
        self.assertEqual(scope_by_log[old_logs[1].pk].scope_type, "WAREHOUSE")
        self.assertEqual(scope_by_log[old_logs[2].pk].scope_type, "WAREHOUSE")
        self.assertEqual(scope_by_log[old_logs[3].pk].scope_type, "SYSTEM")
        self.assertEqual(scope_by_log[old_logs[4].pk].scope_type, "UNRESOLVED")
        self.assertEqual(scope_by_log[old_logs[5].pk].scope_type, "UNRESOLVED")
        self.assertEqual(scope_by_log[old_logs[6].pk].scope_type, "UNRESOLVED")
        self.assertEqual(
            set(Link.objects.using(alias).filter(scope_id=scope_by_log[old_logs[2].pk].pk).values_list("warehouse_id", flat=True)),
            {warehouse_a_id, warehouse_b_id},
        )
        for index in (3, 4, 5, 6):
            self.assertFalse(Link.objects.using(alias).filter(scope_id=scope_by_log[old_logs[index].pk].pk).exists())

        after = self.legacy_snapshot(logs)
        self.assertEqual(after, before)
        with db.cursor() as cursor:
            cursor.execute("SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger' ORDER BY name")
            trigger_rows = {name: (table, sql) for name, table, sql in cursor.fetchall()}
        migration = importlib.import_module("hello.migrations.0012_operationlog_warehouse_scope")
        self.assertTrue(set(migration.TRIGGERS).issubset(trigger_rows))
        expected_tables = {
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
        for name in migration.TRIGGERS:
            with self.subTest(trigger=name):
                self.assertEqual(trigger_rows[name][0], expected_tables[name])
                self.assertIn("raise(abort", trigger_rows[name][1].lower())

        # Both ORM updates/deletes and raw SQL remain blocked after the table rebuild.
        for operation in ("orm-update", "orm-delete", "raw-update", "raw-delete"):
            with self.subTest(operation=operation):
                with self.assertRaises(DatabaseError):
                    with transaction.atomic(using=alias):
                        if operation == "orm-update":
                            OperationLog.objects.using(alias).filter(pk=logs[0].pk).update(description="changed")
                        elif operation == "orm-delete":
                            OperationLog.objects.using(alias).filter(pk=logs[0].pk).delete()
                        else:
                            sql = "UPDATE hello_operationlog SET description='changed' WHERE id=%s" if operation == "raw-update" else "DELETE FROM hello_operationlog WHERE id=%s"
                            with db.cursor() as cursor:
                                cursor.execute(sql, [logs[0].pk])
                current = OperationLog.objects.using(alias).get(pk=logs[0].pk)
                self.assertEqual(current.description, before[logs[0].pk][5])

    def test_unrecognized_operationlog_trigger_blocks_migration_before_schema_change(self):
        alias, db = self.open_memory_database()
        _, old_apps = self.migrate_to_0011(alias, db)
        self.seed_legacy_rows(old_apps, alias)
        with db.cursor() as cursor:
            cursor.execute(
                "CREATE TRIGGER external_operationlog_guard BEFORE UPDATE ON hello_operationlog "
                "BEGIN SELECT RAISE(ABORT, 'external guard'); END"
            )
        executor = MigrationExecutor(db)
        with self.assertRaisesRegex(RuntimeError, "unrecognized SQLite trigger"):
            executor.migrate([MIGRATION_0012])
        with db.cursor() as cursor:
            cursor.execute("PRAGMA table_info(hello_operationlog)")
            columns = {row[1] for row in cursor.fetchall()}
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='hello_operationlogscope'")
            scope_table = cursor.fetchone()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name='external_operationlog_guard'")
            external_trigger = cursor.fetchone()
        self.assertNotIn("scope_id", columns)
        self.assertIsNone(scope_table)
        self.assertIsNotNone(external_trigger)

    def test_failure_after_partial_backfill_rolls_back_schema_and_data(self):
        alias, db = self.open_memory_database()
        _, old_apps = self.migrate_to_0011(alias, db)
        _, _, old_logs = self.seed_legacy_rows(old_apps, alias)
        migration_module = importlib.import_module("hello.migrations.0012_operationlog_warehouse_scope")
        original_classify = migration_module.classify_log
        calls = {"count": 0}

        def fail_on_second_row(*args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 2:
                raise RuntimeError("injected failure during scope backfill")
            return original_classify(*args, **kwargs)

        executor = MigrationExecutor(db)
        with patch.object(migration_module, "classify_log", side_effect=fail_on_second_row):
            with self.assertRaisesRegex(RuntimeError, "injected failure"):
                executor.migrate([MIGRATION_0012])

        with db.cursor() as cursor:
            cursor.execute("PRAGMA table_info(hello_operationlog)")
            columns = {row[1] for row in cursor.fetchall()}
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='hello_operationlogscope'")
            scope_table = cursor.fetchone()
            cursor.execute("SELECT COUNT(*) FROM hello_operationlog")
            count_after = cursor.fetchone()[0]
            cursor.execute("SELECT name FROM sqlite_master WHERE type='trigger' AND name='hello_operationlog_no_update'")
            update_guard = cursor.fetchone()
        self.assertNotIn("scope_id", columns)
        self.assertIsNone(scope_table)
        self.assertEqual(count_after, len(old_logs))
        self.assertIsNotNone(update_guard)
