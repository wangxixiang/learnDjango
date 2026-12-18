from django.contrib.auth import logout
from django.middleware.common import MiddlewareMixin
from django.shortcuts import redirect
from django.contrib import messages
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from hello.audit_context import reset_current_audit_user, set_current_audit_user
from hello.models import UserProfile
from hello.services.account_security import AUTH_VERSION_SESSION_KEY


class AuditUserContextMiddleware:
    """Make the authenticated request actor available to audited model writes."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        actor = getattr(request, "user", None)
        token = set_current_audit_user(actor)
        try:
            return self.get_response(request)
        finally:
            reset_current_audit_user(token)


class LoginRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not request.user.is_authenticated and request.session.get("_auth_user_id"):
            request.session.flush()
        if request.path.startswith("/accounts/"):
            return self.get_response(request)
        if request.user.is_authenticated:
            return self.get_response(request)
        return redirect(f"{reverse('login')}?next={request.path}")


class AccountSecurityMiddleware(MiddlewareMixin):
    """Enforce account state and revoke sessions before protected views run."""

    ALLOWED_FOR_PENDING = {"account_pending", "logout"}
    ALLOWED_FOR_FORCED_PASSWORD_CHANGE = {"password_change", "logout"}
    ALLOWED_FOR_EXPIRED_TEMPORARY_PASSWORD = {"password_expired", "logout"}

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = request.user
        if not user.is_authenticated:
            return None

        try:
            profile = UserProfile.objects.get(user_id=user.pk)
        except UserProfile.DoesNotExist:
            logout(request)
            return redirect("login")

        expected_version = request.session.get(AUTH_VERSION_SESSION_KEY)
        if expected_version != profile.auth_version:
            logout(request)
            return redirect("login")

        if not user.is_active or profile.is_manually_locked:
            logout(request)
            return redirect("login")

        now = timezone.now()
        if profile.locked_until and profile.locked_until > now:
            logout(request)
            return redirect("login")
        if profile.locked_until and profile.locked_until <= now:
            profile.locked_until = None
            profile.failed_login_count = 0
            profile.save(update_fields=["locked_until", "failed_login_count"])

        try:
            route_name = resolve(request.path_info).url_name
        except Resolver404:
            route_name = None

        # PENDING accounts have a stricter, mutually exclusive access flow:
        # only the review notice and logout are available until an admin
        # confirms the account. Do not send them into the password-change flow.
        if profile.user_type == UserProfile.UserType.PENDING:
            if route_name not in self.ALLOWED_FOR_PENDING:
                return redirect("account_pending")
            return None

        if profile.must_change_password:
            if profile.temporary_password_expires_at and profile.temporary_password_expires_at <= now:
                if route_name not in self.ALLOWED_FOR_EXPIRED_TEMPORARY_PASSWORD:
                    return redirect("password_expired")
            elif route_name not in self.ALLOWED_FOR_FORCED_PASSWORD_CHANGE:
                return redirect("password_change")

        return None
from django.shortcuts import redirect
from django.contrib import messages
from django.utils import timezone
from hello.models import UserProfile
from hello.services.warehouse_access import accessible_warehouses

class CurrentWarehouseMiddleware:
    """Resolve the account-level warehouse preference from current DB grants."""
    EXEMPT = {"warehouse_select", "warehouse_bootstrap", "account_pending", "password_expired", "password_change", "password_change_done", "logout"}
    REQUIRES_CURRENT = {"user_list", "user_create", "user_edit", "user_toggle", "user_reset_password", "user_lock", "user_unlock", "role_list", "role_create", "role_edit", "role_toggle", "warehouse_list", "warehouse_create", "zone_directory", "zone_directory_create", "zone_directory_import", "zone_directory_export", "zone_directory_edit", "zone_directory_delete", "location_directory", "location_directory_create", "location_directory_import", "location_directory_export", "location_directory_edit", "location_directory_delete",  "warehouse_edit", "warehouse_toggle", "operation_log_list", "inbound_list", "inbound_daily_report", "inbound_create", "inbound_item_create", "inbound_detail", "inbound_receive", "inventory_list", "inventory_snapshot_list", "inventory_snapshot_detail", "warehouse_visualization"}
    def __init__(self, get_response): self.get_response=get_response
    def __call__(self, request):
        request.current_warehouse=None
        if request.user.is_authenticated:
            try:
                profile=request.user.wms_profile
                warehouse=profile.last_warehouse
                if warehouse and warehouse.is_active and accessible_warehouses(request.user).filter(pk=warehouse.pk).exists():
                    request.current_warehouse=warehouse
                elif warehouse:
                    profile.last_warehouse=None
                    profile.save(update_fields=["last_warehouse"])
            except UserProfile.DoesNotExist:
                pass
        response=self.get_response(request)
        if request.GET.get("wms_tab") == "1" and response.status_code in {301, 302, 303, 307, 308}:
            location=response.get("Location")
            if location:
                target=urlsplit(location)
                if not target.netloc or target.netloc == request.get_host():
                    query=parse_qsl(target.query,keep_blank_values=True)
                    if not any(key == "wms_tab" for key, _ in query):
                        query.append(("wms_tab","1"))
                        response["Location"]=urlunsplit((target.scheme,target.netloc,target.path,urlencode(query),target.fragment))
        return response
    def process_view(self, request, view_func, view_args, view_kwargs):
        # Enforce the selected-workspace prerequisite only for scoped pages;
        # object-level permission and warehouse checks remain in each View/Service.
        name=getattr(request.resolver_match,"url_name",None)
        if name in self.REQUIRES_CURRENT and request.current_warehouse is None:
            messages.info(request,"请先选择当前工作仓库。")
            return redirect("warehouse_select")
        return None


class DatabaseContentionMiddleware:
    """Turn transient SQLite writer contention into a clear retry response."""
    def __init__(self,get_response): self.get_response=get_response
    def __call__(self,request): return self.get_response(request)
    def process_exception(self,request,exception):
        from django.db import OperationalError
        from django.http import HttpResponse
        if isinstance(exception,OperationalError) and ("locked" in str(exception).lower() or "busy" in str(exception).lower()):
            return HttpResponse("数据库正忙，本次操作未完成，请刷新后重试。",status=503)
        return None
