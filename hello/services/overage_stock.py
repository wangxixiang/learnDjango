"""Stock movements confined to the independent XI WMS overage ledger."""

from time import sleep
from uuid import UUID

from django.db import IntegrityError, OperationalError, connection, transaction
from django.db.models import F
from django.utils import timezone

from hello.models import CustomerProduct, Location, LocationLock, OverageBalance, OverageMovement, Warehouse, WarehouseZone
from hello.services.warehouse_access import require_warehouse_access
from hello.services.wms_permissions import require_wms_permission


MAX_QTY = 2_147_483_647
OV_LOCATION_PATTERN = r"^OV(0[1-9]|[1-5][0-9]|6[0-6])$"


class OverageStockError(ValueError):
    """The movement could not be applied; balances and ledger stayed unchanged."""


def eligible_locations(warehouse):
    """Return registered OV01-OV66 floor locations in this warehouse only."""
    return Location.objects.filter(
        warehouse=warehouse,
        warehouse_zone__warehouse=warehouse,
        warehouse_zone__code="OV",
        warehouse_zone__zone_type=WarehouseZone.ZoneType.OVERAGE,
        location_type=Location.LocationType.FLOOR,
        code__regex=OV_LOCATION_PATTERN,
    ).order_by("code")


def _quantity(value):
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_QTY:
        raise OverageStockError("件数必须是非负整数且未超出上限。")
    return value


def product_fnskus(product):
    return sorted({row.fnsku.strip().upper() for row in product.fnskus.all() if row.fnsku.strip()})


def _check_replay(prior, warehouse, actor, code, customer_product, action, quantities, reversal_id, reason, fnsku):
    balance = prior.balance
    expected = quantities if action == OverageMovement.Action.IN else tuple(-value for value in quantities)
    if (
        balance.location.warehouse_id != warehouse.pk or balance.location.code != code
        or balance.customer_product_id != customer_product.pk or prior.actor_id != actor.pk
        or prior.action != action or prior.reverses_id != reversal_id or prior.reason != reason
        or (action != OverageMovement.Action.REVERSE and balance.fnsku != fnsku)
        or (action != OverageMovement.Action.REVERSE and (prior.good_delta, prior.defective_delta) != expected)
    ):
        raise OverageStockError("此提交编号已用于不同的操作。请刷新后重试。")
    return prior


def move_stock(warehouse, actor, location_code, customer_product, action, good_qty, defective_qty,
               request_id, reverses=None, *, reason="", fnsku=None):
    """Apply one IN, OUT, or REVERSE; a repeated identical request returns its ledger row."""
    require_wms_permission(actor, "manage_overage_stock")
    require_warehouse_access(actor, warehouse, write=True)
    if not isinstance(customer_product, CustomerProduct) or not customer_product.pk:
        raise OverageStockError("请选择已建档的客户商品。")
    code = str(location_code or "").strip().upper()
    action = str(action)
    if action not in OverageMovement.Action.values:
        raise OverageStockError("盘盈操作类型无效。")
    try:
        request_id = UUID(str(request_id))
        reversal_id = int(reverses.pk if isinstance(reverses, OverageMovement) else reverses) if reverses is not None else None
    except (ValueError, TypeError, AttributeError) as error:
        raise OverageStockError("提交编号或原流水无效。") from error
    quantities = (_quantity(good_qty), _quantity(defective_qty))
    reason = str(reason or "").strip()
    if len(reason) > 300:
        raise OverageStockError("备注最多 300 个字。")
    if action == OverageMovement.Action.REVERSE:
        if not reversal_id or reversal_id < 1 or any(quantities):
            raise OverageStockError("撤销必须指定原流水，不能重填件数。")
    elif reversal_id is not None or not any(quantities):
        raise OverageStockError("请填写正品或次品件数。")

    if action != OverageMovement.Action.REVERSE:
        registered = product_fnskus(customer_product)
        fnsku = str(fnsku or "").strip().upper()
        if not fnsku and len(registered) == 1:
            fnsku = registered[0]
        if fnsku not in (registered or [""]):
            raise OverageStockError("请确认这件商品的实际 FNSKU。")
    replay_check = (warehouse, actor, code, customer_product, action, quantities, reversal_id, reason, fnsku)
    prior_qs = OverageMovement.objects.select_related("balance__location")
    # SQLite cannot upgrade a read transaction if another writer committed first.
    # Retry the whole unit, never an update inside the stale transaction.
    for attempt in range(5):
        try:
            return _apply(*replay_check, request_id=request_id)
        except IntegrityError:
            prior = prior_qs.filter(request_id=request_id).first()
            if prior is not None:
                return _check_replay(prior, *replay_check)
            raise
        except OperationalError as error:
            if connection.vendor != "sqlite" or "locked" not in str(error).lower():
                raise
            if attempt == 4:
                raise OverageStockError("库存正在被编辑，请稍后重试。") from error
            sleep(0.025 * (2**attempt))


@transaction.atomic
def _apply(warehouse, actor, code, customer_product, action, quantities, reversal_id, reason, fnsku, *, request_id):
    # Use the same warehouse row lock as manual location locking, on servers
    # supporting row locks. The conditional balance write protects quantities.
    if not Warehouse.objects.select_for_update().filter(pk=warehouse.pk, is_active=True).first():
        raise OverageStockError("当前仓库不可写入。")
    prior = OverageMovement.objects.select_related("balance__location").filter(request_id=request_id).first()
    if prior is not None:
        return _check_replay(prior, warehouse, actor, code, customer_product, action, quantities, reversal_id, reason, fnsku)
    location = eligible_locations(warehouse).filter(code=code).first()
    if location is None:
        raise OverageStockError("请选择当前仓库的 OV 盘盈地堆库位。")
    if LocationLock.objects.filter(location=location).exists():
        raise OverageStockError("该库位已锁定，请先解锁。")

    balances = OverageBalance.objects.filter(location=location, customer_product=customer_product)
    if action != OverageMovement.Action.REVERSE:
        balances = balances.filter(fnsku=fnsku)
    if action == OverageMovement.Action.REVERSE:
        original = OverageMovement.objects.filter(pk=reversal_id, balance__in=balances).first()
        if original is None or original.action == OverageMovement.Action.REVERSE:
            raise OverageStockError("原流水不属于此库位和商品，或者原流水不可撤销。")
        if OverageMovement.objects.filter(reverses=original).exists():
            raise OverageStockError("原流水已撤销，不能重复撤销。")
        balance_id = original.balance_id
        good_delta, defective_delta = -original.good_delta, -original.defective_delta
    elif action == OverageMovement.Action.IN:
        balance, _ = balances.get_or_create(location=location, customer_product=customer_product, fnsku=fnsku)
        balance_id = balance.pk
        good_delta, defective_delta = quantities
    else:
        balance_id = balances.values_list("pk", flat=True).first()
        good_delta, defective_delta = (-value for value in quantities)
    updated = OverageBalance.objects.filter(
        pk=balance_id,
        good_qty__gte=max(0, -good_delta), good_qty__lte=MAX_QTY-max(0, good_delta),
        defective_qty__gte=max(0, -defective_delta), defective_qty__lte=MAX_QTY-max(0, defective_delta),
    ).update(
        good_qty=F("good_qty")+good_delta, defective_qty=F("defective_qty")+defective_delta,
        updated_at=timezone.now(),
    )
    if not updated:
        raise OverageStockError("正品或次品库存不足，或结存会超出上限。")
    return OverageMovement.objects.create(
        balance_id=balance_id, action=action, good_delta=good_delta, defective_delta=defective_delta,
        actor=actor, request_id=request_id, reverses_id=reversal_id, reason=reason,
    )
