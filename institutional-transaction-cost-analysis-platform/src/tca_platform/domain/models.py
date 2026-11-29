"""Core immutable domain models for orders, executions, market tape, and TCA results."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class Side(str, Enum):
    """Canonical order side with signed direction convention."""

    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> Decimal:
        """Return +1 for BUY and -1 for SELL so positive slippage always means adverse cost."""
        return Decimal("1") if self is Side.BUY else Decimal("-1")


class DataQualityStatus(str, Enum):
    """Explicit data quality classification; never invent missing benchmarks."""

    VALID = "VALID"
    DEGRADED = "DEGRADED"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"
    QUARANTINED = "QUARANTINED"


class LiquidityFlag(str, Enum):
    """Execution liquidity indicator for child fills."""

    PASSIVE = "PASSIVE"
    AGGRESSIVE = "AGGRESSIVE"
    AUCTION = "AUCTION"
    MIDPOINT_DARK = "MIDPOINT_DARK"
    UNKNOWN = "UNKNOWN"


class MarketRegime(str, Enum):
    """Tape-derived market condition regime during the order's active window."""

    CALM = "CALM"
    VOLATILE = "VOLATILE"
    WIDE_SPREAD = "WIDE_SPREAD"
    ILLIQUID = "ILLIQUID"
    INSUFFICIENT_DATA = "INSUFFICIENT_DATA"


class OrderSizeBucket(str, Enum):
    """Order size classification relative to Average Daily Volume (ADV)."""

    SMALL = "SMALL (<1% ADV)"
    MEDIUM = "MEDIUM (1-5% ADV)"
    LARGE = "LARGE (>5% ADV)"
    UNKNOWN = "UNKNOWN_ADV"


@dataclass(frozen=True)
class FeeBreakdown:
    """Explicit transaction fees in major order currency (always non-negative costs)."""

    commission: Decimal = Decimal("0")
    venue_fee: Decimal = Decimal("0")
    stamp_duty: Decimal = Decimal("0")
    clearing_fee: Decimal = Decimal("0")
    other_fee: Decimal = Decimal("0")

    @property
    def total(self) -> Decimal:
        return (
            self.commission
            + self.venue_fee
            + self.stamp_duty
            + self.clearing_fee
            + self.other_fee
        )

    def __add__(self, other: "FeeBreakdown") -> "FeeBreakdown":
        return FeeBreakdown(
            commission=self.commission + other.commission,
            venue_fee=self.venue_fee + other.venue_fee,
            stamp_duty=self.stamp_duty + other.stamp_duty,
            clearing_fee=self.clearing_fee + other.clearing_fee,
            other_fee=self.other_fee + other.other_fee,
        )

    def scaled(self, factor: Decimal) -> "FeeBreakdown":
        return FeeBreakdown(
            commission=self.commission * factor,
            venue_fee=self.venue_fee * factor,
            stamp_duty=self.stamp_duty * factor,
            clearing_fee=self.clearing_fee * factor,
            other_fee=self.other_fee * factor,
        )

    def to_dict(self) -> Dict[str, str]:
        return {
            "commission": str(self.commission),
            "venue_fee": str(self.venue_fee),
            "stamp_duty": str(self.stamp_duty),
            "clearing_fee": str(self.clearing_fee),
            "other_fee": str(self.other_fee),
            "total": str(self.total),
        }


@dataclass(frozen=True)
class Instrument:
    """Canonical financial instrument definition."""

    symbol: str
    isin: Optional[str]
    primary_mic: str
    currency: str
    asset_class: str = "EQUITY"
    adv_shares: Optional[Decimal] = None


@dataclass(frozen=True)
class ParentOrder:
    """Institutional parent order representing portfolio manager / desk execution intent."""

    parent_order_id: str
    instrument: str
    side: Side
    target_qty: Decimal
    currency: str
    decision_ts: datetime
    arrival_ts: datetime
    completion_ts: datetime
    strategy: str
    schedule_id: str
    broker: str
    portfolio_id: str = "DEFAULT"
    adv_shares: Optional[Decimal] = None
    limit_price: Optional[Decimal] = None
    parent_level_fees: FeeBreakdown = field(default_factory=FeeBreakdown)
    parent_fees_include_child_fees: bool = False
    original_currency: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChildFill:
    """Individual execution fill linked to a parent order."""

    fill_id: str
    parent_order_id: str
    instrument: str
    side: Side
    fill_qty: Decimal
    fill_price: Decimal
    currency: str
    exec_ts: datetime
    venue: str
    broker: str
    liquidity_flag: LiquidityFlag = LiquidityFlag.UNKNOWN
    fees: FeeBreakdown = field(default_factory=FeeBreakdown)
    child_order_id: Optional[str] = None
    original_currency: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MarketQuote:
    """Top-of-book L1 market quote with strict UTC timestamp semantics."""

    instrument: str
    ts: datetime
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal
    currency: str
    venue: str = "CONSOLIDATED"

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / Decimal("2")

    @property
    def spread(self) -> Decimal:
        return self.ask - self.bid

    @property
    def spread_bps(self) -> Decimal:
        if self.mid <= Decimal("0"):
            return Decimal("0")
        return (self.spread / self.mid) * Decimal("10000")


@dataclass(frozen=True)
class MarketTrade:
    """Market tape trade print used for interval VWAP and closing auction reference prices."""

    instrument: str
    ts: datetime
    price: Decimal
    size: Decimal
    currency: str
    venue: str = "XLON"
    is_close_auction: bool = False


@dataclass(frozen=True)
class FxRate:
    """Timestamped FX rate representing 1 unit of base_currency in quote_currency."""

    base_currency: str
    quote_currency: str
    ts: datetime
    rate: Decimal
    source: str = "SYNTHETIC_FIXING"


@dataclass(frozen=True)
class ReconciliationIssue:
    """Recorded discrepancy or control action during parent-child reconciliation."""

    parent_order_id: str
    code: str
    severity: str  # INFO, WARNING, ERROR
    message: str
    fill_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "parent_order_id": self.parent_order_id,
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "fill_id": self.fill_id,
        }


@dataclass(frozen=True)
class ReconciledOrder:
    """Parent order paired with deduplicated, reconciled child fills and explicit fee totals."""

    parent: ParentOrder
    fills: Tuple[ChildFill, ...]
    filled_qty: Decimal
    unfilled_qty: Decimal
    vwap_exec_price: Optional[Decimal]
    total_fees: FeeBreakdown
    issues: Tuple[ReconciliationIssue, ...]
    quarantined: bool = False
    duplicate_fill_ids_dropped: Tuple[str, ...] = ()


@dataclass(frozen=True)
class BenchmarkObservation:
    """Single benchmark reference price with provenance, timestamp, and quality status."""

    name: str
    price: Optional[Decimal]
    reference_ts: Optional[datetime]
    status: DataQualityStatus
    reason_codes: Tuple[str, ...] = ()
    observation_count: int = 0
    quote_age_seconds: Optional[Decimal] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "price": str(self.price) if self.price is not None else None,
            "reference_ts": self.reference_ts.isoformat() if self.reference_ts else None,
            "status": self.status.value,
            "reason_codes": list(self.reason_codes),
            "observation_count": self.observation_count,
            "quote_age_seconds": str(self.quote_age_seconds) if self.quote_age_seconds is not None else None,
        }


@dataclass(frozen=True)
class BenchmarkSet:
    """Complete set of benchmarks computed strictly without lookahead bias."""

    decision: BenchmarkObservation
    arrival: BenchmarkObservation
    interval_vwap: BenchmarkObservation
    interval_twap: BenchmarkObservation
    close: BenchmarkObservation
    market_regime: MarketRegime
    avg_quoted_spread_bps: Optional[Decimal]
    realized_vol_bps: Optional[Decimal]
    tape_volume_in_window: Decimal

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision.to_dict(),
            "arrival": self.arrival.to_dict(),
            "interval_vwap": self.interval_vwap.to_dict(),
            "interval_twap": self.interval_twap.to_dict(),
            "close": self.close.to_dict(),
            "market_regime": self.market_regime.value,
            "avg_quoted_spread_bps": str(self.avg_quoted_spread_bps) if self.avg_quoted_spread_bps is not None else None,
            "realized_vol_bps": str(self.realized_vol_bps) if self.realized_vol_bps is not None else None,
            "tape_volume_in_window": str(self.tape_volume_in_window),
        }


@dataclass(frozen=True)
class ChildFillMetrics:
    """Execution quality attribution for a single child fill."""

    fill_id: str
    parent_order_id: str
    instrument: str
    side: Side
    venue: str
    broker: str
    liquidity_flag: LiquidityFlag
    exec_ts: datetime
    fill_qty: Decimal
    fill_price: Decimal
    local_notional: Decimal
    reporting_notional: Optional[Decimal]
    currency: str
    reporting_currency: str
    fx_rate_used: Optional[Decimal]
    asof_mid_price: Optional[Decimal]
    effective_half_spread_bps: Optional[Decimal]
    arrival_slippage_bps: Optional[Decimal]
    explicit_fee_local: Decimal
    explicit_fee_reporting: Optional[Decimal]
    explicit_fee_bps: Optional[Decimal]
    markout_bps: Dict[str, Optional[Decimal]]
    status: DataQualityStatus
    reason_codes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fill_id": self.fill_id,
            "parent_order_id": self.parent_order_id,
            "instrument": self.instrument,
            "side": self.side.value,
            "venue": self.venue,
            "broker": self.broker,
            "liquidity_flag": self.liquidity_flag.value,
            "exec_ts": self.exec_ts.isoformat(),
            "fill_qty": str(self.fill_qty),
            "fill_price": str(self.fill_price),
            "local_notional": str(self.local_notional),
            "reporting_notional": str(self.reporting_notional) if self.reporting_notional is not None else None,
            "currency": self.currency,
            "reporting_currency": self.reporting_currency,
            "fx_rate_used": str(self.fx_rate_used) if self.fx_rate_used is not None else None,
            "asof_mid_price": str(self.asof_mid_price) if self.asof_mid_price is not None else None,
            "effective_half_spread_bps": str(self.effective_half_spread_bps) if self.effective_half_spread_bps is not None else None,
            "arrival_slippage_bps": str(self.arrival_slippage_bps) if self.arrival_slippage_bps is not None else None,
            "explicit_fee_local": str(self.explicit_fee_local),
            "explicit_fee_reporting": str(self.explicit_fee_reporting) if self.explicit_fee_reporting is not None else None,
            "explicit_fee_bps": str(self.explicit_fee_bps) if self.explicit_fee_bps is not None else None,
            "markout_bps": {k: (str(v) if v is not None else None) for k, v in self.markout_bps.items()},
            "status": self.status.value,
            "reason_codes": list(self.reason_codes),
        }


@dataclass(frozen=True)
class ImplementationShortfall:
    """Perold implementation shortfall decomposition in local currency, reporting currency, and bps."""

    benchmark_notional_local: Optional[Decimal]
    benchmark_notional_reporting: Optional[Decimal]
    delay_cost_local: Optional[Decimal]
    execution_cost_local: Optional[Decimal]
    explicit_fees_local: Decimal
    opportunity_cost_local: Optional[Decimal]
    total_is_local: Optional[Decimal]
    delay_cost_reporting: Optional[Decimal]
    execution_cost_reporting: Optional[Decimal]
    explicit_fees_reporting: Optional[Decimal]
    opportunity_cost_reporting: Optional[Decimal]
    total_is_reporting: Optional[Decimal]
    delay_cost_bps: Optional[Decimal]
    execution_cost_bps: Optional[Decimal]
    explicit_fees_bps: Optional[Decimal]
    opportunity_cost_bps: Optional[Decimal]
    total_is_bps: Optional[Decimal]
    status: DataQualityStatus
    reason_codes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        def _s(v: Optional[Decimal]) -> Optional[str]:
            return str(v) if v is not None else None

        return {
            "benchmark_notional_local": _s(self.benchmark_notional_local),
            "benchmark_notional_reporting": _s(self.benchmark_notional_reporting),
            "delay_cost_local": _s(self.delay_cost_local),
            "execution_cost_local": _s(self.execution_cost_local),
            "explicit_fees_local": str(self.explicit_fees_local),
            "opportunity_cost_local": _s(self.opportunity_cost_local),
            "total_is_local": _s(self.total_is_local),
            "delay_cost_reporting": _s(self.delay_cost_reporting),
            "execution_cost_reporting": _s(self.execution_cost_reporting),
            "explicit_fees_reporting": _s(self.explicit_fees_reporting),
            "opportunity_cost_reporting": _s(self.opportunity_cost_reporting),
            "total_is_reporting": _s(self.total_is_reporting),
            "delay_cost_bps": _s(self.delay_cost_bps),
            "execution_cost_bps": _s(self.execution_cost_bps),
            "explicit_fees_bps": _s(self.explicit_fees_bps),
            "opportunity_cost_bps": _s(self.opportunity_cost_bps),
            "total_is_bps": _s(self.total_is_bps),
            "status": self.status.value,
            "reason_codes": list(self.reason_codes),
        }


@dataclass(frozen=True)
class ParentTCAResult:
    """Complete TCA output for a single parent order."""

    parent_order_id: str
    instrument: str
    side: Side
    strategy: str
    schedule_id: str
    broker: str
    portfolio_id: str
    currency: str
    reporting_currency: str
    fx_rate_used: Optional[Decimal]
    fx_rate_ts: Optional[datetime]
    decision_ts: datetime
    arrival_ts: datetime
    completion_ts: datetime
    target_qty: Decimal
    filled_qty: Decimal
    unfilled_qty: Decimal
    fill_rate_pct: Decimal
    pct_adv: Optional[Decimal]
    order_size_bucket: OrderSizeBucket
    participation_rate_pct: Optional[Decimal]
    vwap_exec_price: Optional[Decimal]
    executed_notional_local: Decimal
    executed_notional_reporting: Optional[Decimal]
    fees_breakdown_local: FeeBreakdown
    benchmarks: BenchmarkSet
    implementation_shortfall: ImplementationShortfall
    arrival_slippage_bps: Optional[Decimal]
    vwap_slippage_bps: Optional[Decimal]
    twap_slippage_bps: Optional[Decimal]
    close_slippage_bps: Optional[Decimal]
    child_metrics: Tuple[ChildFillMetrics, ...]
    reconciliation_issues: Tuple[ReconciliationIssue, ...]
    status: DataQualityStatus
    reason_codes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        def _s(v: Optional[Decimal]) -> Optional[str]:
            return str(v) if v is not None else None

        return {
            "parent_order_id": self.parent_order_id,
            "instrument": self.instrument,
            "side": self.side.value,
            "strategy": self.strategy,
            "schedule_id": self.schedule_id,
            "broker": self.broker,
            "portfolio_id": self.portfolio_id,
            "currency": self.currency,
            "reporting_currency": self.reporting_currency,
            "fx_rate_used": _s(self.fx_rate_used),
            "fx_rate_ts": self.fx_rate_ts.isoformat() if self.fx_rate_ts else None,
            "decision_ts": self.decision_ts.isoformat(),
            "arrival_ts": self.arrival_ts.isoformat(),
            "completion_ts": self.completion_ts.isoformat(),
            "target_qty": str(self.target_qty),
            "filled_qty": str(self.filled_qty),
            "unfilled_qty": str(self.unfilled_qty),
            "fill_rate_pct": str(self.fill_rate_pct),
            "pct_adv": _s(self.pct_adv),
            "order_size_bucket": self.order_size_bucket.value,
            "participation_rate_pct": _s(self.participation_rate_pct),
            "vwap_exec_price": _s(self.vwap_exec_price),
            "executed_notional_local": str(self.executed_notional_local),
            "executed_notional_reporting": _s(self.executed_notional_reporting),
            "fees_breakdown_local": self.fees_breakdown_local.to_dict(),
            "benchmarks": self.benchmarks.to_dict(),
            "implementation_shortfall": self.implementation_shortfall.to_dict(),
            "arrival_slippage_bps": _s(self.arrival_slippage_bps),
            "vwap_slippage_bps": _s(self.vwap_slippage_bps),
            "twap_slippage_bps": _s(self.twap_slippage_bps),
            "close_slippage_bps": _s(self.close_slippage_bps),
            "child_count": len(self.child_metrics),
            "child_metrics": [c.to_dict() for c in self.child_metrics],
            "reconciliation_issues": [i.to_dict() for i in self.reconciliation_issues],
            "status": self.status.value,
            "reason_codes": list(self.reason_codes),
        }


@dataclass(frozen=True)
class AggregateBucket:
    """Notional-weighted and simple-average TCA summary across a grouping dimension."""

    dimension: str
    bucket_value: str
    order_count: int
    valid_is_count: int
    insufficient_data_count: int
    quarantined_count: int
    low_sample_warning: bool
    total_benchmark_notional_reporting: Decimal
    total_executed_notional_reporting: Decimal
    avg_fill_rate_pct: Optional[Decimal]
    weighted_delay_bps: Optional[Decimal]
    weighted_execution_bps: Optional[Decimal]
    weighted_fees_bps: Optional[Decimal]
    weighted_opportunity_bps: Optional[Decimal]
    weighted_total_is_bps: Optional[Decimal]
    weighted_arrival_slippage_bps: Optional[Decimal]
    weighted_vwap_slippage_bps: Optional[Decimal]
    weighted_twap_slippage_bps: Optional[Decimal]
    weighted_close_slippage_bps: Optional[Decimal]
    total_is_cost_reporting: Optional[Decimal]
    status: DataQualityStatus
    reason_codes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        def _s(v: Optional[Decimal]) -> Optional[str]:
            return str(v) if v is not None else None

        return {
            "dimension": self.dimension,
            "bucket_value": self.bucket_value,
            "order_count": self.order_count,
            "valid_is_count": self.valid_is_count,
            "insufficient_data_count": self.insufficient_data_count,
            "quarantined_count": self.quarantined_count,
            "low_sample_warning": self.low_sample_warning,
            "total_benchmark_notional_reporting": str(self.total_benchmark_notional_reporting),
            "total_executed_notional_reporting": str(self.total_executed_notional_reporting),
            "avg_fill_rate_pct": _s(self.avg_fill_rate_pct),
            "weighted_delay_bps": _s(self.weighted_delay_bps),
            "weighted_execution_bps": _s(self.weighted_execution_bps),
            "weighted_fees_bps": _s(self.weighted_fees_bps),
            "weighted_opportunity_bps": _s(self.weighted_opportunity_bps),
            "weighted_total_is_bps": _s(self.weighted_total_is_bps),
            "weighted_arrival_slippage_bps": _s(self.weighted_arrival_slippage_bps),
            "weighted_vwap_slippage_bps": _s(self.weighted_vwap_slippage_bps),
            "weighted_twap_slippage_bps": _s(self.weighted_twap_slippage_bps),
            "weighted_close_slippage_bps": _s(self.weighted_close_slippage_bps),
            "total_is_cost_reporting": _s(self.total_is_cost_reporting),
            "status": self.status.value,
            "reason_codes": list(self.reason_codes),
        }


@dataclass(frozen=True)
class VenueAttributionBucket:
    """Child-fill level venue execution quality breakdown."""

    venue: str
    fill_count: int
    total_qty: Decimal
    total_notional_reporting: Decimal
    passive_share_pct: Decimal
    weighted_effective_half_spread_bps: Optional[Decimal]
    weighted_arrival_slippage_bps: Optional[Decimal]
    weighted_explicit_fee_bps: Optional[Decimal]
    weighted_markout_60s_bps: Optional[Decimal]
    weighted_markout_300s_bps: Optional[Decimal]
    low_sample_warning: bool

    def to_dict(self) -> Dict[str, Any]:
        def _s(v: Optional[Decimal]) -> Optional[str]:
            return str(v) if v is not None else None

        return {
            "venue": self.venue,
            "fill_count": self.fill_count,
            "total_qty": str(self.total_qty),
            "total_notional_reporting": str(self.total_notional_reporting),
            "passive_share_pct": str(self.passive_share_pct),
            "weighted_effective_half_spread_bps": _s(self.weighted_effective_half_spread_bps),
            "weighted_arrival_slippage_bps": _s(self.weighted_arrival_slippage_bps),
            "weighted_explicit_fee_bps": _s(self.weighted_explicit_fee_bps),
            "weighted_markout_60s_bps": _s(self.weighted_markout_60s_bps),
            "weighted_markout_300s_bps": _s(self.weighted_markout_300s_bps),
            "low_sample_warning": self.low_sample_warning,
        }


@dataclass(frozen=True)
class ScheduleComparison:
    """Side-by-side basis-point cost decomposition comparing two execution schedules."""

    schedule_a: AggregateBucket
    schedule_b: AggregateBucket
    delta_delay_bps: Optional[Decimal]
    delta_execution_bps: Optional[Decimal]
    delta_fees_bps: Optional[Decimal]
    delta_opportunity_bps: Optional[Decimal]
    delta_total_is_bps: Optional[Decimal]
    delta_vwap_slippage_bps: Optional[Decimal]
    delta_total_cost_reporting: Optional[Decimal]
    lower_cost_schedule: Optional[str]
    caveat_notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        def _s(v: Optional[Decimal]) -> Optional[str]:
            return str(v) if v is not None else None

        return {
            "schedule_a": self.schedule_a.to_dict(),
            "schedule_b": self.schedule_b.to_dict(),
            "delta_b_minus_a": {
                "delay_bps": _s(self.delta_delay_bps),
                "execution_bps": _s(self.delta_execution_bps),
                "fees_bps": _s(self.delta_fees_bps),
                "opportunity_bps": _s(self.delta_opportunity_bps),
                "total_is_bps": _s(self.delta_total_is_bps),
                "vwap_slippage_bps": _s(self.delta_vwap_slippage_bps),
                "total_cost_reporting": _s(self.delta_total_cost_reporting),
            },
            "lower_cost_schedule": self.lower_cost_schedule,
            "caveat_notes": list(self.caveat_notes),
        }


@dataclass(frozen=True)
class TCARunReport:
    """Complete, auditable output of a single TCA analysis run."""

    run_id: str
    correlation_id: str
    created_at_utc: datetime
    config_version: str
    config_fingerprint: str
    input_fingerprint: str
    reporting_currency: str
    parent_results: Tuple[ParentTCAResult, ...]
    aggregations: Dict[str, Tuple[AggregateBucket, ...]]
    venue_attribution: Tuple[VenueAttributionBucket, ...]
    schedule_comparison: Optional[ScheduleComparison]
    summary_counts: Dict[str, int]
    audit_notes: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "metadata": {
                "run_id": self.run_id,
                "correlation_id": self.correlation_id,
                "created_at_utc": self.created_at_utc.isoformat(),
                "config_version": self.config_version,
                "config_fingerprint": self.config_fingerprint,
                "input_fingerprint": self.input_fingerprint,
                "reporting_currency": self.reporting_currency,
                "summary_counts": self.summary_counts,
                "audit_notes": list(self.audit_notes),
            },
            "schedule_comparison": self.schedule_comparison.to_dict() if self.schedule_comparison else None,
            "aggregations": {
                dim: [b.to_dict() for b in buckets]
                for dim, buckets in self.aggregations.items()
            },
            "venue_attribution": [v.to_dict() for v in self.venue_attribution],
            "parent_results": [p.to_dict() for p in self.parent_results],
        }
