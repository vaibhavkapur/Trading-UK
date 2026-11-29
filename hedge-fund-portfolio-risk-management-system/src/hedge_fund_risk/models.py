"""Domain data models, exact monetary helpers, and timestamp semantics."""

from __future__ import annotations

import datetime as dt
from dataclasses import asdict, dataclass, field
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


ROUNDING_MAP = {
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_HALF_UP": ROUND_HALF_UP,
}


def to_decimal(value: Any) -> Decimal:
    """Convert string, int, float, or Decimal to exact Decimal via str."""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def round_money(
    value: Decimal,
    decimal_places: int = 2,
    rounding_mode: str = "ROUND_HALF_EVEN",
) -> Decimal:
    """Round monetary Decimal value deterministically."""
    quant = Decimal("1").scaleb(-decimal_places)
    mode = ROUNDING_MAP.get(rounding_mode, ROUND_HALF_EVEN)
    return value.quantize(quant, rounding=mode)


def parse_iso_timestamp(raw: str) -> dt.datetime:
    """Parse an ISO-8601 timestamp with timezone support (Python 3.9 safe)."""
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    parsed = dt.datetime.fromisoformat(cleaned)
    if parsed.tzinfo is None:
        raise ValueError(f"Timestamp must include explicit timezone offset: {raw!r}")
    return parsed


def serialize_value(obj: Any) -> Any:
    """Recursively convert domain objects, Decimals, dates, and Enums to JSON-safe types."""
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, Enum):
        return obj.value
    if isinstance(obj, (dt.datetime, dt.date)):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): serialize_value(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [serialize_value(v) for v in obj]
    if hasattr(obj, "__dataclass_fields__"):
        return {k: serialize_value(v) for k, v in asdict(obj).items()}
    return obj


class ReportStatus(str, Enum):
    COMPLETE = "COMPLETE"
    INCOMPLETE = "INCOMPLETE"
    BLOCKED = "BLOCKED"


class LimitSeverity(str, Enum):
    OK = "OK"
    WARNING = "WARNING"
    BREACH = "BREACH"


class BreachStatus(str, Enum):
    OPEN = "OPEN"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RESOLVED = "RESOLVED"


class DataIssueSeverity(str, Enum):
    WARNING = "WARNING"
    ERROR = "ERROR"


@dataclass(frozen=True)
class CashBalance:
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class PositionInput:
    instrument_id: str
    name: str
    asset_class: str
    sector: str
    region: str
    currency: str
    quantity: Decimal
    contract_multiplier: Decimal = Decimal("1")
    is_nonlinear: bool = False
    strategy_book: str = "CORE"


@dataclass(frozen=True)
class FxQuote:
    currency: str
    rate_to_gbp: Decimal
    timestamp: dt.datetime
    source: str


@dataclass(frozen=True)
class MarketQuote:
    instrument_id: str
    price: Decimal
    currency: str
    timestamp: dt.datetime
    adv_units: Decimal
    bid_ask_bps: float
    modified_duration: float = 0.0
    delta: float = 1.0
    gamma: float = 0.0
    underlying_price: Optional[Decimal] = None
    factor_betas: Dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class DataQualityIssue:
    code: str
    severity: DataIssueSeverity
    subject: str
    message: str


@dataclass(frozen=True)
class ValuedCash:
    currency: str
    local_amount: Decimal
    fx_rate_to_gbp: Decimal
    gbp_value: Decimal
    fx_timestamp: dt.datetime


@dataclass(frozen=True)
class ValuedPosition:
    position: PositionInput
    price_local: Decimal
    fx_rate_to_gbp: Decimal
    market_value_local: Decimal
    market_value_gbp: Decimal
    delta_exposure_gbp: Decimal
    weight_nav_pct: float
    price_timestamp: dt.datetime
    fx_timestamp: dt.datetime
    quote: MarketQuote


@dataclass(frozen=True)
class ValuationSnapshot:
    fund_id: str
    as_of_date: dt.date
    as_of_timestamp: dt.datetime
    base_currency: str
    valued_positions: Tuple[ValuedPosition, ...]
    valued_cash: Tuple[ValuedCash, ...]
    total_cash_gbp: Decimal
    total_positions_mv_gbp: Decimal
    nav_gbp: Decimal
    data_issues: Tuple[DataQualityIssue, ...]
    missing_prices: Tuple[str, ...]
    missing_fx: Tuple[str, ...]
    stale_quotes: Tuple[str, ...]
    is_complete: bool
    input_hashes: Dict[str, str]


@dataclass(frozen=True)
class GroupExposure:
    group: str
    long_gbp: Decimal
    short_gbp: Decimal
    gross_gbp: Decimal
    net_gbp: Decimal
    gross_pct_nav: float
    net_pct_nav: float


@dataclass(frozen=True)
class SingleNameConcentration:
    instrument_id: str
    name: str
    asset_class: str
    market_value_gbp: Decimal
    abs_exposure_gbp: Decimal
    pct_nav: float
    abs_pct_nav: float
    pct_gross: float


@dataclass(frozen=True)
class ExposureSummary:
    nav_gbp: Decimal
    total_cash_gbp: Decimal
    total_positions_mv_gbp: Decimal
    long_exposure_gbp: Decimal
    short_exposure_gbp: Decimal
    gross_exposure_gbp: Decimal
    net_exposure_gbp: Decimal
    delta_adjusted_gross_gbp: Decimal
    delta_adjusted_net_gbp: Decimal
    gross_leverage: float
    net_leverage: float
    abs_net_exposure_pct_nav: float
    by_asset_class: Tuple[GroupExposure, ...]
    by_currency: Tuple[GroupExposure, ...]
    by_sector: Tuple[GroupExposure, ...]
    by_region: Tuple[GroupExposure, ...]
    by_strategy_book: Tuple[GroupExposure, ...]
    factor_exposures_gbp: Dict[str, float]
    dv01_gbp: Dict[str, float]
    single_name_concentrations: Tuple[SingleNameConcentration, ...]
    max_single_name_pct_nav: float
    max_single_name_equity_pct_nav: float
    hhi_gross: float
    top_5_gross_pct: float
    non_gbp_net_exposure_gbp: Decimal
    abs_non_gbp_net_pct_nav: float
    reconciliation_nav_diff_gbp: Decimal
    reconciliation_gross_diff_gbp: Decimal
    reconciliation_net_diff_gbp: Decimal


@dataclass(frozen=True)
class VarEsMetric:
    confidence_level: float
    horizon_days: int
    method: str
    var_gbp: float
    es_gbp: float
    var_pct_nav: float
    es_pct_nav: float
    sample_size: int


@dataclass(frozen=True)
class VarEsSummary:
    metrics: Tuple[VarEsMetric, ...]
    component_var_99_gbp: Dict[str, float]
    marginal_var_99_gbp: Dict[str, float]
    portfolio_daily_vol: float
    portfolio_annual_vol: float
    assumption_metadata: Dict[str, Any]
    nonlinear_instruments: Tuple[str, ...]
    nonlinear_warnings: Tuple[str, ...]


@dataclass(frozen=True)
class LiquidityPositionMetric:
    instrument_id: str
    abs_market_value_gbp: Decimal
    adv_units: Decimal
    max_daily_units: Decimal
    days_to_liquidate: float
    bucket: str
    bid_ask_bps: float
    est_liquidation_cost_gbp: Decimal


@dataclass(frozen=True)
class LiquiditySummary:
    positions: Tuple[LiquidityPositionMetric, ...]
    weighted_avg_dtl: float
    max_dtl: float
    bucket_breakdown_pct_gross: Dict[str, float]
    illiquid_over_5d_pct_gross: float
    total_normal_liquidation_cost_gbp: Decimal


@dataclass(frozen=True)
class StressScenario:
    scenario_id: str
    name: str
    category: str
    description: str
    factor_shocks: Dict[str, float]
    fx_shocks: Dict[str, float]
    liquidity_spread_multiplier: float = 1.0


@dataclass(frozen=True)
class StressScenarioResult:
    scenario_id: str
    name: str
    category: str
    description: str
    pnl_gbp: Decimal
    pnl_pct_nav: float
    liquidity_cost_gbp: Decimal
    total_stressed_pnl_gbp: Decimal
    total_stressed_pnl_pct_nav: float
    loss_pct_nav: float
    by_asset_class_pnl_gbp: Dict[str, Decimal]
    top_losers: Tuple[Tuple[str, Decimal], ...]
    top_gainers: Tuple[Tuple[str, Decimal], ...]


@dataclass(frozen=True)
class BacktestSummary:
    confidence_level: float
    rolling_window_days: int
    observations_tested: int
    exception_count: int
    expected_exceptions: float
    exception_rate: float
    kupiec_lr_stat: float
    kupiec_p_value: float
    kupiec_rejected: bool
    basel_zone: str
    consecutive_exceptions_max: int
    exception_dates: Tuple[str, ...]


@dataclass(frozen=True)
class LimitRule:
    limit_id: str
    name: str
    metric: str
    unit: str
    soft_threshold: float
    hard_threshold: float
    escalation_owner: str
    sla_minutes: int


@dataclass(frozen=True)
class LimitEvaluation:
    limit_id: str
    name: str
    metric: str
    unit: str
    observed_value: float
    soft_threshold: float
    hard_threshold: float
    utilization_pct: float
    severity: LimitSeverity
    escalation_owner: str
    sla_minutes: int
    message: str


@dataclass(frozen=True)
class BreachRecord:
    breach_id: str
    correlation_id: str
    as_of_date: str
    limit_id: str
    limit_name: str
    metric: str
    observed_value: float
    threshold: float
    severity: LimitSeverity
    escalation_owner: str
    sla_minutes: int
    status: BreachStatus
    created_at: str
    acknowledgement: Optional["BreachAcknowledgement"] = None


@dataclass(frozen=True)
class BreachAcknowledgement:
    breach_id: str
    acknowledged_by: str
    acknowledged_at: str
    rationale: str
    action_plan: str


@dataclass(frozen=True)
class DailyRiskReport:
    correlation_id: str
    generated_at: str
    fund_id: str
    fund_name: str
    as_of_date: str
    as_of_timestamp: str
    base_currency: str
    valuation_timezone: str
    config_version: str
    config_hash: str
    status: ReportStatus
    status_reason: str
    input_hashes: Dict[str, str]
    snapshot: ValuationSnapshot
    exposure: Optional[ExposureSummary]
    var_es: Optional[VarEsSummary]
    liquidity: Optional[LiquiditySummary]
    stress_results: Tuple[StressScenarioResult, ...]
    backtest: Optional[BacktestSummary]
    limit_evaluations: Tuple[LimitEvaluation, ...]
    breaches: Tuple[BreachRecord, ...]
    methodology_notes: Tuple[str, ...]
    uncertainty_disclosures: Tuple[str, ...]
    reconciliation_checks: Dict[str, Any]
