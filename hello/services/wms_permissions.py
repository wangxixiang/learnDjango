from django.contrib.auth.models import Permission
from hello.models import UserProfile, WMSInstallationState
from hello.permission_catalog import BY_CODE
from django.utils import timezone


def canonical_super_admin(user):
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return False
    try:
        state = WMSInstallationState.objects.get(pk=1, initialized=True)
        profiles = list(UserProfile.objects.filter(user_type=UserProfile.UserType.SUPER_ADMIN).select_related("user"))
    except Exception:
        return False
    return (len(profiles) == 1 and profiles[0].user_id == user.pk
            and user.is_superuser and user.is_staff
            and not profiles[0].is_manually_locked
            and not (profiles[0].locked_until and profiles[0].locked_until > timezone.now()))


def granted_codenames(user):
    if not getattr(user, "is_authenticated", False) or not user.is_active:
        return set()
    try:
        profile=user.wms_profile
        if profile.user_type == UserProfile.UserType.PENDING:
            return set()
        if profile.user_type == UserProfile.UserType.SUPER_ADMIN and not canonical_super_admin(user):
            return set()
        if not WMSInstallationState.objects.filter(pk=1,initialized=True).exists():
            return set()
    except UserProfile.DoesNotExist:
        return set()
    if canonical_super_admin(user):
        return set(BY_CODE)
    try:
        if user.wms_profile.user_type == UserProfile.UserType.SYSTEM_ADMIN:
            return {"manage_users", "manage_roles", "manage_warehouses", "view_operation_logs"}
    except UserProfile.DoesNotExist:
        return set()
    groups = user.groups.filter(wms_role__is_active=True).exclude(wms_role__role_type="SYSTEM_PRESET")
    return set(Permission.objects.filter(
        group__in=groups, content_type__app_label="hello",
        content_type__model="wmspermissionanchor", codename__in=BY_CODE,
    ).values_list("codename", flat=True))


def has_wms_permission(user, codename):
    spec = BY_CODE.get(codename)
    if spec is None or not spec.implemented:
        return False
    grants = granted_codenames(user)
    if spec.system and not canonical_super_admin(user):
        try:
            if user.wms_profile.user_type != UserProfile.UserType.SYSTEM_ADMIN:
                return False
        except UserProfile.DoesNotExist:
            return False
    return codename in grants and (not spec.view or spec.view in grants)


def require_wms_permission(user, codename):
    from django.core.exceptions import PermissionDenied
    if not has_wms_permission(user, codename):
        raise PermissionDenied
