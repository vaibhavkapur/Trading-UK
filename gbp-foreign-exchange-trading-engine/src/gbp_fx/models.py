from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from enum import Enum
from typing import Dict, List, Optional, Tuple


MONEY_QUANT = Decimal("0.01")
RATE_QUANT_DEFAULT = Decimal("0.00001")
RATE_QUANT_JPY = Decimal("0.001")
UNITS_QUANT = Decimal("1")


def quantize_money(value: Decimal) -> Decimal:
    """Round monetary amounts in account currency (GBP) using banker's rounding."""
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_EVEN)


def quantize_rate(value: Decimal, pair: str) -> Decimal:
    """Round FX rates to market convention (3 dp for JPY pairs, 5 dp otherwise)."""
    q = RATE_QUANT_JPY if pair.endswith("/JPY") or pair.endswith("_JPY") else RATE_QUANT_DEFAULT
    return value.quantize(q, rounding=ROUND_HALF_EVEN)


def quantize_units(value: Decimal) -> Decimal:
    """Round FX base currency units to whole units."""
    return value.quantize(UNITS_QUANT, rounding=ROUND_HALF_EVEN)


def ensure_utc(dt: datetime) -> datetime:
    """Require timezone-aware datetime and normalize to UTC."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValueError(f"Naive datetime is forbidden; UTC-aware timestamp required: {dt!r}")
    return dt.astimezone(timezone.utc)


def parse_utc(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into a UTC-aware datetime."""
    normalized = value.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    return ensure_utc(dt)


def format_utc(dt: datetime) -> str:
    """Format a UTC datetime consistently as ISO-8601 with trailing Z."""
    return ensure_utc(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


class QuoteType(str, Enum):
    """Explicit separation between executable bid/ask prices and indicative reference rates."""

    EXECUTABLE = "EXECUTABLE"
    REFERENCE = "REFERENCE"


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    AMBIGUOUS_PENDING_RECON = "AMBIGUOUS_PENDING_RECON"
    CANCELLED = "CANCELLED"


class SessionName(str, Enum):
    TOKYO = "TOKYO"
    LONDON = "LONDON"
    LONDON_NY_OVERLAP = "LONDON_NY_OVERLAP"
    NEW_YORK = "NEW_YORK"
    ROLLOVER_WINDOW = "ROLLOVER_WINDOW"
    SYDNEY = "SYDNEY"
    WEEKEND_CLOSED = "WEEKEND_CLOSED"


@dataclass(frozen=True)
class CurrencyPair:
    """Canonical FX currency pair specification with base/quote conventions."""

    symbol: str
    base: str
    quote: str
    pip_size: Decimal
    price_decimals: int
    margin_rate: Decimal
    min_order_units: Decimal = Decimal("1000")

    def __post_init__(self) -> None:
        if f"{self.base}/{self.quote}" != self.symbol:
            raise ValueError(f"Symbol {self.symbol} inconsistent with {self.base}/{self.quote}")
        if self.pip_size <= Decimal("0"):
            raise ValueError("pip_size must be positive")
        if not (Decimal("0") < self.margin_rate <= Decimal("1")):
            raise ValueError("margin_rate must be in (0, 1]")


SUPPORTED_PAIRS: Dict[str, CurrencyPair] = {
    "GBP/USD": CurrencyPair(
        symbol="GBP/USD",
        base="GBP",
        quote="USD",
        pip_size=Decimal("0.0001"),
        price_decimals=5,
        margin_rate=Decimal("0.0333"),  # 30:1 FCA major pair margin requirement
    ),
    "EUR/GBP": CurrencyPair(
        symbol="EUR/GBP",
        base="EUR",
        quote="GBP",
        pip_size=Decimal("0.0001"),
        price_decimals=5,
        margin_rate=Decimal("0.0333"),
    ),
    "GBP/JPY": CurrencyPair(
        symbol="GBP/JPY",
        base="GBP",
        quote="JPY",
        pip_size=Decimal("0.01"),
        price_decimals=3,
        margin_rate=Decimal("0.0333"),
    ),
    "EUR/USD": CurrencyPair(
        symbol="EUR/USD",
        base="EUR",
        quote="USD",
        pip_size=Decimal("0.0001"),
        price_decimals=5,
        margin_rate=Decimal("0.0333"),
    ),
    "USD/JPY": CurrencyPair(
        symbol="USD/JPY",
        base="USD",
        quote="JPY",
        pip_size=Decimal("0.01"),
        price_decimals=3,
        margin_rate=Decimal("0.0333"),
    ),
    "EUR/JPY": CurrencyPair(
        symbol="EUR/JPY",
        base="EUR",
        quote="JPY",
        pip_size=Decimal("0.01"),
        price_decimals=3,
        margin_rate=Decimal("0.0333"),
    ),
}


def get_pair_spec(symbol: str) -> CurrencyPair:
    canonical = symbol.replace("_", "/").upper()
    if canonical not in SUPPORTED_PAIRS:
        raise ValueError(f"Unsupported currency pair: {symbol}")
    return SUPPORTED_PAIRS[canonical]


@dataclass(frozen=True)
class DataProvenance:
    """Dataset lineage, licence, revision, and adjustment metadata."""

    source: str
    as_of_utc: datetime
    revision: str
    licence: str
    adjustment_convention: str
    quote_type: QuoteType
    is_synthetic: bool = True


@dataclass(frozen=True)
class FXCandle:
    """UTC-timestamped FX bid/ask candle with explicit executable vs. reference tag."""

    pair: str
    timestamp_utc: datetime
    bid_open: Decimal
    bid_high: Decimal
    bid_low: Decimal
    bid_close: Decimal
    ask_open: Decimal
    ask_high: Decimal
    ask_low: Decimal
    ask_close: Decimal
    quote_type: QuoteType = QuoteType.EXECUTABLE
    source: str = "synthetic_fx_v1"
    revision: str = "r1"
    licence: str = "SYNTHETIC-CC0-1.0"
    is_missing: bool = False

    @property
    def mid_open(self) -> Decimal:
        return (self.bid_open + self.ask_open) / Decimal("2")

    @property
    def mid_close(self) -> Decimal:
        return (self.bid_close + self.ask_close) / Decimal("2")

    @property
    def spread_open(self) -> Decimal:
        return self.ask_open - self.bid_open

    @property
    def spread_close(self) -> Decimal:
        return self.ask_close - self.bid_close

    def spread_pips_open(self) -> Decimal:
        spec = get_pair_spec(self.pair)
        return self.spread_open / spec.pip_size

    def spread_pips_close(self) -> Decimal:
        spec = get_pair_spec(self.pair)
        return self.spread_close / spec.pip_size


@dataclass(frozen=True)
class FXQuote:
    """Point-in-time FX bid/ask snapshot used for execution and valuation."""

    pair: str
    timestamp_utc: datetime
    bid: Decimal
    ask: Decimal
    quote_type: QuoteType = QuoteType.EXECUTABLE
    source: str = "synthetic_fx_v1"

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @property
    def is_executable(self) -> bool:
        return self.quote_type == QuoteType.EXECUTABLE


@dataclass(frozen=True)
class ReferenceRate:
    """Non-executable indicative/fixing rate (e.g., BoE daily 16:00 London fixing)."""

    pair: str
    timestamp_utc: datetime
    rate: Decimal
    source: str
    revision: str
    licence: str
    quote_type: QuoteType = QuoteType.REFERENCE


@dataclass(frozen=True)
class SignalOutput:
    """Strictly causal strategy signal generated at bar close for next-bar execution."""

    pair: str
    signal_timestamp_utc: datetime
    strategy: str
    direction: int  # -1 short, 0 flat, +1 long
    strength: Decimal  # normalized conviction in [-1, 1]
    realized_vol_ann: Decimal
    target_units: Decimal
    reason: str = ""


@dataclass(frozen=True)
class OrderIntent:
    """Execution intent with correlation ID for end-to-end auditability."""

    client_order_id: str
    correlation_id: str
    pair: str
    side: OrderSide
    units: Decimal  # positive base-currency units
    timestamp_utc: datetime
    strategy: str
    reduce_only: bool = False
    reason: str = ""


@dataclass(frozen=True)
class FillRecord:
    """Executed FX fill with exact Decimal pricing, spread cost, and GBP conversion."""

    fill_id: str
    client_order_id: str
    correlation_id: str
    pair: str
    side: OrderSide
    units: Decimal  # positive executed base units
    execution_price: Decimal
    mid_price: Decimal
    spread_cost_gbp: Decimal
    slippage_cost_gbp: Decimal
    realized_pnl_gbp: Decimal
    timestamp_utc: datetime
    session: SessionName
    quote_source: str


@dataclass(frozen=True)
class RolloverEvent:
    """Tom-next financing/rollover event applied at 17:00 America/New_York."""

    timestamp_utc: datetime
    pair: str
    units: Decimal  # signed position units at rollover
    multiplier: int  # 1 normal weekday, 3 Wednesday triple rollover
    annual_rate_diff: Decimal
    broker_markup_bps: Decimal
    rollover_pnl_gbp: Decimal
    correlation_id: str


@dataclass
class Position:
    """Open spot FX position in a currency pair."""

    pair: str
    units: Decimal = Decimal("0")  # positive = long base / short quote, negative = short base / long quote
    avg_entry_price: Decimal = Decimal("0")
    cumulative_rollover_gbp: Decimal = Decimal("0")
    cumulative_spread_gbp: Decimal = Decimal("0")

    @property
    def is_open(self) -> bool:
        return self.units != Decimal("0")


@dataclass(frozen=True)
class CurrencyExposure:
    """Net currency-level exposure across all open FX pairs."""

    currency: str
    native_amount: Decimal
    gbp_equivalent: Decimal


@dataclass(frozen=True)
class PortfolioSnapshot:
    """Point-in-time mark-to-market snapshot of the GBP FX account."""

    timestamp_utc: datetime
    cash_gbp: Decimal
    unrealized_pnl_gbp: Decimal
    equity_gbp: Decimal
    used_margin_gbp: Decimal
    free_margin_gbp: Decimal
    margin_level_pct: Optional[Decimal]
    gross_exposure_gbp: Decimal
    net_gbp_exposure: Decimal
    drawdown_pct: Decimal
    circuit_breaker_active: bool
    currency_exposures: Tuple[CurrencyExposure, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class RiskDecision:
    """Outcome of pre-trade and operational risk checks."""

    allowed: bool
    code: str
    message: str
    correlation_id: str
    timestamp_utc: datetime
    adjusted_units: Optional[Decimal] = None


@dataclass(frozen=True)
class ReconciliationResult:
    """Result of reconciling an ambiguous order before permitting a retry."""

    client_order_id: str
    correlation_id: str
    allow_retry: bool
    venue_status: str
    venue_fill_id: Optional[str]
    message: str
