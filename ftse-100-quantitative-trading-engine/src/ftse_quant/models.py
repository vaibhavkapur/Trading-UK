"""Core immutable domain models for the FTSE 100 Quantitative Trading Engine.

Monetary values, prices, share quantities, and cost components use exact
``decimal.Decimal`` arithmetic with explicit ``GBP`` currency semantics and
documented rounding rules (``ROUND_HALF_EVEN``). Statistical analytics use
``float`` with documented numerical tolerances.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from enum import Enum
from typing import Dict, List, Optional, Tuple
import uuid

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python <3.9 fallback
    ZoneInfo = None  # type: ignore[assignment]


CURRENCY_GBP = "GBP"
CURRENCY_GBX = "GBX"
MARKET_TIMEZONE = "Europe/London"
LSE_OPEN_TIME = time(8, 0)
LSE_CLOSE_TIME = time(16, 30)

# Rounding precisions
MONEY_QUANT = Decimal("0.01")
INTERNAL_MONEY_QUANT = Decimal("0.000001")
PRICE_QUANT = Decimal("0.0001")
BPS_DIVISOR = Decimal("10000")
STAT_TOLERANCE = 1e-9


def quantize_money(value: Decimal) -> Decimal:
    """Round a GBP monetary amount to 2 decimal places (banker's rounding)."""
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_EVEN)


def quantize_internal_money(value: Decimal) -> Decimal:
    """Round an internal accounting GBP amount to 6 decimal places."""
    return value.quantize(INTERNAL_MONEY_QUANT, rounding=ROUND_HALF_EVEN)


def quantize_price(value: Decimal) -> Decimal:
    """Round a GBP share price to 4 decimal places."""
    return value.quantize(PRICE_QUANT, rounding=ROUND_HALF_EVEN)


def gbx_to_gbp(pence: Decimal) -> Decimal:
    """Convert London Stock Exchange pence (GBX) quotes to pounds (GBP)."""
    return quantize_price(pence / Decimal("100"))


def session_timestamp_utc(trading_date: date, session_time: time) -> str:
    """Return an ISO-8601 UTC timestamp for an LSE session boundary."""
    if ZoneInfo is not None:
        tz = ZoneInfo(MARKET_TIMEZONE)
        local_dt = datetime.combine(trading_date, session_time, tzinfo=tz)
        utc_dt = local_dt.astimezone(timezone.utc)
    else:  # pragma: no cover
        utc_dt = datetime.combine(trading_date, session_time, tzinfo=timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def new_correlation_id(prefix: str = "ftse") -> str:
    """Generate a unique correlation ID for audit trails and experiment runs."""
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderReason(str, Enum):
    REBALANCE = "REBALANCE"
    INDEX_REMOVAL = "INDEX_REMOVAL"
    DELISTING_LIQUIDATION = "DELISTING_LIQUIDATION"
    RISK_REDUCTION = "RISK_REDUCTION"


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    DUPLICATE_SKIPPED = "DUPLICATE_SKIPPED"
    AMBIGUOUS_PENDING_RECON = "AMBIGUOUS_PENDING_RECON"


class CorporateActionType(str, Enum):
    SPLIT = "SPLIT"
    DIVIDEND = "DIVIDEND"
    DELISTING = "DELISTING"


@dataclass(frozen=True)
class DataProvenance:
    """Tracks dataset source, timing, revision, licence, and adjustment policy."""

    source: str
    as_of_utc: str
    revision: str
    licence: str
    currency: str = CURRENCY_GBP
    timezone_name: str = MARKET_TIMEZONE
    price_adjustment_convention: str = (
        "Raw unadjusted OHLC stored; point-in-time split and total-return "
        "adjustments computed strictly using events with ex_date <= as_of_date."
    )
    is_synthetic: bool = True

    def to_dict(self) -> Dict[str, object]:
        return {
            "source": self.source,
            "as_of_utc": self.as_of_utc,
            "revision": self.revision,
            "licence": self.licence,
            "currency": self.currency,
            "timezone_name": self.timezone_name,
            "price_adjustment_convention": self.price_adjustment_convention,
            "is_synthetic": self.is_synthetic,
        }


@dataclass(frozen=True)
class Security:
    """Static and corporate metadata for a UK large-cap equity instrument."""

    ticker: str
    name: str
    sector: str
    isin: str
    currency: str = CURRENCY_GBP
    sdrt_eligible: bool = True
    listed_from: Optional[date] = None
    delisted_on: Optional[date] = None


@dataclass(frozen=True)
class IndexMembership:
    """Point-in-time index constituent membership interval [effective_from, effective_to)."""

    index_name: str
    ticker: str
    effective_from: date
    effective_to: Optional[date] = None  # Exclusive upper bound; None means active
    reason: str = "SCHEDULED_REVIEW"

    def is_active_on(self, as_of: date) -> bool:
        if as_of < self.effective_from:
            return False
        if self.effective_to is not None and as_of >= self.effective_to:
            return False
        return True


@dataclass(frozen=True)
class PriceBar:
    """Daily OHLCV market bar stored in raw (unadjusted) GBP terms."""

    ticker: str
    trading_date: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int
    currency: str = CURRENCY_GBP


@dataclass(frozen=True)
class CorporateAction:
    """Corporate action event affecting shares, cash, or listing status."""

    ticker: str
    ex_date: date
    action_type: CorporateActionType
    ratio: Decimal = Decimal("1")  # For SPLIT: new shares per 1 old share (e.g. 2.0 for 2-for-1)
    cash_amount_gbp: Decimal = Decimal("0")  # For DIVIDEND (per share) or DELISTING payout per share
    pay_date: Optional[date] = None
    notes: str = ""


@dataclass(frozen=True)
class SignalSnapshot:
    """Point-in-time signal output for a security evaluated at close of signal_date."""

    signal_date: date
    ticker: str
    strategy: str
    score: float
    trend_pass: bool
    realized_vol: float
    momentum_raw: float
    eligible: bool
    reason: str = ""


@dataclass(frozen=True)
class TargetAllocation:
    """Target long-only portfolio weights derived from signal_date for execution next session."""

    signal_date: date
    execution_date: date
    weights: Dict[str, Decimal]
    cash_weight: Decimal
    correlation_id: str
    diagnostics: Dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Order:
    """Executable order scheduled for a specific LSE session."""

    client_order_id: str
    correlation_id: str
    ticker: str
    side: Side
    quantity: int  # Whole shares
    signal_date: date
    execution_date: date
    reference_price: Decimal
    reason: OrderReason
    estimated_notional: Decimal


@dataclass(frozen=True)
class CostBreakdown:
    """Detailed UK equity execution cost components in GBP."""

    spread_cost: Decimal
    commission: Decimal
    sdrt_tax: Decimal
    ptm_levy: Decimal

    @property
    def total_explicit_fees(self) -> Decimal:
        """Direct cash fees deducted from account cash (commission + SDRT + PTM)."""
        return quantize_internal_money(self.commission + self.sdrt_tax + self.ptm_levy)

    @property
    def total_cost(self) -> Decimal:
        """All-in transaction cost including implicit half-spread slippage."""
        return quantize_internal_money(
            self.spread_cost + self.commission + self.sdrt_tax + self.ptm_levy
        )


@dataclass(frozen=True)
class Fill:
    """Executed fill record from the next-session fill simulator."""

    fill_id: str
    client_order_id: str
    correlation_id: str
    ticker: str
    side: Side
    quantity: int
    execution_date: date
    execution_timestamp_utc: str
    reference_open_price: Decimal
    fill_price: Decimal
    gross_notional: Decimal
    costs: CostBreakdown
    net_cash_flow: Decimal  # Negative for BUY, positive for SELL
    reason: OrderReason


@dataclass(frozen=True)
class ControlViolation:
    """Pre-trade or operational risk control rejection record."""

    rule_name: str
    message: str
    ticker: Optional[str] = None
    severity: str = "ERROR"


@dataclass(frozen=True)
class PositionSnapshot:
    """End-of-day position state in GBP."""

    ticker: str
    quantity: int
    close_price: Decimal
    market_value: Decimal
    average_cost: Decimal
    unrealized_pnl: Decimal


@dataclass(frozen=True)
class DailyPortfolioState:
    """End-of-day mark-to-market portfolio snapshot with full accounting breakdown."""

    trading_date: date
    timestamp_utc: str
    cash: Decimal
    equity_value: Decimal
    nav: Decimal
    daily_return: float
    cumulative_return: float
    drawdown: float
    gross_exposure: float
    turnover: float
    explicit_costs_today: Decimal
    spread_costs_today: Decimal
    dividends_today: Decimal
    num_positions: int
    positions: Tuple[PositionSnapshot, ...] = ()
