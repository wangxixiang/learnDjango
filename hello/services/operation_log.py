from django.db import transaction
from django.db.models import Count, F, Q

from hello.audit_context import _operation_log_write_context
from hello.models import FBAReturnDocument, Location, OperationLog, OperationLogScope, OperationLogWarehouse
from hello.services.wms_permissions import canonical_super_admin


# This controls ordinary System Admin visibility only. It is intentionally
# separate from management_audit.ALLOWED_EVENTS, which controls log creation.
SYSTEM_LOG_VISIBILITY_ALLOWLIST = frozenset({
    ("USER", "USER_CREATE", "User"),
    ("USER", "USER_ACCOUNT_UPDATE", "User"),
    ("USER", "USER_STATUS", "User"),
    ("USER", "USER_LOCK", "User"),
    ("USER", "USER_UNLOCK", "User"),
    ("USER", "USER_PASSWORD_RESET", "User"),
    ("USER", "USER_ROLES", "User"),
    ("ROLE", "ROLE_CREATE", "WMSRole"),
    ("ROLE", "ROLE_UPDATE", "WMSRole"),
    ("ROLE", "ROLE_STATUS", "WMSRole"),
    ("ROLE", "ROLE_PERMISSIONS", "WMSRole"),
})

# Event classification is separate from the visibility policy above. A tuple
# can be an approved SYSTEM event without being visible to ordinary admins.
EVENT_SCOPE_MAP = {
    ("USER", "USER_CREATE", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "USER_UPDATE", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "USER_ACCOUNT_UPDATE", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "USER_PROFILE_UPDATE", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "USER_STATUS", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "USER_LOCK", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "USER_UNLOCK", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "USER_PASSWORD_RESET", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "USER_ROLES", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("USER", "SUPER_ADMIN_PASSWORD_CHANGE", "User"): OperationLogScope.ScopeType.SYSTEM,
    ("ROLE", "ROLE_CREATE", "WMSRole"): OperationLogScope.ScopeType.SYSTEM,
    ("ROLE", "ROLE_UPDATE", "WMSRole"): OperationLogScope.ScopeType.SYSTEM,
    ("ROLE", "ROLE_STATUS", "WMSRole"): OperationLogScope.ScopeType.SYSTEM,
    ("ROLE", "ROLE_PERMISSIONS", "WMSRole"): OperationLogScope.ScopeType.SYSTEM,
    ("WAREHOUSE", "WAREHOUSE_CREATE", "Warehouse"): OperationLogScope.ScopeType.WAREHOUSE,
    ("WAREHOUSE", "WAREHOUSE_UPDATE", "Warehouse"): OperationLogScope.ScopeType.WAREHOUSE,
    ("WAREHOUSE", "WAREHOUSE_STATUS", "Warehouse"): OperationLogScope.ScopeType.WAREHOUSE,
    ("WAREHOUSE", "WAREHOUSE_CODE", "Warehouse"): OperationLogScope.ScopeType.WAREHOUSE,
    ("USER", "USER_WAREHOUSES", "User"): OperationLogScope.ScopeType.WAREHOUSE,
    ("INBOUND", "INBOUND_RECEIVE", "InboundOrder"): OperationLogScope.ScopeType.WAREHOUSE,
    ("INVENTORY", "LOCATION_LOCK", "Location"): OperationLogScope.ScopeType.WAREHOUSE,
    ("INVENTORY", "LOCATION_UNLOCK", "Location"): OperationLogScope.ScopeType.WAREHOUSE,
    ("INVENTORY", "LOCATION_UNLOCK_ALL", "Warehouse"): OperationLogScope.ScopeType.WAREHOUSE,
    ("OUTBOUND", "CARTON_LABEL_CONFIRM", "FBAReturnDocument"): OperationLogScope.ScopeType.WAREHOUSE,
    ("OUTBOUND", "CARTON_LABEL_UNDO", "FBAReturnDocument"): OperationLogScope.ScopeType.WAREHOUSE,
}


def visible_operation_logs(user):
    """Return the immutable log queryset within the caller's current scope."""
    logs = OperationLog.objects.all()
    if canonical_super_admin(user):
        return logs

    profile = getattr(user, "wms_profile", None)
    if profile is None:
        return logs.none()
    authorized_ids = profile.warehouses.values("pk")
    system_filter = Q(pk__in=[])
    for module, operation_type, object_type in SYSTEM_LOG_VISIBILITY_ALLOWLIST:
        system_filter |= Q(
            module=module, operation_type=operation_type, object_type=object_type,
            scope__scope_type=OperationLogScope.ScopeType.SYSTEM,
        )

    warehouse_log_ids = logs.annotate(
        _scope_warehouse_count=Count("scope__warehouse_links__warehouse_id", distinct=True),
        _authorized_scope_warehouse_count=Count(
            "scope__warehouse_links__warehouse_id",
            filter=Q(scope__warehouse_links__warehouse_id__in=authorized_ids),
            distinct=True,
        ),
    ).filter(
        scope__scope_type=OperationLogScope.ScopeType.WAREHOUSE,
        _scope_warehouse_count__gt=0,
        _scope_warehouse_count=F("_authorized_scope_warehouse_count"),
    ).values("pk")
    return logs.filter(system_filter | Q(pk__in=warehouse_log_ids))


def create_operation_log(
    operation_type,
    module,
    object_type,
    object_id,
    object_code,
    description,
    operator=None,
    details=None,
    before_state=None,
    after_state=None,
    *,
    scope_type,
    warehouse_ids=(),
):
    """创建并返回一条操作日志记录。"""
    if details is None:
        details = {}

    event = (module, operation_type, object_type)
    expected_scope = EVENT_SCOPE_MAP.get(event)
    if expected_scope is None:
        raise ValueError(f"Operation log event is not classified: {event!r}")
    if scope_type != expected_scope:
        raise ValueError(
            f"Operation log event {event!r} must use scope {expected_scope!r}"
        )
    if scope_type == OperationLogScope.ScopeType.UNRESOLVED:
        raise ValueError("UNRESOLVED is reserved for controlled historical migration")

    with transaction.atomic():
        scope = OperationLogScope.objects.create(scope_type=scope_type)
        if scope_type == OperationLogScope.ScopeType.WAREHOUSE:
            ids = sorted({int(value) for value in warehouse_ids})
            if not ids:
                raise ValueError("WAREHOUSE operation logs require at least one warehouse")
            if module == "WAREHOUSE":
                expected_ids = {int(object_id)}
            elif operation_type == "USER_WAREHOUSES":
                before_ids = {int(value) for value in (before_state or {}).get("warehouse_ids", [])}
                after_ids = {int(value) for value in (after_state or {}).get("warehouse_ids", [])}
                expected_ids = before_ids | after_ids
            elif operation_type == "LOCATION_UNLOCK_ALL":
                expected_ids = {int(object_id)}
            elif operation_type in {"LOCATION_LOCK", "LOCATION_UNLOCK"}:
                expected_ids = set(Location.objects.filter(pk=object_id).values_list("warehouse_id", flat=True))
            elif operation_type in {"CARTON_LABEL_CONFIRM", "CARTON_LABEL_UNDO"}:
                expected_ids = set(FBAReturnDocument.objects.filter(
                    pk=object_id, kind=FBAReturnDocument.Kind.OUTBOUND,
                ).values_list("warehouse_id", flat=True))
            elif operation_type == "INBOUND_RECEIVE":
                before_id = (before_state or {}).get("warehouse_id")
                after_id = (after_state or {}).get("warehouse_id")
                if before_id is None or after_id is None or int(before_id) != int(after_id):
                    raise ValueError("INBOUND_RECEIVE requires matching before/after warehouse IDs")
                expected_ids = {int(before_id)}
            else:
                raise ValueError(f"WAREHOUSE event has no warehouse-ID extraction rule: {event!r}")
            if not expected_ids or set(ids) != expected_ids:
                raise ValueError("WAREHOUSE scope IDs do not match the event's warehouse evidence")
            OperationLogWarehouse.objects.bulk_create([
                OperationLogWarehouse(scope=scope, warehouse_id=warehouse_id)
                for warehouse_id in ids
            ])
        elif warehouse_ids:
            raise ValueError("Only WAREHOUSE operation logs may have warehouse links")
        scope.sealed = True
        scope.save(update_fields=["sealed"])

        operation_log = OperationLog(
            scope=scope,
            operation_type=operation_type,
            module=module,
            object_type=object_type,
            object_id=object_id,
            object_code=object_code,
            description=description,
            operator=operator,
            details=details,
            before_state=before_state or {},
            after_state=after_state or {},
        )
        with _operation_log_write_context():
            operation_log.save(force_insert=True)
    return operation_log
