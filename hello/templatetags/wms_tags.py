from django import template
from hello.services.wms_permissions import has_wms_permission
from hello.services.warehouse_access import accessible_warehouses
register = template.Library()
@register.simple_tag
def wms_can(user, codename):
    return has_wms_permission(user, codename)
@register.simple_tag
def wms_active_warehouses(user):
    return accessible_warehouses(user)
