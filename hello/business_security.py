from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from hello.services.wms_permissions import require_wms_permission
from hello.services.warehouse_access import require_current_warehouse


def _authorize_business(request, permission, *, warehouse=None, write=False):
    require_wms_permission(request.user, permission)
    return require_current_warehouse(request, warehouse=warehouse, write=write)
