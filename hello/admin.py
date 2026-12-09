from django.contrib import admin
from django.contrib.admin import AdminSite
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import DatabaseError
from django.http import HttpResponseForbidden
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from urllib.parse import quote

from .models import (
    Customer,
    CustomerProduct,
    InboundItem,
    InboundOrder,
    Inventory,
    InventoryTransaction,
    Location,
    OutboundItem,
    OutboundOrder,
    Product,
    UserProfile,
    Warehouse,
    WMSInstallationState,
)


class WMSAdminSite(AdminSite):
    site_header = "WMS Super Admin"
    site_title = "WMS 管理"
    index_title = "系统诊断"

    def has_permission(self, request):
        user = request.user
        if not user.is_authenticated or not user.is_active:
            return False
        if not user.is_staff or not user.is_superuser:
            return False
        try:
            state = WMSInstallationState.objects.filter(pk=1, initialized=True).first()
            profiles = list(
                UserProfile.objects.filter(
                    user_type=UserProfile.UserType.SUPER_ADMIN
                ).select_related("user")
            )
        except DatabaseError:
            return False
        if state is None or len(profiles) != 1:
            return False
        profile = profiles[0]
        if profile.user_id != user.pk:
            return False
        if profile.is_manually_locked:
            return False
        if profile.locked_until and profile.locked_until > timezone.now():
            return False
        return True

    def login(self, request, extra_context=None):
        if request.user.is_authenticated:
            return HttpResponseForbidden("This account cannot access WMS administration.")
        return redirect(f"{reverse('login')}?next={quote(request.get_full_path())}")


for auth_model in (get_user_model(), Group):
    try:
        admin.site.unregister(auth_model)
    except admin.sites.NotRegistered:
        pass


class ReadOnlyDiagnosticsAdmin(admin.ModelAdmin):
    def has_add_permission(self, request): return False
    def has_change_permission(self, request, obj=None): return False
    def has_delete_permission(self, request, obj=None): return False


class DevelopmentModelAdmin(admin.ModelAdmin):
    """Allow adding and editing WMS records while keeping deletion disabled."""

    def has_delete_permission(self, request, obj=None):
        return False


for model in (Customer, Product, CustomerProduct, Warehouse, Location, Inventory,
              InboundOrder, InboundItem, OutboundOrder, OutboundItem, InventoryTransaction):
    admin.site.register(model, ReadOnlyDiagnosticsAdmin)


def register_all_model_tables():
    """Expose every concrete installed model as a read-only table browser."""
    from django.apps import apps

    for model in list(admin.site._registry):
        admin.site.unregister(model)

    for model in apps.get_models(include_auto_created=True):
        if model._meta.proxy:
            continue
        model_admin = (
            DevelopmentModelAdmin
            if model._meta.app_label == "hello"
            else ReadOnlyDiagnosticsAdmin
        )
        admin.site.register(model, model_admin)
