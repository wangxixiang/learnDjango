import json
import re

from django.conf import settings
from django.db import migrations, models
from django.db.migrations.exceptions import IrreversibleError
import django.db.models.deletion


SYSTEM_EVENTS = {
    ("USER", "USER_CREATE", "User"),
    ("USER", "USER_UPDATE", "User"),
    ("USER", "USER_PROFILE_UPDATE", "User"),
    ("USER", "USER_ACCOUNT_UPDATE", "User"),
    ("USER", "USER_STATUS", "User"),
    ("USER", "USER_LOCK", "User"),
    ("USER", "USER_UNLOCK", "User"),
    ("USER", "USER_PASSWORD_RESET", "User"),
    ("USER", "USER_ROLES", "User"),
    ("ROLE", "ROLE_CREATE", "WMSRole"),
    ("ROLE", "ROLE_UPDATE", "WMSRole"),
    ("ROLE", "ROLE_STATUS", "WMSRole"),
    ("ROLE", "ROLE_PERMISSIONS", "WMSRole"),
    ("USER", "SUPER_ADMIN_PASSWORD_CHANGE", "User"),
}

TRIGGERS = {
    "hello_operationlog_no_update": (
        "CREATE TRIGGER hello_operationlog_no_update BEFORE UPDATE ON hello_operationlog "
        "BEGIN SELECT RAISE(ABORT, 'OperationLog is append-only'); END"
    ),
    "hello_operationlog_no_delete": (
        "CREATE TRIGGER hello_operationlog_no_delete BEFORE DELETE ON hello_operationlog "
        "BEGIN SELECT RAISE(ABORT, 'OperationLog is append-only'); END"
    ),
    "hello_operationlogscope_validate_seal": (
        "CREATE TRIGGER hello_operationlogscope_validate_seal "
        "BEFORE UPDATE OF sealed ON hello_operationlogscope "
        "WHEN OLD.sealed = 0 AND NEW.sealed = 1 BEGIN "
        "SELECT CASE WHEN NEW.scope_type = 'WAREHOUSE' AND NOT EXISTS "
        "(SELECT 1 FROM hello_operationlogwarehouse WHERE scope_id = NEW.id) "
        "THEN RAISE(ABORT, 'WAREHOUSE scope requires a warehouse') END; "
        "SELECT CASE WHEN NEW.scope_type IN ('SYSTEM','UNRESOLVED') AND EXISTS "
        "(SELECT 1 FROM hello_operationlogwarehouse WHERE scope_id = NEW.id) "
        "THEN RAISE(ABORT, 'non-warehouse scope cannot have warehouses') END; "
        "SELECT CASE WHEN NEW.scope_type NOT IN ('WAREHOUSE','SYSTEM','UNRESOLVED') "
        "THEN RAISE(ABORT, 'invalid operation log scope') END; END"
    ),
    "hello_operationlogscope_validate_insert": (
        "CREATE TRIGGER hello_operationlogscope_validate_insert "
        "BEFORE INSERT ON hello_operationlogscope "
        "WHEN NEW.sealed != 0 OR NEW.scope_type NOT IN ('WAREHOUSE','SYSTEM','UNRESOLVED') "
        "BEGIN SELECT RAISE(ABORT, 'scope must start unsealed with a valid type'); END"
    ),
    "hello_operationlogscope_no_update": (
        "CREATE TRIGGER hello_operationlogscope_no_update BEFORE UPDATE ON hello_operationlogscope "
        "WHEN OLD.sealed = 1 BEGIN SELECT RAISE(ABORT, 'sealed scope is immutable'); END"
    ),
    "hello_operationlogscope_no_delete": (
        "CREATE TRIGGER hello_operationlogscope_no_delete BEFORE DELETE ON hello_operationlogscope "
        "WHEN OLD.sealed = 1 OR EXISTS "
        "(SELECT 1 FROM hello_operationlog WHERE scope_id = OLD.id) "
        "BEGIN SELECT RAISE(ABORT, 'referenced scope is immutable'); END"
    ),
    "hello_operationlogwarehouse_no_insert_sealed": (
        "CREATE TRIGGER hello_operationlogwarehouse_no_insert_sealed "
        "BEFORE INSERT ON hello_operationlogwarehouse "
        "WHEN (SELECT sealed FROM hello_operationlogscope WHERE id = NEW.scope_id) = 1 "
        "OR (SELECT scope_type FROM hello_operationlogscope WHERE id = NEW.scope_id) != 'WAREHOUSE' "
        "BEGIN SELECT RAISE(ABORT, 'scope cannot gain this warehouse'); END"
    ),
    "hello_operationlogwarehouse_no_update_sealed": (
        "CREATE TRIGGER hello_operationlogwarehouse_no_update_sealed "
        "BEFORE UPDATE ON hello_operationlogwarehouse "
        "WHEN (SELECT sealed FROM hello_operationlogscope WHERE id = OLD.scope_id) = 1 "
        "OR (SELECT sealed FROM hello_operationlogscope WHERE id = NEW.scope_id) = 1 "
        "OR (SELECT scope_type FROM hello_operationlogscope WHERE id = NEW.scope_id) != 'WAREHOUSE' "
        "BEGIN SELECT RAISE(ABORT, 'sealed scope warehouse links are immutable'); END"
    ),
    "hello_operationlogwarehouse_no_delete_sealed": (
        "CREATE TRIGGER hello_operationlogwarehouse_no_delete_sealed "
        "BEFORE DELETE ON hello_operationlogwarehouse "
        "WHEN (SELECT sealed FROM hello_operationlogscope WHERE id = OLD.scope_id) = 1 "
        "BEGIN SELECT RAISE(ABORT, 'sealed scope warehouse links are immutable'); END"
    ),
    "hello_operationlog_require_sealed_scope": (
        "CREATE TRIGGER hello_operationlog_require_sealed_scope "
        "BEFORE INSERT ON hello_operationlog WHEN NOT EXISTS "
        "(SELECT 1 FROM hello_operationlogscope WHERE id = NEW.scope_id AND sealed = 1) "
        "OR (SELECT scope_type FROM hello_operationlogscope WHERE id = NEW.scope_id) = 'WAREHOUSE' "
        "AND NOT EXISTS (SELECT 1 FROM hello_operationlogwarehouse WHERE scope_id = NEW.scope_id) "
        "OR (SELECT scope_type FROM hello_operationlogscope WHERE id = NEW.scope_id) IN ('SYSTEM','UNRESOLVED') "
        "AND EXISTS (SELECT 1 FROM hello_operationlogwarehouse WHERE scope_id = NEW.scope_id) "
        "BEGIN SELECT RAISE(ABORT, 'operation log requires a sealed scope'); END"
    ),
    "hello_operationlog_service_only_insert": (
        "CREATE TRIGGER hello_operationlog_service_only_insert BEFORE INSERT ON hello_operationlog "
        "WHEN wms_operation_log_write_allowed() != 1 "
        "BEGIN SELECT RAISE(ABORT, 'create operation logs through the audit service'); END"
    ),
}

LEGACY_OPERATIONLOG_TRIGGERS = {
    "hello_operationlog_no_update": (
        "CREATE TRIGGER hello_operationlog_no_update BEFORE UPDATE ON hello_operationlog "
        "BEGIN SELECT RAISE(ABORT, 'operationlog is append-only'); END"
    ),
    "hello_operationlog_no_delete": (
        "CREATE TRIGGER hello_operationlog_no_delete BEFORE DELETE ON hello_operationlog "
        "BEGIN SELECT RAISE(ABORT, 'operationlog is append-only'); END"
    ),
}


def _normalize(sql):
    return re.sub(r"\s+", " ", re.sub(r'["`\[\]]', "", sql or "")).strip().rstrip(";").casefold()


def suspend_operationlog_guards(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "sqlite":
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type='trigger' AND tbl_name='hello_operationlog' ORDER BY name"
        )
        rows = cursor.fetchall()
    known_names = set(LEGACY_OPERATIONLOG_TRIGGERS)
    unknown = [(name, table, sql) for name, table, sql in rows if name not in known_names]
    if unknown:
        details = "; ".join(f"{name} on {table}: {sql}" for name, table, sql in unknown)
        raise RuntimeError(
            "OperationLog table rebuild may discard unrecognized SQLite trigger(s); "
            f"review and preserve them before migration: {details}"
        )
    found = {name: (table, sql) for name, table, sql in rows}
    for name, (table, sql) in found.items():
        if table != "hello_operationlog" or _normalize(sql) != _normalize(LEGACY_OPERATIONLOG_TRIGGERS[name]):
            raise RuntimeError(
                f"Refusing to alter OperationLog with unexpected SQLite trigger {name!r}: {sql!r}"
            )
    for name in LEGACY_OPERATIONLOG_TRIGGERS:
        schema_editor.execute(f'DROP TRIGGER IF EXISTS "{name}"')


def _ids_for_codes(Reservation, codes, database):
    if not isinstance(codes, (list, tuple)):
        return None
    result = set()
    for code in codes:
        rows = list(Reservation.objects.using(database).filter(code=str(code)).values_list("warehouse_id", flat=True)[:2])
        if len(rows) != 1:
            return None
        result.add(rows[0])
    return result


def classify_log(log, Warehouse, Reservation, database):
    if log.module == "WAREHOUSE" and log.object_type == "Warehouse":
        if Warehouse.objects.using(database).filter(pk=log.object_id).exists():
            return "WAREHOUSE", {log.object_id}
        return "UNRESOLVED", set()

    if log.module == "INBOUND" and log.operation_type == "INBOUND_RECEIVE" and log.object_type == "InboundOrder":
        before = log.before_state if isinstance(log.before_state, dict) else {}
        after = log.after_state if isinstance(log.after_state, dict) else {}
        before_id, after_id = before.get("warehouse_id"), after.get("warehouse_id")
        if before_id and after_id and str(before_id) == str(after_id):
            try:
                warehouse_id = int(before_id)
            except (TypeError, ValueError):
                warehouse_id = None
            if warehouse_id and Warehouse.objects.using(database).filter(pk=warehouse_id).exists():
                return "WAREHOUSE", {warehouse_id}
        return "UNRESOLVED", set()

    if log.module == "USER" and log.operation_type in {"USER_CREATE", "USER_UPDATE", "USER_WAREHOUSES"}:
        before = log.before_state if isinstance(log.before_state, dict) else {}
        after = log.after_state if isinstance(log.after_state, dict) else {}
        before_codes = before.get("warehouses", [])
        after_codes = after.get("warehouses", [])
        if log.operation_type == "USER_WAREHOUSES":
            before_codes = before.get("warehouses", before.get("warehouse_codes", []))
            after_codes = after.get("warehouses", after.get("warehouse_codes", []))
        if before_codes or after_codes:
            before_ids = _ids_for_codes(Reservation, before_codes, database)
            after_ids = _ids_for_codes(Reservation, after_codes, database)
            if before_ids is not None and after_ids is not None and before_ids | after_ids:
                return "WAREHOUSE", before_ids | after_ids
            return "UNRESOLVED", set()
        if log.operation_type == "USER_WAREHOUSES":
            return "UNRESOLVED", set()

    if (log.module, log.operation_type, log.object_type) in SYSTEM_EVENTS:
        return "SYSTEM", set()
    return "UNRESOLVED", set()


def backfill_operation_log_scopes(apps, schema_editor):
    OperationLog = apps.get_model("hello", "OperationLog")
    Scope = apps.get_model("hello", "OperationLogScope")
    Link = apps.get_model("hello", "OperationLogWarehouse")
    Warehouse = apps.get_model("hello", "Warehouse")
    Reservation = apps.get_model("hello", "WarehouseCodeReservation")
    database = schema_editor.connection.alias

    for log in OperationLog.objects.using(database).order_by("pk").iterator():
        scope_type, warehouse_ids = classify_log(log, Warehouse, Reservation, database)
        scope = Scope.objects.using(database).create(scope_type=scope_type, sealed=False)
        if scope_type == "WAREHOUSE":
            Link.objects.using(database).bulk_create([
                Link(scope_id=scope.pk, warehouse_id=warehouse_id) for warehouse_id in sorted(warehouse_ids)
            ])
        Scope.objects.using(database).filter(pk=scope.pk).update(sealed=True)
        OperationLog.objects.using(database).filter(pk=log.pk).update(scope_id=scope.pk)


def install_scope_guards(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "sqlite":
        return
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger' "
            "AND name IN (%s)" % ",".join(["%s"] * len(TRIGGERS)),
            list(TRIGGERS),
        )
        current = {name: (table, sql) for name, table, sql in cursor.fetchall()}
    # Same-named guards are reserved. Keep a correct definition, and fail closed
    # if another definition has occupied one of these names.
    expected_table = {
        name: ("hello_operationlog" if name.startswith("hello_operationlog_no_") else
               "hello_operationlogscope" if name.startswith("hello_operationlogscope_") else
               "hello_operationlogwarehouse" if name.startswith("hello_operationlogwarehouse_") else
               "hello_operationlog")
        for name in TRIGGERS
    }
    for name, (table, sql) in current.items():
        if table != expected_table[name] or _normalize(sql) != _normalize(TRIGGERS[name]):
            raise RuntimeError(
                f"SQLite trigger {name!r} has an unexpected definition (table={table!r}, sql={sql!r})"
            )
    for name, sql in TRIGGERS.items():
        if name not in current:
            schema_editor.execute(sql)


def prevent_scope_data_loss_on_reverse(apps, schema_editor):
    raise IrreversibleError(
        "OperationLog scope backfill is security data; downgrade would discard scope classifications."
    )


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ("hello", "0011_restore_operationlog_guards"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(suspend_operationlog_guards, migrations.RunPython.noop),
        migrations.CreateModel(
            name="OperationLogScope",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("scope_type", models.CharField(choices=[("WAREHOUSE", "仓库范围"), ("SYSTEM", "系统范围"), ("UNRESOLVED", "未确定范围")], max_length=16)),
                ("sealed", models.BooleanField(default=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "constraints": [models.CheckConstraint(condition=models.Q(("scope_type__in", ["WAREHOUSE", "SYSTEM", "UNRESOLVED"])), name="valid_operationlog_scope_type")],
            },
        ),
        migrations.CreateModel(
            name="OperationLogWarehouse",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("scope", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="warehouse_links", to="hello.operationlogscope")),
                ("warehouse", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="operation_log_links", to="hello.warehouse")),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("scope", "warehouse"), name="unique_operationlog_scope_warehouse")],
            },
        ),
        migrations.AddField(
            model_name="operationlog",
            name="scope",
            field=models.OneToOneField(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="operation_log", to="hello.operationlogscope"),
        ),
        migrations.RunPython(backfill_operation_log_scopes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="operationlog",
            name="scope",
            field=models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name="operation_log", to="hello.operationlogscope"),
        ),
        migrations.RunPython(install_scope_guards, prevent_scope_data_loss_on_reverse),
    ]
