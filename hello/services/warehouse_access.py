from django.core.exceptions import PermissionDenied
from hello.models import Warehouse
from hello.services.wms_permissions import canonical_super_admin


def accessible_warehouses(user, include_inactive=False):
    qs = Warehouse.objects.all()
    if not include_inactive:
        qs = qs.filter(is_active=True)
    if canonical_super_admin(user):
        return qs
    try:
        profile = user.wms_profile
    except Exception:
        return qs.none()
    return qs.filter(authorized_profiles=profile)


def require_warehouse_access(user, warehouse, write=False):
    if not accessible_warehouses(user, include_inactive=not write).filter(pk=warehouse.pk).exists():
        raise PermissionDenied
    if write and not warehouse.is_active:
        raise PermissionDenied
    return warehouse


def require_current_warehouse(request, warehouse=None, write=False):
    current = getattr(request, "current_warehouse", None)
    if current is None:
        raise PermissionDenied("请先选择当前工作仓库。")
    if warehouse is not None and warehouse.pk != current.pk:
        raise PermissionDenied
    return require_warehouse_access(request.user, current, write=write)


def assign_user_warehouses(actor, target, warehouses):
    """Set grants only after checking administrator scope and inactive retention."""
    from django.core.exceptions import ValidationError
    selected=list(warehouses)
    profile=target.wms_profile
    if profile.user_type=="PENDING" and selected:
        raise ValidationError("待确认账号不能获得仓库授权。")
    selected_ids={w.pk for w in selected}
    existing_ids=set(profile.warehouses.values_list("pk",flat=True))
    inactive_ids={w.pk for w in selected if not w.is_active}
    if not inactive_ids.issubset(existing_ids):
        raise ValidationError("不能新增已停用仓库授权。")
    if not canonical_super_admin(actor):
        allowed_ids=set(actor.wms_profile.warehouses.values_list("pk",flat=True))
        if not selected_ids.issubset(allowed_ids):
            raise PermissionDenied("不能分配自己未获授权的仓库。")
    profile.warehouses.set(selected)
    return profile
