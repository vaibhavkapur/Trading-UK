"""Exact financial contracts, provenance metadata, and domain data models.

Conventions:
- Base currency: GBP (British Pound Sterling).
- LSE equities may quote in GBX (pence sterling); conversion is exact: GBP = GBX / 100.
- Monetary quantities use ``Decimal`` with ``ROUND_HALF_EVEN`` (banker's rounding):
  * Cash / PnL / notional: 0.01 GBP (2 decimal places)
  * Share prices: 0.0001 GBP (4 decimal places, 0.01 pence precision)
  * Share quantities: integer shares (whole LSE equity shares)
- Timestamps are ISO-8601 dates/timestamps in UTC or Europe/London market close (16:30 UK).
- Statistical metrics (OLS hedge ratio, ADF t-stat, z-score, half-life) use IEEE-754 float64
  with explicit documented tolerances.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_EVEN
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

CASH_QUANT = Decimal("0.01")
PRICE_QUANT = Decimal("0.0001")
RATE_QUANT = Decimal("0.000001")
BPS_DIVISOR = Decimal("10000")
GBX_PER_GBP = Decimal("100")


def q_cash(value: Decimal) -> Decimal:
    """Round a GBP monetary amount to 0.01 using ROUND_HALF_EVEN."""
    return value.quantize(CASH_QUANT, rounding=ROUND_HALF_EVEN)


def q_price(value: Decimal) -> Decimal:
    """Round a GBP share price to 0.0001 using ROUND_HALF_EVEN."""
    return value.quantize(PRICE_QUANT, rounding=ROUND_HALF_EVEN)


def gbx_to_gbp(pence: Decimal) -> Decimal:
    """Convert pence sterling (GBX) to pounds sterling (GBP) exactly."""
    return q_price(pence / GBX_PER_GBP)


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class PairDirection(str, Enum):
    LONG_SPREAD = "LONG_SPREAD"    # Long Leg A, Short Leg B
    SHORT_SPREAD = "SHORT_SPREAD"  # Short Leg A, Long Leg B


class PairState(str, Enum):
    FLAT = "FLAT"
    PENDING_OPEN = "PENDING_OPEN"
    OPEN_LONG_SPREAD = "OPEN_LONG_SPREAD"
    OPEN_SHORT_SPREAD = "OPEN_SHORT_SPREAD"
    LEG_RISK_RECOVERY = "LEG_RISK_RECOVERY"
    PENDING_CLOSE = "PENDING_CLOSE"
    HALTED = "HALTED"


class CorporateActionType(str, Enum):
    SPLIT = "SPLIT"
    CASH_DIVIDEND = "CASH_DIVIDEND"


class LocateStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    LIMITED = "LIMITED"
    UNAVAILABLE = "UNAVAILABLE"


@dataclass(frozen=True)
class DatasetProvenance:
    """Metadata tracking dataset source, revision, licensing, and adjustment rules."""

    dataset_id: str
    source: str
    as_of_timestamp: str
    revision: str
    licence: str
    currency: str
    quote_unit_raw: str
    timezone: str
    bar_timestamp_semantics: str
    price_adjustment_convention: str
    is_synthetic: bool
    seed: Optional[int] = None
    notes: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Instrument:
    """Static instrument descriptor for a UK mid-cap equity."""

    symbol: str
    isin: str
    name: str
    sector: str
    currency: str = "GBP"
    quote_unit: str = "GBX"
    exchange: str = "XLON"
    stamp_duty_exempt: bool = False


@dataclass(frozen=True)
class MembershipInterval:
    """Point-in-time index constituency interval [effective_date, exit_date]."""

    symbol: str
    index_name: str
    effective_date: date
    exit_date: Optional[date]  # None means active through end of fixture


@dataclass(frozen=True)
class CorporateAction:
    """Corporate action effective on ex_date."""

    symbol: str
    ex_date: date
    action_type: CorporateActionType
    ratio: Decimal  # For SPLIT: new_shares / old_shares (e.g. 2.0 for 2-for-1); else 1
    cash_dividend_gbp: Decimal  # Per-share cash dividend in GBP on ex_date
    notes: str = ""


@dataclass(frozen=True)
class MarketBar:
    """Daily market bar with raw and corporate-action-adjusted GBP prices."""

    trade_date: date
    as_of_ts: str
    symbol: str
    raw_open_gbp: Decimal
    raw_close_gbp: Decimal
    adj_open_gbp: Decimal
    adj_close_gbp: Decimal
    volume_shares: int
    adv_20d_gbp: Decimal
    bid_ask_spread_bps: Decimal
    is_stale: bool = False
    stale_days: int = 0


@dataclass(frozen=True)
class BorrowQuote:
    """Daily securities-lending locate and borrow-fee snapshot."""

    trade_date: date
    symbol: str
    locate_status: LocateStatus
    available_shares: int
    borrow_fee_bps: Decimal  # Annualized fee in basis points


@dataclass(frozen=True)
class PairCandidate:
    """Statistical evaluation of a candidate pair strictly on a training window."""

    leg_a: str
    leg_b: str
    sector: str
    train_start: date
    train_end: date
    n_obs: int
    alpha: float
    beta: float
    adf_stat: float
    adf_pvalue: float
    adjusted_pvalue: float
    half_life_days: float
    spread_mean: float
    spread_std: float
    correlation: float
    selected: bool
    rejection_reasons: Tuple[str, ...] = ()
    backend: str = "pure_python"


@dataclass(frozen=True)
class RollingEstimate:
    """Causal rolling hedge-ratio and z-score estimate available at trade_date."""

    trade_date: date
    leg_a: str
    leg_b: str
    window_start: date
    window_end: date
    alpha: float
    beta: float
    spread: float
    spread_mean: float
    spread_std: float
    z_score: float


@dataclass(frozen=True)
class LegOrder:
    """Single-leg order intent linked to a pair trade via correlation_id."""

    order_id: str
    correlation_id: str
    pair_id: str
    symbol: str
    side: Side
    target_shares: int
    reference_price_gbp: Decimal
    signal_date: date
    scheduled_exec_date: date
    is_short_open: bool = False


@dataclass(frozen=True)
class LegFill:
    """Simulated execution outcome for one equity leg."""

    order_id: str
    correlation_id: str
    symbol: str
    side: Side
    exec_date: date
    requested_shares: int
    filled_shares: int
    unfilled_shares: int
    fill_price_gbp: Decimal
    gross_notional_gbp: Decimal
    commission_gbp: Decimal
    stamp_duty_gbp: Decimal
    slippage_cost_gbp: Decimal
    status: str  # FILLED, PARTIAL, REJECTED
    reason: str = ""


@dataclass(frozen=True)
class PairPosition:
    """Active two-leg hedged pair position."""

    pair_id: str
    correlation_id: str
    leg_a: str
    leg_b: str
    direction: PairDirection
    entry_date: date
    entry_z: float
    hedge_beta: float
    shares_a: int  # Signed: >0 long, <0 short
    shares_b: int  # Signed: >0 long, <0 short
    avg_price_a_gbp: Decimal
    avg_price_b_gbp: Decimal
    entry_costs_gbp: Decimal
    accrued_borrow_gbp: Decimal = Decimal("0.00")


@dataclass(frozen=True)
class CompletedTrade:
    """Realized round-trip pair trade record."""

    pair_id: str
    correlation_id: str
    leg_a: str
    leg_b: str
    direction: PairDirection
    entry_date: date
    exit_date: date
    holding_days: int
    entry_z: float
    exit_z: float
    exit_reason: str
    shares_a: int
    shares_b: int
    gross_pnl_gbp: Decimal
    transaction_costs_gbp: Decimal
    borrow_costs_gbp: Decimal
    net_pnl_gbp: Decimal
    had_leg_risk_recovery: bool = False


@dataclass(frozen=True)
class AuditEvent:
    """Structured audit trail event with correlation ID and config version."""

    timestamp: str
    trade_date: str
    correlation_id: str
    config_version: str
    event_type: str
    severity: str  # INFO, WARN, ALERT, ERROR
    pair_id: str
    message: str
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class BacktestMetrics:
    """Measured backtest summary metrics (never presented as expected returns)."""

    scenario_name: str
    config_version: str
    start_date: str
    end_date: str
    initial_capital_gbp: Decimal
    ending_equity_gbp: Decimal
    gross_pnl_gbp: Decimal
    transaction_costs_gbp: Decimal
    borrow_costs_gbp: Decimal
    net_pnl_gbp: Decimal
    total_return_pct: float
    annualized_sharpe: float
    max_drawdown_pct: float
    peak_gross_exposure_gbp: Decimal
    peak_net_exposure_gbp: Decimal
    total_trades: int
    win_rate_pct: float
    blocked_entries: int
    leg_risk_alerts: int
    leg_risk_recoveries: int
    stop_loss_exits: int
    drawdown_halt_triggered: bool
    baseline_no_trade_net_pnl_gbp: Decimal
    excess_vs_no_trade_gbp: Decimal


@dataclass(frozen=True)
class ExperimentRecord:
    """Published research experiment outcome (both successful and failed)."""

    experiment_id: str
    name: str
    category: str
    status: str  # PASSED, FAILED, STRESS_CONTAINED, REJECTED
    summary: str
    metrics: Dict[str, Any]
    failure_reasons: Tuple[str, ...] = ()
