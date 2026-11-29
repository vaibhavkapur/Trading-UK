"""Simplified LME-inspired prompt-date calendar (London synthetic business days).

Simplified rules modeled:
- Cash prompt date: T+2 business days from valuation date.
- Daily prompt dates: every London business day from Cash out to 3M (inclusive).
- Weekly prompt dates: Wednesdays (adjusted to previous/next business day if holiday)
  from strictly after 3M out to 6M (inclusive).
- Monthly prompt dates: 3rd Wednesday of each month (adjusted to business day if holiday)
  from strictly after 6M out to 15M (inclusive).

This is a simplified educational/engineering calendar and does not replicate every
LME ring/clearing holiday edge case (such as US USD-settlement holiday interactions).
"""

from __future__ import annotations

import calendar as pycal
import json
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, List, Optional

from .types import parse_iso_date


@dataclass(frozen=True)
class PromptValidationResult:
    valid: bool
    prompt_date: date
    reason: str
    tenor_bucket: Optional[str] = None


class PromptCalendar:
    """London synthetic business-day and LME-inspired prompt-date calendar."""

    def __init__(
        self,
        holidays: Iterable[date],
        calendar_name: str = "LONDON_SYNTHETIC",
        provenance: Optional[Dict[str, str]] = None,
    ) -> None:
        self.holidays: FrozenSet[date] = frozenset(parse_iso_date(h) for h in holidays)
        self.calendar_name = calendar_name
        self.provenance: Dict[str, str] = dict(provenance or {})

    @classmethod
    def from_json_file(cls, path: Path) -> "PromptCalendar":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        holidays = [parse_iso_date(d) for d in payload.get("holidays", [])]
        return cls(
            holidays=holidays,
            calendar_name=payload.get("calendar_name", "LONDON_SYNTHETIC"),
            provenance=payload.get("provenance"),
        )

    def is_business_day(self, d: date) -> bool:
        d = parse_iso_date(d)
        return d.weekday() < 5 and d not in self.holidays

    def add_business_days(self, start: date, n: int) -> date:
        current = parse_iso_date(start)
        if n == 0:
            return current
        step = 1 if n > 0 else -1
        remaining = abs(n)
        while remaining > 0:
            current += timedelta(days=step)
            if self.is_business_day(current):
                remaining -= 1
        return current

    def next_business_day(self, d: date) -> date:
        current = parse_iso_date(d)
        while not self.is_business_day(current):
            current += timedelta(days=1)
        return current

    def previous_business_day(self, d: date) -> date:
        current = parse_iso_date(d)
        while not self.is_business_day(current):
            current -= timedelta(days=1)
        return current

    def modified_following(self, d: date) -> date:
        """Roll forward to next business day unless that crosses month-end, else roll back."""
        d = parse_iso_date(d)
        if self.is_business_day(d):
            return d
        fwd = self.next_business_day(d)
        if fwd.month == d.month:
            return fwd
        return self.previous_business_day(d)

    @staticmethod
    def add_calendar_months(start: date, months: int) -> date:
        start = parse_iso_date(start)
        total_months = (start.year * 12 + (start.month - 1)) + months
        year, month_zero = divmod(total_months, 12)
        month = month_zero + 1
        last_day = pycal.monthrange(year, month)[1]
        return date(year, month, min(start.day, last_day))

    def cash_date(self, valuation_date: date) -> date:
        """T+2 London business days."""
        return self.add_business_days(valuation_date, 2)

    def three_month_date(self, valuation_date: date) -> date:
        """3 calendar months from valuation date, adjusted with modified following."""
        raw = self.add_calendar_months(valuation_date, 3)
        return self.modified_following(raw)

    def six_month_date(self, valuation_date: date) -> date:
        raw = self.add_calendar_months(valuation_date, 6)
        return self.modified_following(raw)

    def max_prompt_date(self, valuation_date: date, max_months: int = 15) -> date:
        raw = self.add_calendar_months(valuation_date, max_months)
        return self.modified_following(raw)

    def third_wednesday(self, year: int, month: int) -> date:
        """Return the 3rd Wednesday of (year, month), adjusted if holiday."""
        first_day = date(year, month, 1)
        days_until_wed = (2 - first_day.weekday()) % 7
        first_wed = first_day + timedelta(days=days_until_wed)
        third_wed = first_wed + timedelta(days=14)
        return self.modified_following(third_wed)

    def weekly_prompt_dates(self, valuation_date: date) -> List[date]:
        """All valid weekly Wednesday prompt dates strictly after 3M up to 6M."""
        three_m = self.three_month_date(valuation_date)
        six_m = self.six_month_date(valuation_date)
        dates: List[date] = []
        cursor = three_m + timedelta(days=1)
        while cursor <= six_m:
            if cursor.weekday() == 2:  # Wednesday
                adj = self.modified_following(cursor)
                if three_m < adj <= six_m and (not dates or dates[-1] != adj):
                    dates.append(adj)
            cursor += timedelta(days=1)
        return dates

    def monthly_prompt_dates(self, valuation_date: date, max_months: int = 15) -> List[date]:
        """All valid 3rd-Wednesday monthly prompt dates strictly after 6M up to max_months."""
        six_m = self.six_month_date(valuation_date)
        max_d = self.max_prompt_date(valuation_date, max_months=max_months)
        dates: List[date] = []
        for offset in range(6, max_months + 2):
            anchor = self.add_calendar_months(valuation_date, offset)
            tw = self.third_wednesday(anchor.year, anchor.month)
            if six_m < tw <= max_d and tw not in dates:
                dates.append(tw)
        return sorted(dates)

    def standard_tenor_prompts(self, valuation_date: date) -> Dict[str, date]:
        """Canonical benchmark prompt dates used for forward-curve generation."""
        val = parse_iso_date(valuation_date)
        tenors: Dict[str, date] = {
            "CASH": self.cash_date(val),
            "1M": self.modified_following(self.add_calendar_months(val, 1)),
            "2M": self.modified_following(self.add_calendar_months(val, 2)),
            "3M": self.three_month_date(val),
        }
        weekly = self.weekly_prompt_dates(val)
        if weekly:
            tenors["6M"] = weekly[-1]
        else:
            tenors["6M"] = self.six_month_date(val)

        monthly = self.monthly_prompt_dates(val, max_months=15)
        for label, target_m in (("9M", 9), ("12M", 12)):
            target = self.add_calendar_months(val, target_m)
            if monthly:
                closest = min(monthly, key=lambda d: abs((d - target).days))
                tenors[label] = closest
        return tenors

    def validate_prompt_date(
        self,
        prompt_date: date,
        valuation_date: date,
        max_months: int = 15,
    ) -> PromptValidationResult:
        """Validate whether prompt_date is tradable on valuation_date."""
        d = parse_iso_date(prompt_date)
        val = parse_iso_date(valuation_date)

        if d.weekday() >= 5:
            return PromptValidationResult(False, d, f"{d.isoformat()} is a weekend")
        if d in self.holidays:
            return PromptValidationResult(
                False, d, f"{d.isoformat()} is a {self.calendar_name} bank holiday"
            )

        cash = self.cash_date(val)
        if d < cash:
            return PromptValidationResult(
                False,
                d,
                f"{d.isoformat()} is earlier than Cash T+2 prompt date {cash.isoformat()}",
            )

        three_m = self.three_month_date(val)
        if d <= three_m:
            bucket = "CASH" if d == cash else ("3M" if d == three_m else "DAILY_0_3M")
            return PromptValidationResult(True, d, "Valid daily prompt date", bucket)

        six_m = self.six_month_date(val)
        if d <= six_m:
            valid_weekly = set(self.weekly_prompt_dates(val))
            if d in valid_weekly:
                return PromptValidationResult(True, d, "Valid weekly Wednesday prompt date", "WEEKLY_3_6M")
            return PromptValidationResult(
                False,
                d,
                f"{d.isoformat()} is between 3M and 6M but is not a valid weekly Wednesday prompt date",
            )

        max_d = self.max_prompt_date(val, max_months=max_months)
        if d <= max_d:
            valid_monthly = set(self.monthly_prompt_dates(val, max_months=max_months))
            if d in valid_monthly:
                return PromptValidationResult(
                    True, d, "Valid 3rd-Wednesday monthly prompt date", "MONTHLY_6_15M"
                )
            return PromptValidationResult(
                False,
                d,
                f"{d.isoformat()} is beyond 6M but is not a valid 3rd-Wednesday monthly prompt date",
            )

        return PromptValidationResult(
            False,
            d,
            f"{d.isoformat()} exceeds maximum supported prompt horizon {max_d.isoformat()}",
        )
