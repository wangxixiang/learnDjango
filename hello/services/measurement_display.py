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
