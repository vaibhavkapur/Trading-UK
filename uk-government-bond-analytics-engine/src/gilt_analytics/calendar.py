"""UK (England & Wales / London) business day calendar and DMO settlement rules."""

from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
from typing import FrozenSet, Iterable, Optional, Tuple

from gilt_analytics.models import ProvenanceMetadata


class UKLondonCalendar:
    """London banking calendar for UK gilt T+1 settlement and 7-business-day ex-div rules."""

    def __init__(
        self,
        holidays: Iterable[date],
        name: str = "UK_LONDON",
        provenance: Optional[ProvenanceMetadata] = None,
    ) -> None:
        self.name = name
        self.holidays: FrozenSet[date] = frozenset(holidays)
        self.provenance = provenance

    @classmethod
    def from_fixture(cls, path: Path) -> "UKLondonCalendar":
        with Path(path).open("r", encoding="utf-8") as f:
            raw = json.load(f)
        holidays = [date.fromisoformat(d) for d in raw["holidays"]]
        provenance = ProvenanceMetadata.from_dict(raw["metadata"]) if "metadata" in raw else None
        return cls(
            holidays=holidays,
            name=str(raw.get("calendar_name", "UK_LONDON")),
            provenance=provenance,
        )

    def is_weekend(self, d: date) -> bool:
        return d.weekday() >= 5

    def is_business_day(self, d: date) -> bool:
        return (not self.is_weekend(d)) and (d not in self.holidays)

    def adjust_following(self, d: date) -> date:
        """Adjust a date forward to the next UK business day (Following convention)."""
        cur = d
        while not self.is_business_day(cur):
            cur += timedelta(days=1)
        return cur

    def adjust_preceding(self, d: date) -> date:
        """Adjust a date backward to the previous UK business day (Preceding convention)."""
        cur = d
        while not self.is_business_day(cur):
            cur -= timedelta(days=1)
        return cur

    def adjust_modified_following(self, d: date) -> date:
        """Following unless that crosses into a new calendar month, in which case Preceding."""
        adj = self.adjust_following(d)
        if adj.month != d.month:
            return self.adjust_preceding(d)
        return adj

    def add_business_days(self, start: date, business_days: int) -> date:
        """Shift a date by a signed number of UK business days."""
        if business_days == 0:
            return start
        step = 1 if business_days > 0 else -1
        remaining = abs(business_days)
        cur = start
        while remaining > 0:
            cur += timedelta(days=step)
            if self.is_business_day(cur):
                remaining -= 1
        return cur

    def settlement_date(self, trade_date: date, lag_business_days: int = 1) -> date:
        """Compute UK gilt settlement date (standard DMO T+1 London business day)."""
        if lag_business_days < 0:
            raise ValueError("settlement lag_business_days must be non-negative")
        return self.add_business_days(trade_date, lag_business_days)

    def ex_dividend_date(self, coupon_due_date: date, ex_dividend_business_days: int = 7) -> date:
        """Compute UK gilt ex-dividend date (standard DMO 7 UK business days before coupon due date)."""
        if ex_dividend_business_days <= 0:
            return coupon_due_date
        return self.add_business_days(coupon_due_date, -ex_dividend_business_days)

    def business_days_between(self, start: date, end: date) -> int:
        """Count UK business days strictly after start up to and including end."""
        if end == start:
            return 0
        sign = 1 if end > start else -1
        lo, hi = (start, end) if end > start else (end, start)
        count = 0
        cur = lo + timedelta(days=1)
        while cur <= hi:
            if self.is_business_day(cur):
                count += 1
            cur += timedelta(days=1)
        return sign * count


def add_months(d: date, months: int) -> date:
    """Add calendar months while clamping to month-end (e.g., 31 Jan + 6m -> 31 Jul)."""
    total_months = (d.year * 12 + (d.month - 1)) + months
    year = total_months // 12
    month = (total_months % 12) + 1
    # Determine last day of target month
    if month == 12:
        next_month_first = date(year + 1, 1, 1)
    else:
        next_month_first = date(year, month + 1, 1)
    last_day = (next_month_first - timedelta(days=1)).day
    day = min(d.day, last_day)
    return date(year, month, day)


def month_step_for_frequency(frequency: int) -> int:
    """Return number of months per coupon period."""
    if frequency not in (1, 2, 4, 12):
        raise ValueError(f"Unsupported coupon frequency: {frequency}")
    return 12 // frequency
