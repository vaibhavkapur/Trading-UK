"""Exact Decimal money arithmetic, UTC timestamp validation, and canonical hashing."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, ROUND_HALF_UP
from typing import Any, Dict, Mapping, Union

from portfolio_engine.errors import ValidationError

DecimalLike = Union[Decimal, int, str]

ZERO = Decimal("0")
ONE = Decimal("1")

DEFAULT_CURRENCY_SCALES: Dict[str, int] = {
    "GBP": 2,
    "USD": 2,
    "EUR": 2,
    "CHF": 2,
    "CAD": 2,
    "AUD": 2,
    "SGD": 2,
    "HKD": 2,
    "JPY": 0,
}

ROUNDING_MODES: Dict[str, str] = {
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_HALF_UP": ROUND_HALF_UP,
}


def to_decimal(value: DecimalLike, field_name: str = "value") -> Decimal:
    """Convert an exact Decimal, int, or numeric string to Decimal; reject floats."""
    if isinstance(value, bool):
        raise ValidationError(f"{field_name} cannot be a boolean")
    if isinstance(value, float):
        raise ValidationError(
            f"{field_name} must be Decimal, int, or str; raw float {value!r} is disallowed"
        )
    if isinstance(value, Decimal):
        dec = value
    else:
        try:
            dec = Decimal(str(value).strip())
        except (InvalidOperation, ValueError) as exc:
            raise ValidationError(f"Invalid decimal for {field_name}: {value!r}") from exc
    if not dec.is_finite():
        raise ValidationError(f"{field_name} must be finite, got {value!r}")
    return dec


def normalize_currency(currency: str) -> str:
    """Validate and normalize an ISO-4217 3-letter currency code."""
    if not isinstance(currency, str):
        raise ValidationError(f"Currency must be a string, got {type(currency).__name__}")
    code = currency.strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise ValidationError(f"Currency must be a 3-letter ISO code, got {currency!r}")
    return code


def currency_scale(
    currency: str, scales: Mapping[str, int] = DEFAULT_CURRENCY_SCALES
) -> int:
    """Return minor-unit decimal places for a currency (defaults to 2)."""
    code = normalize_currency(currency)
    return int(scales.get(code, 2))


def quantize_money(
    amount: Decimal,
    currency: str,
    scales: Mapping[str, int] = DEFAULT_CURRENCY_SCALES,
    rounding: str = ROUND_HALF_EVEN,
) -> Decimal:
    """Quantize a monetary Decimal to its currency minor-unit precision."""
    scale = currency_scale(currency, scales)
    quantum = Decimal(1) if scale == 0 else Decimal(f"1e-{scale}")
    result = amount.quantize(quantum, rounding=rounding)
    return ZERO.quantize(quantum) if result == ZERO else result


def quantize_internal(
    value: Decimal,
    scale: int = 10,
    rounding: str = ROUND_HALF_EVEN,
) -> Decimal:
    """Quantize an internal rate, unit cost, or quantity to fixed internal scale."""
    quantum = Decimal(1) if scale == 0 else Decimal(f"1e-{scale}")
    result = value.quantize(quantum, rounding=rounding)
    return ZERO.quantize(quantum) if result == ZERO else result


def parse_utc_timestamp(value: Union[str, datetime], field_name: str = "timestamp") -> datetime:
    """Parse an ISO-8601 string or datetime and require an explicit timezone (converted to UTC)."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            dt = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValidationError(f"Invalid ISO-8601 {field_name}: {value!r}") from exc
    else:
        raise ValidationError(f"{field_name} must be datetime or ISO-8601 string")

    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValidationError(
            f"{field_name} must be timezone-aware (UTC/offset required), got naive {value!r}"
        )
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical UTC ISO-8601 with trailing Z."""
    utc_dt = parse_utc_timestamp(dt)
    return utc_dt.isoformat().replace("+00:00", "Z")


def _json_default(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return format(obj.normalize(), "f") if obj != ZERO else "0"
    if isinstance(obj, datetime):
        return format_utc(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def canonical_json(payload: Any) -> str:
    """Produce deterministic canonical JSON for hashing and idempotency checks."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=_json_default)


def canonical_sha256(payload: Any) -> str:
    """Compute a deterministic SHA-256 hex digest over a canonicalized payload."""
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
