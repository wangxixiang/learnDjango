"""Format WMS measurements for display without changing stored values."""

from decimal import Decimal, InvalidOperation
import re


_DECIMAL_PART = re.compile(r"(?<![0-9.,])(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)\.[0-9]+(?![0-9.,])")


def _strip_fraction_zeros(text):
    return text.rstrip("0").rstrip(".") if "." in text else text


def compact_decimal(value):
    """Format a numeric field without rounding or stripping integer zeros."""
    if value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return value
    return _strip_fraction_zeros(format(number, "f")) if number.is_finite() else value


def compact_measurement(value):
    """Trim imported measurement strings while preserving units and separators."""
    if not isinstance(value, str):
        return compact_decimal(value)
    return _DECIMAL_PART.sub(lambda m: _strip_fraction_zeros(m.group()), value)

_COLUMN_UNITS = {"cm": r"cm|厘米", "kg": r"kg|千克|公斤"}


def compact_measurement_in_column(value, unit):
    """Suppress a matching header unit; leave a different source unit explicit."""
    result = compact_measurement(value)
    units = _COLUMN_UNITS.get(unit)
    if not units or not isinstance(result, str):
        return result
    boundary = r"(?=\s*(?:[×x*]|$))" if unit == "cm" else r"\s*$"
    return re.sub(rf"(?<=[0-9])\s*(?:{units}){boundary}", "", result, flags=re.IGNORECASE)


_KG_WEIGHT = re.compile(r"\s*([0-9]+(?:\.[0-9]+)?)\s*kg\s*", re.IGNORECASE)


def total_box_weight_kg(boxes):
    """Use per-box weights only; don't report an incomplete total."""
    if not boxes:
        return None
    total = Decimal(0)
    for count, value in boxes:
        match = _KG_WEIGHT.fullmatch(value or "")
        if not match:
            return None
        total += count * Decimal(match[1])
    return total
