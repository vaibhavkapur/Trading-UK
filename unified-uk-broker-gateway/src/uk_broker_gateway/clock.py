"""UTC clock abstractions for deterministic simulation, staleness checks, and testing."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol


class Clock(Protocol):
    """Provides timezone-aware UTC timestamps."""

    def now_utc(self) -> datetime: ...


class SystemClock:
    """Wall-clock UTC time source."""

    def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)


class ManualClock:
    """Deterministic controllable UTC clock for tests and offline demos."""

    def __init__(self, initial: datetime | None = None) -> None:
        if initial is None:
            initial = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
        if initial.tzinfo is None:
            raise ValueError("ManualClock requires a timezone-aware UTC datetime.")
        self._now = initial.astimezone(timezone.utc)

    def now_utc(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now

    def set(self, dt: datetime) -> datetime:
        if dt.tzinfo is None:
            raise ValueError("ManualClock requires a timezone-aware UTC datetime.")
        self._now = dt.astimezone(timezone.utc)
        return self._now


def format_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC string."""
    if dt.tzinfo is None:
        raise ValueError("Naive datetimes are forbidden; timestamps must be UTC-aware.")
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into an aware UTC datetime."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must include timezone offset or 'Z': {value!r}")
    return dt.astimezone(timezone.utc)
