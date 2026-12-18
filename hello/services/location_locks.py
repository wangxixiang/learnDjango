"""Store temporary manual locks separately from inventory and snapshots."""
from hashlib import sha256

from django.core.exceptions import PermissionDenied
from django.db import transaction

from hello.models import LocationLock, OperationLogScope, Warehouse
from hello.services.operation_log import create_operation_log


def _locks(warehouse):
    return LocationLock.objects.filter(location__warehouse=warehouse)


def _require_active_warehouse(warehouse):
    try:
        Warehouse.objects.select_for_update().get(pk=warehouse.pk, is_active=True)
    except Warehouse.DoesNotExist as error:
        raise PermissionDenied from error


def _records(warehouse):
    return list(_locks(warehouse).order_by("pk").values_list("pk", "location__code", "locked_at"))


def _state(records):
    return {
        "codes": sorted(code.strip().upper() for _, code, _ in records),
        "revision": sha256(repr(records).encode()).hexdigest(),
    }


def lock_state(warehouse):
    return _state(_records(warehouse))


def _audit(warehouse, operator, action, obj, object_type, description, before, after):
    create_operation_log(
        action, "INVENTORY", object_type, obj.pk, obj.code, description,
        operator=operator, before_state=before, after_state=after,
        scope_type=OperationLogScope.ScopeType.WAREHOUSE, warehouse_ids=[warehouse.pk],
    )


@transaction.atomic
def change_location_lock(warehouse, location, operator, locked):
    _require_active_warehouse(warehouse)
    if location.warehouse_id != warehouse.pk:
        raise ValueError("Location belongs to another warehouse")
    if locked:
        _, changed = _locks(warehouse).get_or_create(location=location, defaults={"locked_by": operator})
    else:
        changed, _ = _locks(warehouse).filter(location=location).delete()
    if changed:
        _audit(
            warehouse, operator, "LOCATION_LOCK" if locked else "LOCATION_UNLOCK", location, "Location",
            f"{'锁定' if locked else '解锁'}库位 {location.code}", {"locked": not locked}, {"locked": locked},
        )
    return lock_state(warehouse)


@transaction.atomic
def unlock_all_locations(warehouse, operator, revision):
    _require_active_warehouse(warehouse)
    records = _records(warehouse)
    before = _state(records)
    if before["revision"] != revision:
        return None
    if records:
        _locks(warehouse).filter(pk__in=[pk for pk, _, _ in records]).delete()
        _audit(
            warehouse, operator, "LOCATION_UNLOCK_ALL", warehouse, "Warehouse",
            f"解锁仓库 {warehouse.code} 的 {len(records)} 个库位",
            {"locked_codes": before["codes"]}, {"locked_codes": []},
        )
    return lock_state(warehouse)
