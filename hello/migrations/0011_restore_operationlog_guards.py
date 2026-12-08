import re

from django.db import migrations


TRIGGER_SQL = {
    "hello_operationlog_no_update": (
        "CREATE TRIGGER IF NOT EXISTS hello_operationlog_no_update "
        "BEFORE UPDATE ON hello_operationlog "
        "BEGIN SELECT RAISE(ABORT, 'OperationLog is append-only'); END"
    ),
    "hello_operationlog_no_delete": (
        "CREATE TRIGGER IF NOT EXISTS hello_operationlog_no_delete "
        "BEFORE DELETE ON hello_operationlog "
        "BEGIN SELECT RAISE(ABORT, 'OperationLog is append-only'); END"
    ),
}


def _normalized_sql(sql):
    """Normalize SQLite's stored trigger SQL for semantic comparison."""
    sql = re.sub(r"\bIF\s+NOT\s+EXISTS\b", "", sql or "", flags=re.IGNORECASE)
    sql = re.sub(r'["`\[\]]', "", sql)
    sql = re.sub(r"\s+", " ", sql).strip().rstrip(";")
    return sql.casefold()


def ensure_operationlog_guards(apps, schema_editor):
    connection = schema_editor.connection
    if connection.vendor != "sqlite":
        return

    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master "
            "WHERE type = 'trigger' AND name IN (%s, %s)",
            list(TRIGGER_SQL),
        )
        existing = {name: (table_name, sql) for name, table_name, sql in cursor.fetchall()}

    # Validate all reserved names before creating anything. Never silently replace
    # a same-named trigger whose source or target does not match this migration.
    for name, expected_sql in TRIGGER_SQL.items():
        if name not in existing:
            continue
        table_name, actual_sql = existing[name]
        if table_name != "hello_operationlog" or _normalized_sql(actual_sql) != _normalized_sql(expected_sql):
            raise RuntimeError(
                f"SQLite trigger {name!r} already exists with an unexpected "
                f"definition (table={table_name!r}, sql={actual_sql!r}); "
                "resolve it manually before applying this migration."
            )

    for name, sql in TRIGGER_SQL.items():
        if name not in existing:
            schema_editor.execute(sql)


class Migration(migrations.Migration):
    dependencies = [
        ("hello", "0010_add_operation_log_browsing"),
    ]

    operations = [
        migrations.RunPython(
            ensure_operationlog_guards,
            # Keep audit-log protection in place if application code is rolled back.
            migrations.RunPython.noop,
        ),
    ]
