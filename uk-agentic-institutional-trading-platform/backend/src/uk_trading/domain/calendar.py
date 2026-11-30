"""Versioned synthetic market calendar.

This is NOT an authoritative exchange calendar. It exists so session checks,
London presentation times and DST handling are explicit and testable.
Timestamps are UTC internally; ``Europe/London`` is used only for session
boundaries and presentation.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Dict, FrozenSet
from zoneinfo import ZoneInfo

from uk_trading.domain.errors import ValidationFailure

LONDON = ZoneInfo("Europe/London")


@dataclass(frozen=True)
class MarketCalendar:
    calendar_id: str
    version: str
    timezone_name: str
    open_local: time
    close_local: time
    holidays: FrozenSet[date]

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    def local(self, moment: datetime) -> datetime:
        if moment.tzinfo is None:
            raise ValidationFailure("calendar checks require a timezone-aware timestamp")
        return moment.astimezone(self.tz)

    def is_trading_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays

    def is_open(self, moment: datetime) -> bool:
        local = self.local(moment)
        if not self.is_trading_day(local.date()):
            return False
        return self.open_local <= local.time() < self.close_local

    def session_utc(self, day: date) -> Dict[str, datetime]:
        """Session open/close for a local trading day, expressed in UTC."""
        if not self.is_trading_day(day):
            raise ValidationFailure(f"{day.isoformat()} is not a trading day in {self.calendar_id}")
        open_dt = datetime.combine(day, self.open_local, tzinfo=self.tz)
        close_dt = datetime.combine(day, self.close_local, tzinfo=self.tz)
        return {"open": open_dt.astimezone(timezone.utc), "close": close_dt.astimezone(timezone.utc)}


XLON_SYNTHETIC_2026 = MarketCalendar(
    calendar_id="XLON-SYNTHETIC-2026",
    version="2026.1-synthetic",
    timezone_name="Europe/London",
    open_local=time(8, 0),
    close_local=time(16, 30),
    # Illustrative closures only; verify against the venue before any real use.
    holidays=frozenset({
        date(2026, 1, 1), date(2026, 4, 3), date(2026, 4, 6), date(2026, 5, 4),
        date(2026, 5, 25), date(2026, 8, 31), date(2026, 12, 25), date(2026, 12, 28),
    }),
)

CALENDARS = {XLON_SYNTHETIC_2026.calendar_id: XLON_SYNTHETIC_2026}


def get_calendar(calendar_id: str) -> MarketCalendar:
    try:
        return CALENDARS[calendar_id]
    except KeyError as exc:
        raise ValidationFailure(f"unknown market calendar {calendar_id!r}") from exc


def london_display(moment: datetime) -> str:
    """Presentation-only London time, e.g. ``27 Nov 2026 09:30 GMT``."""
    if moment.tzinfo is None:
        raise ValidationFailure("naive timestamps cannot be displayed")
    local = moment.astimezone(LONDON)
    return local.strftime("%d %b %Y %H:%M %Z")
