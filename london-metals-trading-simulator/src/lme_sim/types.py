"""Core scalar types, exact Decimal helpers, enums, and UTC timestamp utilities."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_EVEN, ROUND_HALF_UP
from enum import Enum
from typing import Union

MONEY_QUANT = Decimal("0.01")
MONEY_ROUNDING = ROUND_HALF_EVEN
TONNE_QUANT = Decimal("0.0001")

DecimalInput = Union[Decimal, int, str]


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is OrderSide.BUY else -1


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class SpreadStrategy(str, Enum):
    """LME-inspired calendar spread direction.

    BORROW: Buy near prompt, Sell far prompt (+Q near, -Q far).
    LEND:   Sell near prompt, Buy far prompt (-Q near, +Q far).
    """

    BORROW = "BORROW"
    LEND = "LEND"


class OrderStatus(str, Enum):
    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    UNFILLED = "UNFILLED"
    REJECTED = "REJECTED"
    DUPLICATE_RECONCILED = "DUPLICATE_RECONCILED"


class AlertSeverity(str, Enum):
    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


def to_decimal(value: DecimalInput, field_name: str = "value") -> Decimal:
    """Convert int, str, or Decimal into an exact Decimal; rejects raw floats."""
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must not be a boolean")
    if isinstance(value, float):
        raise TypeError(
            f"{field_name} must be Decimal, int, or str to preserve exact arithmetic (got float)"
        )
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"{field_name} must be finite")
        return value
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal for {field_name}: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return dec


def quantize_money(amount: Decimal) -> Decimal:
    """Quantize currency amounts to 2 decimal places using ROUND_HALF_EVEN."""
    return amount.quantize(MONEY_QUANT, rounding=MONEY_ROUNDING)


def quantize_tick(price: Decimal, tick_size: Decimal, rounding: str = ROUND_HALF_EVEN) -> Decimal:
    """Snap a price to the nearest valid contract tick increment."""
    if tick_size <= Decimal("0"):
        raise ValueError("tick_size must be positive")
    ticks = (price / tick_size).quantize(Decimal("1"), rounding=rounding)
    return (ticks * tick_size).quantize(tick_size)


def parse_utc_timestamp(value: Union[str, datetime]) -> datetime:
    """Parse an ISO-8601 UTC timestamp (must be timezone-aware UTC)."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValueError("Timestamp must be timezone-aware UTC")
        return value.astimezone(timezone.utc)
    if not isinstance(value, str):
        raise TypeError(f"Expected ISO-8601 string or datetime, got {type(value).__name__}")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must include explicit UTC timezone offset: {value!r}")
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC with Z suffix."""
    utc_dt = parse_utc_timestamp(dt)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_date(value: Union[str, date]) -> date:
    """Parse YYYY-MM-DD into a calendar date."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


__all__ = [
    "MONEY_QUANT",
    "MONEY_ROUNDING",
    "TONNE_QUANT",
    "ROUND_DOWN",
    "ROUND_HALF_EVEN",
    "ROUND_HALF_UP",
    "OrderSide",
    "OrderType",
    "SpreadStrategy",
    "OrderStatus",
    "AlertSeverity",
    "to_decimal",
    "quantize_money",
    "quantize_tick",
    "parse_utc_timestamp",
    "format_utc_timestamp",
    "parse_iso_date",
]
