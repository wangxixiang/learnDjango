from django import template
from decimal import Decimal, InvalidOperation
from hello.services.wms_permissions import has_wms_permission
from hello.services.warehouse_access import accessible_warehouses
register = template.Library()
@register.simple_tag
def wms_can(user, codename):
    return has_wms_permission(user, codename)
@register.simple_tag
def wms_active_warehouses(user):
    return accessible_warehouses(user)

@register.filter
def trim_decimal(value):
    """Render decimals without insignificant trailing zeroes."""
    if value is None:
        return "-"
    try:
        rendered = format(Decimal(str(value)), "f")
    except (InvalidOperation, TypeError, ValueError):
        return value
    if "." in rendered:
        rendered = rendered.rstrip("0").rstrip(".")
    return rendered
