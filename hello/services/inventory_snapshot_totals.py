from decimal import Decimal

from django.db.models import Count, Sum
from django.db.models.functions import Coalesce


QUANTITIES = {
    "stock": "source_total_stock",
    "unboxed": "source_unboxed_inventory",
    "locked": "source_locked_inventory",
}
DIMENSIONS = ("length", "width", "height")


def snapshot_dimensions():
    return {
        f"unit_{axis}": Coalesce(f"customer_product__wms_{axis}", f"customer_product__oms_{axis}")
        for axis in DIMENSIONS
    }


def add_snapshot_totals(snapshots, visible_rows):
    """Add scoped quantity and volume summaries to the current page only."""
    if not snapshots:
        return
    by_id = {snapshot.pk: snapshot for snapshot in snapshots}
    for snapshot in snapshots:
        snapshot.row_count = 0
        for name in QUANTITIES:
            setattr(snapshot, f"{name}_total", 0)
            setattr(snapshot, f"{name}_volume", Decimal(0))
            setattr(snapshot, f"{name}_missing", 0)

    dimensions = snapshot_dimensions()
    groups = (
        visible_rows.filter(snapshot_id__in=by_id)
        .order_by()
        .annotate(**dimensions)
        .values("snapshot_id", *dimensions)
        .annotate(row_count=Count("pk"), **{name: Sum(field) for name, field in QUANTITIES.items()})
    )
    for row in groups.iterator():
        snapshot = by_id[row["snapshot_id"]]
        snapshot.row_count += row["row_count"]
        length, width, height = (row[axis] for axis in dimensions)
        unit_volume = None
        if all(value is not None and value > 0 for value in (length, width, height)):
            unit_volume = length * width * height / Decimal(1_000_000)

        for name in QUANTITIES:
            quantity = row[name]
            total, volume, missing = (f"{name}_{suffix}" for suffix in ("total", "volume", "missing"))
            setattr(snapshot, total, getattr(snapshot, total) + quantity)
            if unit_volume is None:
                setattr(snapshot, missing, getattr(snapshot, missing) + quantity)
            else:
                setattr(snapshot, volume, getattr(snapshot, volume) + quantity * unit_volume)

    for snapshot in snapshots:
        for name in QUANTITIES:
            if getattr(snapshot, f"{name}_missing") == getattr(snapshot, f"{name}_total") > 0:
                setattr(snapshot, f"{name}_volume", None)
