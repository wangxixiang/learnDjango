from django.apps import AppConfig
from django.contrib.admin.apps import AdminConfig


class HelloConfig(AppConfig):
    name = "hello"

    def ready(self):
        from hello import signals  # noqa: F401


class WMSAdminConfig(AdminConfig):
    name = "django.contrib.admin"
    label = "admin"
    default_site = "hello.admin.WMSAdminSite"
