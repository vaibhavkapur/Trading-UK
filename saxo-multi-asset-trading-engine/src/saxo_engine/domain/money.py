"""Exact Decimal arithmetic, rounding rules, and UTC timestamp semantics.

Rounding policy:
- Monetary balances, cash flows, and P&L valuations use ``ROUND_HALF_EVEN`` to 2 decimal places
  (``0.01``) unless a currency specifies a different scale.
- Instrument prices must be exact integer multiples of the instrument's ``tick_size``.
- All timestamps are timezone-aware UTC (``datetime.timezone.utc``) serialized as ISO-8601
  with trailing ``Z`` (RFC 3339).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from typing import Callable, Union

MONEY_QUANT = Decimal("0.01")
FX_RATE_QUANT = Decimal("0.000001")
ZERO = Decimal("0")

DecimalLike = Union[Decimal, str, int]
Clock = Callable[[], datetime]


def to_decimal(value: DecimalLike, *, field_name: str = "value") -> Decimal:
    """Convert a string, int, or Decimal to exact Decimal; rejects floats to prevent binary drift."""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} cannot be a boolean")
    if isinstance(value, float):
        raise TypeError(
            f"{field_name} must be Decimal, str, or int (got float {value!r}); "
            "pass exact decimal strings to avoid floating-point rounding artifacts"
        )
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{field_name} must be finite")
        return value
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal for {field_name}: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return dec


def round_money(amount: Decimal, quant: Decimal = MONEY_QUANT) -> Decimal:
    """Round a monetary amount using banker's rounding (ROUND_HALF_EVEN)."""
    return amount.quantize(quant, rounding=ROUND_HALF_EVEN)


def is_multiple_of_increment(value: Decimal, increment: Decimal) -> bool:
    """Return True if value is an exact integer multiple of increment."""
    if increment <= ZERO:
        raise ValueError("increment must be positive")
    return (value % increment) == ZERO


def utc_now() -> datetime:
    """Return current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime) -> datetime:
    """Validate and normalize a datetime to UTC."""
    if dt.tzinfo is None:
        raise ValueError("Naive datetimes are forbidden; supply timezone-aware UTC datetime")
    return dt.astimezone(timezone.utc)


def parse_utc_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 / RFC-3339 UTC timestamp string into a UTC-aware datetime."""
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    return ensure_utc(dt)


def format_utc_timestamp(dt: datetime) -> str:
    """Format a UTC-aware datetime as RFC-3339 string with Z suffix."""
    utc_dt = ensure_utc(dt)
    return utc_dt.isoformat().replace("+00:00", "Z")


class ManualClock:
    """Deterministic controllable UTC clock for replay and testing."""

    def __init__(self, current: datetime) -> None:
        self._current = ensure_utc(current)

    def __call__(self) -> datetime:
        return self._current

    def set(self, dt: datetime) -> None:
        self._current = ensure_utc(dt)

    def advance_seconds(self, seconds: float) -> datetime:
        from datetime import timedelta

        self._current = self._current + timedelta(seconds=seconds)
        return self._current
