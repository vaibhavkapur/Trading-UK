"""Core immutable domain models for the AI Portfolio Management Agent.

All monetary values, FX rates, quantities, and portfolio weights use exact
``decimal.Decimal`` representations with documented rounding semantics.
Statistical risk figures (volatility, tracking error, correlations, utility)
use IEEE-754 ``float`` with explicit numerical tolerances.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Tuple


def to_serializable(obj: Any) -> Any:
    """Recursively convert frozen dataclasses, Decimals, and tuples to JSON-safe types."""
    if isinstance(obj, Decimal):
        return str(obj)
    if hasattr(obj, "__dataclass_fields__"):
        return {k: to_serializable(v) for k, v in asdict(obj).items()}
    if isinstance(obj, Mapping):
        return {str(k): to_serializable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_serializable(v) for v in obj]
    return obj


@dataclass(frozen=True)
class RoundingPolicy:
    money_dp: int = 2
    weight_dp: int = 4
    quantity_dp: int = 4
    mode: str = "ROUND_HALF_EVEN"


@dataclass(frozen=True)
class ToleranceConfig:
    weight_sum_tolerance: Decimal = Decimal("0.0001")
    constraint_tolerance: Decimal = Decimal("0.0001")
    optimizer_convergence_tol: float = 1e-9


@dataclass(frozen=True)
class DataQualityConfig:
    max_price_age_hours: float = 24.0
    max_fx_age_hours: float = 24.0
    block_on_missing_price: bool = True
    block_on_missing_fx: bool = True
    block_on_stale_data: bool = True


@dataclass(frozen=True)
class ConstraintConfig:
    long_only: bool = True
    min_asset_weight: Decimal = Decimal("0.0000")
    max_single_asset_weight: Decimal = Decimal("0.2500")
    min_cash_weight: Decimal = Decimal("0.0300")
    max_cash_weight: Decimal = Decimal("0.1500")
    max_non_gbp_exposure: Decimal = Decimal("0.4800")
    asset_class_caps: Dict[str, Decimal] = field(default_factory=dict)
    sector_caps: Dict[str, Decimal] = field(default_factory=dict)
    max_one_way_turnover: Decimal = Decimal("0.2200")


@dataclass(frozen=True)
class OptimizerConfig:
    risk_aversion: float = 2.0
    tracking_error_weight: float = 8.0
    expected_return_weight: float = 0.4
    default_commission_bps: float = 5.0
    uk_sdrt_bps: float = 50.0
    min_trade_weight_delta: Decimal = Decimal("0.0050")
    min_trade_gbp: Decimal = Decimal("250.00")
    no_trade_drift_band: Decimal = Decimal("0.0150")
    min_net_utility_gain_bps: float = 5.0
    max_iterations: int = 2000


@dataclass(frozen=True)
class GovernanceConfig:
    execution_mode: str = "OFFLINE_SIMULATION_READ_ONLY"
    require_human_approval: bool = True
    allow_model_approval: bool = False
    llm_provider: str = "deterministic"


@dataclass(frozen=True)
class PolicyConfig:
    config_version: str
    policy_name: str
    base_currency: str
    rounding: RoundingPolicy
    tolerances: ToleranceConfig
    data_quality: DataQualityConfig
    constraints: ConstraintConfig
    optimizer: OptimizerConfig
    governance: GovernanceConfig


@dataclass(frozen=True)
class Position:
    ticker: str
    name: str
    asset_class: str
    sector: str
    currency: str
    quantity: Decimal
    uk_stamp_duty_applicable: bool = False


@dataclass(frozen=True)
class PortfolioSnapshot:
    portfolio_id: str
    portfolio_name: str
    base_currency: str
    as_of_utc: str
    positions: Tuple[Position, ...]


@dataclass(frozen=True)
class PriceQuote:
    ticker: str
    price: Decimal
    currency: str
    bid_ask_spread_bps: float
    timestamp_utc: str
    source: str


@dataclass(frozen=True)
class FxQuote:
    currency: str
    rate_to_gbp: Decimal
    timestamp_utc: str
    source: str


@dataclass(frozen=True)
class BenchmarkSpec:
    benchmark_id: str
    benchmark_name: str
    weights: Dict[str, Decimal]


@dataclass(frozen=True)
class RiskModel:
    model_id: str
    horizon_years: float
    expected_returns: Dict[str, float]
    volatilities: Dict[str, float]
    return_uncertainty_se: Dict[str, float]
    correlations: Dict[str, Dict[str, float]]


@dataclass(frozen=True)
class MarketDataSnapshot:
    market_data_id: str
    base_currency: str
    as_of_utc: str
    fx_rates_to_gbp: Dict[str, FxQuote]
    prices: Dict[str, PriceQuote]
    benchmark: BenchmarkSpec
    risk_model: RiskModel


@dataclass(frozen=True)
class DataQualityIssue:
    code: str
    severity: str  # "ERROR" | "WARNING"
    blocking: bool
    subject: str
    message: str


@dataclass(frozen=True)
class NormalizedHolding:
    ticker: str
    name: str
    asset_class: str
    sector: str
    currency: str
    quantity: Decimal
    local_price: Optional[Decimal]
    local_value: Optional[Decimal]
    fx_rate_to_gbp: Optional[Decimal]
    gbp_value: Optional[Decimal]
    weight: Optional[Decimal]
    benchmark_weight: Decimal
    active_weight: Optional[Decimal]
    bid_ask_spread_bps: float
    uk_stamp_duty_applicable: bool
    price_timestamp_utc: Optional[str]
    fx_timestamp_utc: Optional[str]


@dataclass(frozen=True)
class ValuationResult:
    portfolio_id: str
    portfolio_name: str
    base_currency: str
    as_of_utc: str
    nav_gbp: Optional[Decimal]
    holdings: Tuple[NormalizedHolding, ...]
    weights: Dict[str, Decimal]
    is_valid_for_nav: bool
    issues: Tuple[DataQualityIssue, ...]


@dataclass(frozen=True)
class ConstraintCheck:
    name: str
    category: str
    metric_value: Decimal
    limit_value: Decimal
    operator: str  # "<=" | ">=" | "=="
    passed: bool
    slack: Decimal
    detail: str


@dataclass(frozen=True)
class ConstraintReport:
    all_passed: bool
    violations: Tuple[ConstraintCheck, ...]
    checks: Tuple[ConstraintCheck, ...]


@dataclass(frozen=True)
class RiskMetrics:
    expected_return: float
    expected_return_se: float
    volatility: float
    sharpe_proxy: float
    tracking_error: float
    active_share: float
    hhi: float
    effective_n: float
    parametric_var_95_pct: float
    parametric_var_95_gbp: Optional[Decimal]
    cash_weight: Decimal
    non_gbp_exposure: Decimal
    max_single_weight: Decimal
    top3_weight: Decimal
    asset_class_exposure: Dict[str, Decimal]
    sector_exposure: Dict[str, Decimal]
    currency_exposure: Dict[str, Decimal]


@dataclass(frozen=True)
class TradeOrder:
    ticker: str
    side: str  # "BUY" | "SELL"
    current_weight: Decimal
    target_weight: Decimal
    weight_delta: Decimal
    current_gbp: Decimal
    target_gbp: Decimal
    trade_gbp: Decimal
    estimated_quantity_delta: Decimal
    local_price: Decimal
    currency: str
    fx_rate_to_gbp: Decimal
    commission_gbp: Decimal
    spread_cost_gbp: Decimal
    stamp_duty_gbp: Decimal
    total_cost_gbp: Decimal


@dataclass(frozen=True)
class OptimizationResult:
    status: str  # "PROPOSED" | "NO_TRADE" | "BLOCKED"
    reason_codes: Tuple[str, ...]
    current_weights: Dict[str, Decimal]
    target_weights: Dict[str, Decimal]
    trades: Tuple[TradeOrder, ...]
    one_way_turnover: Decimal
    two_way_turnover: Decimal
    estimated_total_cost_gbp: Decimal
    estimated_cost_bps: float
    current_risk: Optional[RiskMetrics]
    target_risk: Optional[RiskMetrics]
    current_constraints: Optional[ConstraintReport]
    target_constraints: Optional[ConstraintReport]
    utility_before: Optional[float]
    utility_after: Optional[float]
    net_utility_gain_bps: Optional[float]
    solver_iterations: int
    solver_converged: bool
    solver_backend: str
    constraint_repair_applied: bool


@dataclass(frozen=True)
class EvidenceClaim:
    claim_id: str
    statement: str
    evidence_key: str
    evidence_value: str


@dataclass(frozen=True)
class NarrativeReport:
    provider: str
    validated: bool
    fallback_used: bool
    rejection_reasons: Tuple[str, ...]
    headline: str
    summary: str
    key_drivers: Tuple[str, ...]
    risk_and_uncertainty: Tuple[str, ...]
    unavailable_inputs: Tuple[str, ...]
    evidence_claims: Tuple[EvidenceClaim, ...]
    governance_notice: str


@dataclass(frozen=True)
class PaperOrderIntent:
    intent_id: str
    execution_intent: str  # Strictly "PAPER_DEMO_ONLY"
    approval_status: str   # Strictly "HUMAN_REVIEW_REQUIRED"
    model_approved: bool   # Strictly False
    portfolio_id: str
    base_currency: str
    as_of_utc: str
    orders: Tuple[TradeOrder, ...]


@dataclass(frozen=True)
class RebalanceProposal:
    proposal_id: str
    correlation_id: str
    config_version: str
    policy_name: str
    created_at_utc: str
    input_digest_sha256: str
    execution_mode: str
    approval_status: str
    status: str  # "PROPOSED" | "NO_TRADE" | "BLOCKED"
    valuation: ValuationResult
    optimization: OptimizationResult
    narrative: NarrativeReport
    paper_order_intent: Optional[PaperOrderIntent]


@dataclass(frozen=True)
class ScenarioSpec:
    scenario_id: str
    name: str
    description: str
    asset_return_shocks: Dict[str, float]
    fx_shocks_to_gbp: Dict[str, float]


@dataclass(frozen=True)
class StrategyScenarioResult:
    strategy_name: str
    scenario_id: str
    scenario_name: str
    return_pct: float
    pnl_gbp: Decimal
    post_shock_nav_gbp: Decimal
    worst_contributor_ticker: str
    worst_contributor_gbp: Decimal


@dataclass(frozen=True)
class StrategyBaselineSummary:
    strategy_name: str
    weights: Dict[str, Decimal]
    expected_return: float
    volatility: float
    tracking_error: float
    sharpe_proxy: float
    one_way_turnover: Decimal
    estimated_cost_gbp: Decimal
    estimated_cost_bps: float
    max_single_weight: Decimal
    cash_weight: Decimal
    non_gbp_exposure: Decimal
    constraints_passed: bool
    violation_count: int


@dataclass(frozen=True)
class ScenarioSuiteReport:
    portfolio_id: str
    as_of_utc: str
    base_nav_gbp: Decimal
    strategies: Tuple[StrategyBaselineSummary, ...]
    scenario_results: Tuple[StrategyScenarioResult, ...]
    scenarios: Tuple[ScenarioSpec, ...]
