"""Deterministic UTC clock utilities for live, simulated, and replayed sessions."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone


def ensure_utc(dt: datetime) -> datetime:
    """Normalize any datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string (supporting trailing 'Z')."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    return ensure_utc(datetime.fromisoformat(normalized))


def format_utc(dt: datetime) -> str:
    """Format a datetime in canonical ISO-8601 UTC with 'Z' suffix."""
    return ensure_utc(dt).isoformat().replace("+00:00", "Z")


class Clock(ABC):
    """Abstract clock interface for deterministic testing and replay."""

    @abstractmethod
    def now(self) -> datetime:
        """Return the current UTC timestamp."""


class SystemClock(Clock):
    """Wall-clock UTC time provider."""

    def now(self) -> datetime:
        return datetime.now(timezone.utc)


class FakeClock(Clock):
    """Controllable UTC clock for deterministic tests and recorded replays."""

    def __init__(self, initial: datetime | str | None = None) -> None:
        if initial is None:
            self._now = datetime(2026, 10, 15, 9, 0, 0, tzinfo=timezone.utc)
        elif isinstance(initial, str):
            self._now = parse_utc(initial)
        else:
            self._now = ensure_utc(initial)

    def now(self) -> datetime:
        return self._now

    def set(self, ts: datetime | str) -> datetime:
        self._now = parse_utc(ts) if isinstance(ts, str) else ensure_utc(ts)
        return self._now

    def advance(self, seconds: float) -> datetime:
        self._now = self._now + timedelta(seconds=seconds)
        return self._now
