"""Day-count conventions and exact Decimal rounding utilities for GBP gilt analytics."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP
from typing import Optional

from gilt_analytics.models import DayCountConvention


_ROUNDING_MODES = {
    "ROUND_HALF_UP": ROUND_HALF_UP,
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
}


def quantize_decimal(value: Decimal, decimal_places: int, rounding_mode: str = "ROUND_HALF_UP") -> Decimal:
    """Round a Decimal to an exact number of decimal places."""
    if not isinstance(value, Decimal):
        value = Decimal(str(value))
    quant = Decimal("1").scaleb(-decimal_places)
    mode = _ROUNDING_MODES.get(rounding_mode, ROUND_HALF_UP)
    return value.quantize(quant, rounding=mode)


def round_gbp(value: Decimal, rounding_mode: str = "ROUND_HALF_UP") -> Decimal:
    """Round a GBP monetary amount to pence (2 decimal places)."""
    return quantize_decimal(value, 2, rounding_mode=rounding_mode)


def round_price_per_100(value: Decimal, dp: int = 6, rounding_mode: str = "ROUND_HALF_UP") -> Decimal:
    """Round a gilt price or accrued interest per £100 nominal."""
    return quantize_decimal(value, dp, rounding_mode=rounding_mode)


def is_leap_year(year: int) -> bool:
    return (year % 4 == 0 and year % 100 != 0) or (year % 400 == 0)


def year_fraction(
    start: date,
    end: date,
    convention: DayCountConvention = DayCountConvention.ACT_ACT_ICMA,
    frequency: int = 2,
    ref_start: Optional[date] = None,
    ref_end: Optional[date] = None,
) -> float:
    """Calculate exact year fraction between two dates under UK fixed-income conventions."""
    if end < start:
        return -year_fraction(end, start, convention, frequency, ref_start, ref_end)
    if end == start:
        return 0.0

    if convention == DayCountConvention.ACT_365F:
        return (end - start).days / 365.0

    if convention == DayCountConvention.ACT_ACT_ISDA:
        if start.year == end.year:
            denom = 366.0 if is_leap_year(start.year) else 365.0
            return (end - start).days / denom
        total = 0.0
        # First partial year
        year_end = date(start.year + 1, 1, 1)
        total += (year_end - start).days / (366.0 if is_leap_year(start.year) else 365.0)
        # Full intermediate years
        total += float(end.year - start.year - 1)
        # Final partial year
        year_start = date(end.year, 1, 1)
        total += (end - year_start).days / (366.0 if is_leap_year(end.year) else 365.0)
        return total

    if convention == DayCountConvention.ACT_ACT_ICMA:
        r_start = ref_start if ref_start is not None else start
        r_end = ref_end if ref_end is not None else end
        period_days = (r_end - r_start).days
        if period_days <= 0:
            raise ValueError("Reference coupon period must have positive length for ACT/ACT_ICMA")
        return (end - start).days / (float(frequency) * float(period_days))

    raise ValueError(f"Unsupported day-count convention: {convention}")
