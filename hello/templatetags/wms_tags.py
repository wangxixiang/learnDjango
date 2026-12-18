from django import template
from hello.services.measurement_display import compact_decimal, compact_measurement, compact_measurement_in_column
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
    return compact_decimal(value)


@register.filter
def trim_measurement(value):
    return compact_measurement(value)


@register.filter
def measurement_in_column(value, unit):
    return compact_measurement_in_column(value, unit)
