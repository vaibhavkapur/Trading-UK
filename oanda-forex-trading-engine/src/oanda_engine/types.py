"""Core decimal, timestamp, secret, enum, and exception primitives."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from enum import Enum
from typing import Union

DecimalLike = Union[Decimal, int, str]

MONEY_QUANT = Decimal("0.0001")
DISPLAY_MONEY_QUANT = Decimal("0.01")
PIP_QUANT = Decimal("0.01")
RATE_QUANT = Decimal("0.0000001")
PCT_QUANT = Decimal("0.01")


def to_decimal(value: DecimalLike) -> Decimal:
    """Convert an int, str, or Decimal into an exact Decimal (rejects floats)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool) or isinstance(value, float):
        raise TypeError(
            f"Exact Decimal, int, or str required for financial values; got {type(value).__name__}"
        )
    try:
        return Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal value: {value!r}") from exc


def round_money(value: Decimal, places: Decimal = MONEY_QUANT) -> Decimal:
    """Round monetary amounts using banker's rounding (ROUND_HALF_EVEN)."""
    return value.quantize(places, rounding=ROUND_HALF_EVEN)


def round_price(value: Decimal, display_precision: int) -> Decimal:
    """Quantize a quote price to the instrument's displayPrecision."""
    quantum = Decimal("1").scaleb(-display_precision)
    return value.quantize(quantum, rounding=ROUND_HALF_EVEN)


def round_pips(value: Decimal) -> Decimal:
    """Round pip measurements to 2 decimal places (1/100th of a pip)."""
    return value.quantize(PIP_QUANT, rounding=ROUND_HALF_EVEN)


def parse_rfc3339(ts: Union[str, datetime]) -> datetime:
    """Parse OANDA RFC3339/nanosecond UTC timestamps into timezone-aware UTC datetimes."""
    if isinstance(ts, datetime):
        if ts.tzinfo is None:
            return ts.replace(tzinfo=timezone.utc)
        return ts.astimezone(timezone.utc)
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    if "." in raw:
        main, rest = raw.split(".", 1)
        sign_idx = -1
        for ch in ("+", "-"):
            idx = rest.find(ch)
            if idx != -1:
                sign_idx = idx
                break
        if sign_idx != -1:
            frac = rest[:sign_idx]
            tz_part = rest[sign_idx:]
        else:
            frac = rest
            tz_part = "+00:00"
        # Python datetime supports up to 6 fractional digits (microseconds)
        frac = (frac[:6]).ljust(6, "0")
        raw = f"{main}.{frac}{tz_part}"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_rfc3339(dt: datetime) -> str:
    """Format a datetime as UTC RFC3339 with microsecond precision."""
    utc_dt = parse_rfc3339(dt)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class SecretToken:
    """Wrapper around bearer tokens that prevents accidental logging or serialization."""

    def __init__(self, value: str) -> None:
        self._value = value.strip()

    def reveal(self) -> str:
        """Return the underlying secret solely for Authorization headers."""
        return self._value

    def is_set(self) -> bool:
        return bool(self._value)

    def __repr__(self) -> str:
        return "SecretToken(***REDACTED***)"

    def __str__(self) -> str:
        return "***REDACTED***"

    def __bool__(self) -> bool:
        return self.is_set()


class AccountMode(str, Enum):
    NETTING = "netting"
    HEDGING = "hedging"


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"


class TimeInForce(str, Enum):
    FOK = "FOK"
    IOC = "IOC"
    GTC = "GTC"


class StreamState(str, Enum):
    DISCONNECTED = "DISCONNECTED"
    RECOVERING = "RECOVERING"
    CONNECTED = "CONNECTED"
    STALE_HEARTBEAT = "STALE_HEARTBEAT"


class OrderStatus(str, Enum):
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    PENDING = "PENDING"
    ALREADY_FILLED = "ALREADY_FILLED"


class EngineError(Exception):
    """Base error for OANDA practice trading engine."""


class ConfigurationError(EngineError):
    """Raised on invalid or unsafe (e.g., live endpoint) configuration."""


class LiveEndpointForbiddenError(ConfigurationError):
    """Raised whenever a live OANDA host or live environment is requested."""


class TransportError(EngineError):
    """Raised on REST or HTTP streaming transport failures."""


class StreamDisconnectedError(TransportError):
    """Raised when an active HTTP stream disconnects unexpectedly."""


class InstrumentNotFoundError(EngineError):
    """Raised when an instrument is absent from the discovered catalog."""


class ConversionError(EngineError):
    """Raised when an FX currency conversion path cannot be resolved."""


class OrderRejectedError(EngineError):
    """Raised when pre-trade controls reject an order intent."""

    def __init__(self, code: str, message: str, correlation_id: str = "") -> None:
        self.code = code
        self.message = message
        self.correlation_id = correlation_id
        super().__init__(f"[{code}] {message}")
