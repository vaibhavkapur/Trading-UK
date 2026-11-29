"""Deterministic UTC clock helpers for reproducible simulations and replays."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Optional


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into an aware UTC datetime."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Timestamp must be a non-empty ISO-8601 UTC string")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError(f"Naive timestamps are forbidden; explicit UTC timezone required: {value!r}")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format an aware datetime in canonical ISO-8601 UTC with trailing 'Z'."""
    if dt.tzinfo is None:
        raise ValueError("Cannot format naive datetime as UTC")
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Clock:
    """Clock abstraction allowing deterministic replay or wall-clock UTC time."""

    def __init__(self, fixed_utc: Optional[datetime] = None) -> None:
        if fixed_utc is not None and fixed_utc.tzinfo is None:
            raise ValueError("fixed_utc must be timezone-aware")
        self._fixed = fixed_utc.astimezone(timezone.utc) if fixed_utc is not None else None

    @classmethod
    def from_iso(cls, iso_utc: str) -> "Clock":
        return cls(fixed_utc=parse_utc(iso_utc))

    def now(self) -> datetime:
        if self._fixed is not None:
            return self._fixed
        return datetime.now(timezone.utc)

    def now_iso(self) -> str:
        return format_utc(self.now())

    def advance(self, seconds: int) -> datetime:
        if self._fixed is None:
            raise RuntimeError("Cannot advance a live wall clock")
        self._fixed = self._fixed + timedelta(seconds=seconds)
        return self._fixed
