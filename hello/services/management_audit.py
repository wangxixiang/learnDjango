from django.db import transaction
from hello.models import OperationLogScope
from hello.services.operation_log import EVENT_SCOPE_MAP, create_operation_log

SENSITIVE_KEYS = {"password", "temporary_password", "initial_password", "raw_password", "password_hash"}
ALLOWED_EVENTS = {
    "USER_CREATE", "USER_UPDATE", "USER_ACCOUNT_UPDATE", "USER_PROFILE_UPDATE", "USER_STATUS", "USER_LOCK", "USER_UNLOCK", "USER_PASSWORD_RESET",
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
                           description, operator, before=None, after=None, details=None,
                           warehouse_ids=()):
    if operation_type not in ALLOWED_EVENTS:
        raise ValueError("Unregistered management audit event")
    event = (module, operation_type, object_type)
    scope_type = EVENT_SCOPE_MAP.get(event)
    if scope_type is None or operation_type not in ALLOWED_EVENTS:
        raise ValueError(f"Management audit event is not classified: {event!r}")

    requested_warehouse_ids = {int(value) for value in warehouse_ids}
    if scope_type == OperationLogScope.ScopeType.WAREHOUSE:
        if operation_type == "USER_WAREHOUSES":
            before_ids = {int(value) for value in (before or {}).get("warehouse_ids", [])}
            after_ids = {int(value) for value in (after or {}).get("warehouse_ids", [])}
            expected_warehouse_ids = before_ids | after_ids
            if not expected_warehouse_ids or requested_warehouse_ids != expected_warehouse_ids:
                raise ValueError("USER_WAREHOUSES scope must equal the before/after warehouse ID union")
        else:
            expected_warehouse_ids = {int(object_id)}
            if requested_warehouse_ids and requested_warehouse_ids != expected_warehouse_ids:
                raise ValueError("Warehouse management audit must reference its target Warehouse ID")
            if operation_type == "INBOUND_RECEIVE":
                before_id = (before or {}).get("warehouse_id")
                after_id = (after or {}).get("warehouse_id")
                if before_id is None or after_id is None or int(before_id) != int(after_id):
                    raise ValueError("INBOUND_RECEIVE audit requires matching warehouse IDs in both snapshots")
                expected_warehouse_ids = {int(before_id)}
        warehouse_ids = expected_warehouse_ids
    elif requested_warehouse_ids:
        raise ValueError("SYSTEM audit events cannot reference warehouses")

    return create_operation_log(
        operation_type=operation_type,
        module=module,
        object_type=object_type,
        object_id=object_id,
        object_code=str(object_code)[:100],
        description=description[:255],
        operator=operator,
        before_state=_clean(before or {}),
        after_state=_clean(after or {}),
        details=_clean(details or {}),
        scope_type=scope_type,
        warehouse_ids=warehouse_ids,
    )
