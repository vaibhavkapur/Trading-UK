"""Multi-dimensional TCA aggregations, venue attribution, sample-size controls, and schedule comparisons."""

from __future__ import annotations

from decimal import Decimal
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .config import TCAConfig
from .models import (
    AggregateBucket,
    ChildFillMetrics,
    DataQualityStatus,
    LiquidityFlag,
    ParentTCAResult,
    ScheduleComparison,
    VenueAttributionBucket,
)

BPS_FACTOR = Decimal("10000")


def _notional_weighted_bps(
    pairs: Sequence[Tuple[Optional[Decimal], Optional[Decimal]]],
    config: TCAConfig,
) -> Optional[Decimal]:
    """Compute notional-weighted average bps strictly excluding missing values (never imputing 0)."""
    num = Decimal("0")
    den = Decimal("0")
    for bps_val, weight in pairs:
        if bps_val is None or weight is None or weight <= Decimal("0"):
            continue
        num += bps_val * weight
        den += weight
    if den <= Decimal("0"):
        return None
    return config.quantize_bps(num / den)


def aggregate_bucket(
    dimension: str,
    bucket_value: str,
    orders: Sequence[ParentTCAResult],
    config: TCAConfig,
) -> AggregateBucket:
    """Aggregate parent orders into a single reporting bucket with explicit data-quality controls."""
    order_count = len(orders)
    quarantined = [o for o in orders if o.status == DataQualityStatus.QUARANTINED]
    non_quarantined = [o for o in orders if o.status != DataQualityStatus.QUARANTINED]
    valid_is = [
        o
        for o in non_quarantined
        if o.implementation_shortfall.total_is_bps is not None
        and o.implementation_shortfall.benchmark_notional_reporting is not None
        and o.implementation_shortfall.benchmark_notional_reporting > Decimal("0")
    ]
    insufficient = [
        o
        for o in non_quarantined
        if o.status == DataQualityStatus.INSUFFICIENT_DATA
        or o.implementation_shortfall.total_is_bps is None
    ]

    total_bench_notional = config.quantize_money(
        sum(
            (
                o.implementation_shortfall.benchmark_notional_reporting
                for o in valid_is
                if o.implementation_shortfall.benchmark_notional_reporting is not None
            ),
            Decimal("0"),
        )
    )
    total_exec_notional = config.quantize_money(
        sum(
            (
                o.executed_notional_reporting
                for o in non_quarantined
                if o.executed_notional_reporting is not None
            ),
            Decimal("0"),
        )
    )

    avg_fill_rate: Optional[Decimal] = None
    if non_quarantined:
        avg_fill_rate = config.quantize_bps(
            sum((o.fill_rate_pct for o in non_quarantined), Decimal("0")) / Decimal(len(non_quarantined))
        )

    # Exact reporting-currency IS aggregation: sum(cost_reporting) / sum(benchmark_notional_reporting) * 10_000
    weighted_delay = _notional_weighted_bps(
        [(o.implementation_shortfall.delay_cost_bps, o.implementation_shortfall.benchmark_notional_reporting) for o in valid_is],
        config,
    )
    weighted_exec = _notional_weighted_bps(
        [(o.implementation_shortfall.execution_cost_bps, o.implementation_shortfall.benchmark_notional_reporting) for o in valid_is],
        config,
    )
    weighted_fees = _notional_weighted_bps(
        [(o.implementation_shortfall.explicit_fees_bps, o.implementation_shortfall.benchmark_notional_reporting) for o in valid_is],
        config,
    )
    weighted_opp = _notional_weighted_bps(
        [(o.implementation_shortfall.opportunity_cost_bps, o.implementation_shortfall.benchmark_notional_reporting) for o in valid_is],
        config,
    )

    total_is_cost_rep: Optional[Decimal] = None
    weighted_total_is: Optional[Decimal] = None
    if valid_is and total_bench_notional > Decimal("0"):
        total_is_cost_rep = config.quantize_money(
            sum(
                (
                    o.implementation_shortfall.total_is_reporting
                    for o in valid_is
                    if o.implementation_shortfall.total_is_reporting is not None
                ),
                Decimal("0"),
            )
        )
        weighted_total_is = config.quantize_bps((total_is_cost_rep / total_bench_notional) * BPS_FACTOR)

    weighted_arrival = _notional_weighted_bps(
        [(o.arrival_slippage_bps, o.executed_notional_reporting) for o in non_quarantined],
        config,
    )
    weighted_vwap = _notional_weighted_bps(
        [(o.vwap_slippage_bps, o.executed_notional_reporting) for o in non_quarantined],
        config,
    )
    weighted_twap = _notional_weighted_bps(
        [(o.twap_slippage_bps, o.executed_notional_reporting) for o in non_quarantined],
        config,
    )
    weighted_close = _notional_weighted_bps(
        [(o.close_slippage_bps, o.executed_notional_reporting) for o in non_quarantined],
        config,
    )

    low_sample_warning = len(valid_is) < config.min_bucket_sample_size
    reasons: List[str] = []
    if len(valid_is) == 0:
        status = DataQualityStatus.INSUFFICIENT_DATA
        reasons.append("NO_VALID_IS_OBSERVATIONS")
    elif low_sample_warning or len(insufficient) > 0 or len(quarantined) > 0:
        status = DataQualityStatus.DEGRADED
        if low_sample_warning:
            reasons.append(f"LOW_SAMPLE_SIZE_LT_{config.min_bucket_sample_size}")
        if insufficient:
            reasons.append("CONTAINS_INSUFFICIENT_DATA_ORDERS")
        if quarantined:
            reasons.append("CONTAINS_QUARANTINED_ORDERS")
    else:
        status = DataQualityStatus.VALID

    return AggregateBucket(
        dimension=dimension,
        bucket_value=bucket_value,
        order_count=order_count,
        valid_is_count=len(valid_is),
        insufficient_data_count=len(insufficient),
        quarantined_count=len(quarantined),
        low_sample_warning=low_sample_warning,
        total_benchmark_notional_reporting=total_bench_notional,
        total_executed_notional_reporting=total_exec_notional,
        avg_fill_rate_pct=avg_fill_rate,
        weighted_delay_bps=weighted_delay,
        weighted_execution_bps=weighted_exec,
        weighted_fees_bps=weighted_fees,
        weighted_opportunity_bps=weighted_opp,
        weighted_total_is_bps=weighted_total_is,
        weighted_arrival_slippage_bps=weighted_arrival,
        weighted_vwap_slippage_bps=weighted_vwap,
        weighted_twap_slippage_bps=weighted_twap,
        weighted_close_slippage_bps=weighted_close,
        total_is_cost_reporting=total_is_cost_rep,
        status=status,
        reason_codes=tuple(reasons),
    )


def aggregate_by_dimension(
    orders: Sequence[ParentTCAResult],
    dimension: str,
    key_fn: Callable[[ParentTCAResult], str],
    config: TCAConfig,
) -> Tuple[AggregateBucket, ...]:
    grouped: Dict[str, List[ParentTCAResult]] = {}
    for order in orders:
        grouped.setdefault(key_fn(order), []).append(order)
    return tuple(
        aggregate_bucket(dimension, k, grouped[k], config)
        for k in sorted(grouped.keys())
    )


def build_all_aggregations(
    orders: Sequence[ParentTCAResult],
    config: TCAConfig,
) -> Dict[str, Tuple[AggregateBucket, ...]]:
    """Produce standard institutional TCA slices across schedule, strategy, broker, size, regime, and instrument."""
    return {
        "overall": (aggregate_bucket("overall", "ALL", orders, config),) if orders else (),
        "schedule": aggregate_by_dimension(orders, "schedule", lambda o: o.schedule_id, config),
        "strategy": aggregate_by_dimension(orders, "strategy", lambda o: o.strategy, config),
        "broker": aggregate_by_dimension(orders, "broker", lambda o: o.broker, config),
        "order_size": aggregate_by_dimension(orders, "order_size", lambda o: o.order_size_bucket.value, config),
        "market_condition": aggregate_by_dimension(
            orders, "market_condition", lambda o: o.benchmarks.market_regime.value, config
        ),
        "instrument": aggregate_by_dimension(orders, "instrument", lambda o: o.instrument, config),
        "currency": aggregate_by_dimension(orders, "currency", lambda o: o.currency, config),
    }


def build_venue_attribution(
    orders: Sequence[ParentTCAResult],
    config: TCAConfig,
) -> Tuple[VenueAttributionBucket, ...]:
    """Aggregate child-fill execution quality by execution venue, excluding quarantined parent orders."""
    by_venue: Dict[str, List[ChildFillMetrics]] = {}
    for order in orders:
        if order.status == DataQualityStatus.QUARANTINED:
            continue
        for child in order.child_metrics:
            by_venue.setdefault(child.venue, []).append(child)

    buckets: List[VenueAttributionBucket] = []
    for venue in sorted(by_venue.keys()):
        fills = by_venue[venue]
        total_qty = sum((f.fill_qty for f in fills), Decimal("0"))
        total_notional = config.quantize_money(
            sum((f.reporting_notional for f in fills if f.reporting_notional is not None), Decimal("0"))
        )
        passive_qty = sum(
            (
                f.fill_qty
                for f in fills
                if f.liquidity_flag in (LiquidityFlag.PASSIVE, LiquidityFlag.MIDPOINT_DARK)
            ),
            Decimal("0"),
        )
        passive_pct = (
            config.quantize_bps((passive_qty / total_qty) * Decimal("100"))
            if total_qty > Decimal("0")
            else Decimal("0")
        )

        w_half_spread = _notional_weighted_bps(
            [(f.effective_half_spread_bps, f.reporting_notional) for f in fills], config
        )
        w_arrival = _notional_weighted_bps(
            [(f.arrival_slippage_bps, f.reporting_notional) for f in fills], config
        )
        w_fee = _notional_weighted_bps(
            [(f.explicit_fee_bps, f.reporting_notional) for f in fills], config
        )
        w_mo60 = _notional_weighted_bps(
            [(f.markout_bps.get("60s"), f.reporting_notional) for f in fills], config
        )
        w_mo300 = _notional_weighted_bps(
            [(f.markout_bps.get("300s"), f.reporting_notional) for f in fills], config
        )
        buckets.append(
            VenueAttributionBucket(
                venue=venue,
                fill_count=len(fills),
                total_qty=total_qty,
                total_notional_reporting=total_notional,
                passive_share_pct=passive_pct,
                weighted_effective_half_spread_bps=w_half_spread,
                weighted_arrival_slippage_bps=w_arrival,
                weighted_explicit_fee_bps=w_fee,
                weighted_markout_60s_bps=w_mo60,
                weighted_markout_300s_bps=w_mo300,
                low_sample_warning=len(fills) < config.min_bucket_sample_size,
            )
        )
    return tuple(buckets)


def compare_schedules(
    schedule_buckets: Sequence[AggregateBucket],
    config: TCAConfig,
    *,
    schedule_a_id: Optional[str] = None,
    schedule_b_id: Optional[str] = None,
) -> Optional[ScheduleComparison]:
    """Compare two execution schedules side-by-side in bps (delta = Schedule B minus Schedule A)."""
    if len(schedule_buckets) < 2:
        return None

    by_id = {b.bucket_value: b for b in schedule_buckets}
    if schedule_a_id and schedule_b_id and schedule_a_id in by_id and schedule_b_id in by_id:
        bucket_a, bucket_b = by_id[schedule_a_id], by_id[schedule_b_id]
    else:
        ordered = sorted(schedule_buckets, key=lambda b: b.bucket_value)
        bucket_a, bucket_b = ordered[0], ordered[1]

    def _diff(b_val: Optional[Decimal], a_val: Optional[Decimal], quant_fn: Callable[[Decimal], Decimal]) -> Optional[Decimal]:
        if a_val is None or b_val is None:
            return None
        return quant_fn(b_val - a_val)

    d_delay = _diff(bucket_b.weighted_delay_bps, bucket_a.weighted_delay_bps, config.quantize_bps)
    d_exec = _diff(bucket_b.weighted_execution_bps, bucket_a.weighted_execution_bps, config.quantize_bps)
    d_fees = _diff(bucket_b.weighted_fees_bps, bucket_a.weighted_fees_bps, config.quantize_bps)
    d_opp = _diff(bucket_b.weighted_opportunity_bps, bucket_a.weighted_opportunity_bps, config.quantize_bps)
    d_total = _diff(bucket_b.weighted_total_is_bps, bucket_a.weighted_total_is_bps, config.quantize_bps)
    d_vwap = _diff(bucket_b.weighted_vwap_slippage_bps, bucket_a.weighted_vwap_slippage_bps, config.quantize_bps)
    d_cost = _diff(bucket_b.total_is_cost_reporting, bucket_a.total_is_cost_reporting, config.quantize_money)

    lower_cost: Optional[str] = None
    if bucket_a.weighted_total_is_bps is not None and bucket_b.weighted_total_is_bps is not None:
        if bucket_a.weighted_total_is_bps < bucket_b.weighted_total_is_bps:
            lower_cost = bucket_a.bucket_value
        elif bucket_b.weighted_total_is_bps < bucket_a.weighted_total_is_bps:
            lower_cost = bucket_b.bucket_value
        else:
            lower_cost = "TIE"

    caveats: List[str] = [
        "Observational schedule comparisons are sensitive to order-mix, alpha decay, and adverse selection; see methodology notes."
    ]
    if bucket_a.low_sample_warning or bucket_b.low_sample_warning:
        caveats.append(
            f"At least one schedule has fewer than {config.min_bucket_sample_size} valid IS orders; statistical confidence is low."
        )
    if (
        bucket_a.avg_fill_rate_pct is not None
        and bucket_b.avg_fill_rate_pct is not None
        and abs(bucket_a.avg_fill_rate_pct - bucket_b.avg_fill_rate_pct) >= Decimal("1.0")
    ):
        caveats.append(
            "Average fill rates differ by >= 1%; opportunity-cost component depends strongly on closing price drift."
        )

    return ScheduleComparison(
        schedule_a=bucket_a,
        schedule_b=bucket_b,
        delta_delay_bps=d_delay,
        delta_execution_bps=d_exec,
        delta_fees_bps=d_fees,
        delta_opportunity_bps=d_opp,
        delta_total_is_bps=d_total,
        delta_vwap_slippage_bps=d_vwap,
        delta_total_cost_reporting=d_cost,
        lower_cost_schedule=lower_cost,
        caveat_notes=tuple(caveats),
    )
