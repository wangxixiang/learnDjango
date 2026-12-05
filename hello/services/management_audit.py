from django.db import transaction
from hello.models import OperationLog

SENSITIVE_KEYS = {"password", "temporary_password", "initial_password", "raw_password", "password_hash"}
ALLOWED_EVENTS = {
    "USER_CREATE", "USER_UPDATE", "USER_STATUS", "USER_LOCK", "USER_UNLOCK", "USER_PASSWORD_RESET",
    "USER_ROLES", "USER_WAREHOUSES", "ROLE_CREATE", "ROLE_UPDATE", "ROLE_STATUS", "ROLE_PERMISSIONS",
    "WAREHOUSE_CREATE", "WAREHOUSE_UPDATE", "WAREHOUSE_STATUS", "WAREHOUSE_CODE",
    "SUPER_ADMIN_PASSWORD_CHANGE",
}

def _clean(value):
    if isinstance(value, dict):
        return {str(k): _clean(v) for k, v in value.items() if "password" not in str(k).lower() and str(k).lower() not in SENSITIVE_KEYS}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)

@transaction.atomic
def create_management_audit(*, operation_type, module, object_type, object_id, object_code,
                           description, operator, before=None, after=None, details=None):
    if operation_type not in ALLOWED_EVENTS:
        raise ValueError("Unregistered management audit event")
    return OperationLog.objects.create(
        operation_type=operation_type, module=module, object_type=object_type,
        object_id=object_id, object_code=str(object_code)[:100], description=description[:255],
        operator=operator, before_state=_clean(before or {}), after_state=_clean(after or {}),
        details=_clean(details or {}),
    )
