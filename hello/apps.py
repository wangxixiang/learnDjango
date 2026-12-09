from django.apps import AppConfig
from django.contrib.admin.apps import AdminConfig
from django.db.backends.signals import connection_created

from hello.audit_context import operation_log_write_allowed


def register_operation_log_guard(sender, connection, **kwargs):
    """Install the per-connection SQLite capability function used by triggers."""
    if connection.vendor == "sqlite" and connection.connection is not None:
        connection.connection.create_function(
            "wms_operation_log_write_allowed", 0,
            lambda: int(operation_log_write_allowed()),
        )


class HelloConfig(AppConfig):
    name = "hello"

    def ready(self):
        from hello import signals  # noqa: F401
        connection_created.connect(
            register_operation_log_guard,
            weak=False,
            dispatch_uid="hello.register_operation_log_sqlite_guard",
        )
        # Run after django.contrib.admin autodiscovery so the final admin registry
        # includes every concrete model, including models re-registered by auth.admin.
        from hello.admin import register_all_model_tables

        register_all_model_tables()


class WMSAdminConfig(AdminConfig):
    name = "django.contrib.admin"
    label = "admin"
    default_site = "hello.admin.WMSAdminSite"
