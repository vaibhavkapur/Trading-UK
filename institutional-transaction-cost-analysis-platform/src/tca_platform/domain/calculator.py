"""Side-aware benchmark slippage, Perold Implementation Shortfall decomposition, and child-fill attribution."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from .config import TCAConfig
from .fx import FxConverter
from .market_data import MarketTapeIndex
from .models import (
    BenchmarkSet,
    ChildFill,
    ChildFillMetrics,
    DataQualityStatus,
    ImplementationShortfall,
    OrderSizeBucket,
    ParentTCAResult,
    ReconciledOrder,
    Side,
)

BPS_FACTOR = Decimal("10000")


def signed_slippage_bps(
    side: Side,
    exec_price: Decimal,
    benchmark_price: Decimal,
    config: TCAConfig,
) -> Decimal:
    """Compute signed execution slippage in basis points.

    Convention (institutional standard):
      - Positive bps = adverse cost / shortfall (bought above benchmark or sold below benchmark)
      - Negative bps = price improvement / savings (bought below benchmark or sold above benchmark)

    Formula: side.sign * ((exec_price - benchmark_price) / benchmark_price) * 10_000
    """
    if benchmark_price <= Decimal("0"):
        raise ValueError(f"Benchmark price must be strictly positive, got {benchmark_price}")
    raw_bps = side.sign * ((exec_price - benchmark_price) / benchmark_price) * BPS_FACTOR
    return config.quantize_bps(raw_bps)


def classify_order_size_bucket(
    target_qty: Decimal,
    adv_shares: Optional[Decimal],
    config: TCAConfig,
) -> Tuple[Optional[Decimal], OrderSizeBucket]:
    """Classify order size as fraction of ADV into SMALL, MEDIUM, LARGE, or UNKNOWN."""
    if adv_shares is None or adv_shares <= Decimal("0"):
        return None, OrderSizeBucket.UNKNOWN
    pct_adv = target_qty / adv_shares
    if pct_adv < config.small_max_pct_adv:
        return pct_adv, OrderSizeBucket.SMALL
    if pct_adv <= config.medium_max_pct_adv:
        return pct_adv, OrderSizeBucket.MEDIUM
    return pct_adv, OrderSizeBucket.LARGE


class TCACalculator:
    """Core domain calculator computing child-level and parent-level Transaction Cost Analysis."""

    def __init__(
        self,
        tape: MarketTapeIndex,
        fx: FxConverter,
        config: TCAConfig,
    ) -> None:
        self._tape = tape
        self._fx = fx
        self._config = config

    def evaluate_order(self, reconciled: ReconciledOrder) -> ParentTCAResult:
        parent = reconciled.parent
        cfg = self._config
        order_reasons: List[str] = []

        # Resolve FX conversion as-of arrival_ts into reporting currency
        fx_rate, fx_ts, fx_status, fx_reasons = self._fx.get_rate(
            parent.currency, cfg.reporting_currency, parent.arrival_ts
        )
        order_reasons.extend(fx_reasons)

        benchmarks = self._tape.compute_benchmark_set(
            instrument=parent.instrument,
            currency=parent.currency,
            decision_ts=parent.decision_ts,
            arrival_ts=parent.arrival_ts,
            completion_ts=parent.completion_ts,
            fx_to_reporting=fx_rate,
        )

        # Evaluate child fills
        child_metrics = tuple(
            self._evaluate_child_fill(
                fill=fill,
                arrival_price=benchmarks.arrival.price,
            )
            for fill in reconciled.fills
        )

        executed_notional_local = cfg.quantize_money(
            sum((f.fill_qty * f.fill_price for f in reconciled.fills), Decimal("0"))
        )
        executed_notional_reporting = (
            cfg.quantize_money(executed_notional_local * fx_rate)
            if fx_rate is not None
            else None
        )

        fill_rate_pct = cfg.quantize_bps((reconciled.filled_qty / parent.target_qty) * Decimal("100"))
        pct_adv, size_bucket = classify_order_size_bucket(parent.target_qty, parent.adv_shares, cfg)
        participation_rate_pct: Optional[Decimal] = None
        if benchmarks.tape_volume_in_window > Decimal("0"):
            participation_rate_pct = cfg.quantize_bps(
                (reconciled.filled_qty / benchmarks.tape_volume_in_window) * Decimal("100")
            )

        # Handle quarantined reconciliation failure cleanly without polluting metrics
        if reconciled.quarantined:
            quarantine_reasons = tuple(
                dict.fromkeys([*(i.code for i in reconciled.issues if i.severity == "ERROR"), *order_reasons])
            )
            empty_is = ImplementationShortfall(
                benchmark_notional_local=None,
                benchmark_notional_reporting=None,
                delay_cost_local=None,
                execution_cost_local=None,
                explicit_fees_local=cfg.quantize_money(reconciled.total_fees.total),
                opportunity_cost_local=None,
                total_is_local=None,
                delay_cost_reporting=None,
                execution_cost_reporting=None,
                explicit_fees_reporting=(
                    cfg.quantize_money(reconciled.total_fees.total * fx_rate) if fx_rate is not None else None
                ),
                opportunity_cost_reporting=None,
                total_is_reporting=None,
                delay_cost_bps=None,
                execution_cost_bps=None,
                explicit_fees_bps=None,
                opportunity_cost_bps=None,
                total_is_bps=None,
                status=DataQualityStatus.QUARANTINED,
                reason_codes=quarantine_reasons,
            )
            return ParentTCAResult(
                parent_order_id=parent.parent_order_id,
                instrument=parent.instrument,
                side=parent.side,
                strategy=parent.strategy,
                schedule_id=parent.schedule_id,
                broker=parent.broker,
                portfolio_id=parent.portfolio_id,
                currency=parent.currency,
                reporting_currency=cfg.reporting_currency,
                fx_rate_used=fx_rate,
                fx_rate_ts=fx_ts,
                decision_ts=parent.decision_ts,
                arrival_ts=parent.arrival_ts,
                completion_ts=parent.completion_ts,
                target_qty=parent.target_qty,
                filled_qty=reconciled.filled_qty,
                unfilled_qty=reconciled.unfilled_qty,
                fill_rate_pct=fill_rate_pct,
                pct_adv=pct_adv,
                order_size_bucket=size_bucket,
                participation_rate_pct=participation_rate_pct,
                vwap_exec_price=cfg.quantize_price(reconciled.vwap_exec_price)
                if reconciled.vwap_exec_price is not None
                else None,
                executed_notional_local=executed_notional_local,
                executed_notional_reporting=executed_notional_reporting,
                fees_breakdown_local=reconciled.total_fees,
                benchmarks=benchmarks,
                implementation_shortfall=empty_is,
                arrival_slippage_bps=None,
                vwap_slippage_bps=None,
                twap_slippage_bps=None,
                close_slippage_bps=None,
                child_metrics=child_metrics,
                reconciliation_issues=reconciled.issues,
                status=DataQualityStatus.QUARANTINED,
                reason_codes=quarantine_reasons,
            )

        # Compute benchmark slippages on executed shares (only when benchmark is valid/degraded and filled_qty > 0)
        exec_px = reconciled.vwap_exec_price
        arrival_slip = (
            signed_slippage_bps(parent.side, exec_px, benchmarks.arrival.price, cfg)
            if exec_px is not None and benchmarks.arrival.price is not None
            else None
        )
        vwap_slip = (
            signed_slippage_bps(parent.side, exec_px, benchmarks.interval_vwap.price, cfg)
            if exec_px is not None and benchmarks.interval_vwap.price is not None
            else None
        )
        twap_slip = (
            signed_slippage_bps(parent.side, exec_px, benchmarks.interval_twap.price, cfg)
            if exec_px is not None and benchmarks.interval_twap.price is not None
            else None
        )
        close_slip = (
            signed_slippage_bps(parent.side, exec_px, benchmarks.close.price, cfg)
            if exec_px is not None and benchmarks.close.price is not None
            else None
        )

        # Compute exact Perold Implementation Shortfall decomposition
        is_decomp = self._compute_implementation_shortfall(
            reconciled=reconciled,
            benchmarks=benchmarks,
            fx_rate=fx_rate,
            fx_status=fx_status,
            fx_reasons=fx_reasons,
        )

        # Roll up overall order status and machine-readable reason codes
        all_reasons: List[str] = []
        all_reasons.extend(is_decomp.reason_codes)
        for obs in (benchmarks.decision, benchmarks.arrival, benchmarks.interval_vwap, benchmarks.interval_twap, benchmarks.close):
            if obs.status != DataQualityStatus.VALID:
                all_reasons.extend(obs.reason_codes)
        for issue in reconciled.issues:
            if issue.severity in ("WARNING", "ERROR"):
                all_reasons.append(issue.code)
        dedup_reasons = tuple(dict.fromkeys(all_reasons))

        if is_decomp.status == DataQualityStatus.INSUFFICIENT_DATA or fx_status == DataQualityStatus.INSUFFICIENT_DATA:
            overall_status = DataQualityStatus.INSUFFICIENT_DATA
        elif (
            is_decomp.status == DataQualityStatus.DEGRADED
            or benchmarks.interval_vwap.status != DataQualityStatus.VALID
            or benchmarks.interval_twap.status != DataQualityStatus.VALID
            or any(i.severity == "WARNING" for i in reconciled.issues)
        ):
            overall_status = DataQualityStatus.DEGRADED
        else:
            overall_status = DataQualityStatus.VALID

        return ParentTCAResult(
            parent_order_id=parent.parent_order_id,
            instrument=parent.instrument,
            side=parent.side,
            strategy=parent.strategy,
            schedule_id=parent.schedule_id,
            broker=parent.broker,
            portfolio_id=parent.portfolio_id,
            currency=parent.currency,
            reporting_currency=cfg.reporting_currency,
            fx_rate_used=fx_rate,
            fx_rate_ts=fx_ts,
            decision_ts=parent.decision_ts,
            arrival_ts=parent.arrival_ts,
            completion_ts=parent.completion_ts,
            target_qty=parent.target_qty,
            filled_qty=reconciled.filled_qty,
            unfilled_qty=reconciled.unfilled_qty,
            fill_rate_pct=fill_rate_pct,
            pct_adv=pct_adv,
            order_size_bucket=size_bucket,
            participation_rate_pct=participation_rate_pct,
            vwap_exec_price=cfg.quantize_price(exec_px) if exec_px is not None else None,
            executed_notional_local=executed_notional_local,
            executed_notional_reporting=executed_notional_reporting,
            fees_breakdown_local=reconciled.total_fees,
            benchmarks=benchmarks,
            implementation_shortfall=is_decomp,
            arrival_slippage_bps=arrival_slip,
            vwap_slippage_bps=vwap_slip,
            twap_slippage_bps=twap_slip,
            close_slippage_bps=close_slip,
            child_metrics=child_metrics,
            reconciliation_issues=reconciled.issues,
            status=overall_status,
            reason_codes=dedup_reasons,
        )

    def _compute_implementation_shortfall(
        self,
        reconciled: ReconciledOrder,
        benchmarks: BenchmarkSet,
        fx_rate: Optional[Decimal],
        fx_status: DataQualityStatus,
        fx_reasons: Tuple[str, ...],
    ) -> ImplementationShortfall:
        parent = reconciled.parent
        cfg = self._config
        reasons: List[str] = list(fx_reasons)

        p_dec = benchmarks.decision.price
        p_arr = benchmarks.arrival.price
        p_close = benchmarks.close.price
        q_target = parent.target_qty
        q_filled = reconciled.filled_qty
        q_unfilled = reconciled.unfilled_qty
        s = parent.side.sign
        fees_local = reconciled.total_fees.total
        fees_rep = cfg.quantize_money(fees_local * fx_rate) if fx_rate is not None else None

        if p_dec is None or p_arr is None:
            if p_dec is None:
                reasons.extend(benchmarks.decision.reason_codes or ("MISSING_DECISION_PRICE",))
            if p_arr is None:
                reasons.extend(benchmarks.arrival.reason_codes or ("MISSING_ARRIVAL_PRICE",))
            return ImplementationShortfall(
                benchmark_notional_local=None,
                benchmark_notional_reporting=None,
                delay_cost_local=None,
                execution_cost_local=None,
                explicit_fees_local=cfg.quantize_money(fees_local),
                opportunity_cost_local=None,
                total_is_local=None,
                delay_cost_reporting=None,
                execution_cost_reporting=None,
                explicit_fees_reporting=fees_rep,
                opportunity_cost_reporting=None,
                total_is_reporting=None,
                delay_cost_bps=None,
                execution_cost_bps=None,
                explicit_fees_bps=None,
                opportunity_cost_bps=None,
                total_is_bps=None,
                status=DataQualityStatus.INSUFFICIENT_DATA,
                reason_codes=tuple(dict.fromkeys(reasons)),
            )

        benchmark_notional_local = q_target * p_dec
        benchmark_notional_rep = (
            cfg.quantize_money(benchmark_notional_local * fx_rate) if fx_rate is not None else None
        )

        # Component 1: Delay cost on executed shares
        delay_local_raw = s * q_filled * (p_arr - p_dec)

        # Component 2: Execution slippage / market impact (arrival-to-fill) on executed shares
        if q_filled > Decimal("0") and reconciled.vwap_exec_price is not None:
            exec_local_raw = s * q_filled * (reconciled.vwap_exec_price - p_arr)
        else:
            exec_local_raw = Decimal("0")

        # Component 3: Explicit fees & taxes (always positive cost)
        fees_local_raw = fees_local

        # Component 4: Opportunity cost on unfilled shares (requires close price when unfilled_qty > 0)
        opp_local_raw: Optional[Decimal]
        is_status = DataQualityStatus.VALID
        if q_unfilled == Decimal("0"):
            opp_local_raw = Decimal("0")
        elif p_close is not None:
            opp_local_raw = s * q_unfilled * (p_close - p_dec)
            if benchmarks.close.status == DataQualityStatus.DEGRADED:
                is_status = DataQualityStatus.DEGRADED
                reasons.extend(benchmarks.close.reason_codes)
        else:
            opp_local_raw = None
            is_status = DataQualityStatus.INSUFFICIENT_DATA
            reasons.append("MISSING_CLOSE_FOR_OPPORTUNITY_COST")

        if fx_status == DataQualityStatus.INSUFFICIENT_DATA:
            is_status = DataQualityStatus.INSUFFICIENT_DATA

        total_is_local_raw: Optional[Decimal] = (
            delay_local_raw + exec_local_raw + fees_local_raw + opp_local_raw
            if opp_local_raw is not None
            else None
        )

        def _bps(val: Optional[Decimal]) -> Optional[Decimal]:
            if val is None or benchmark_notional_local <= Decimal("0"):
                return None
            return cfg.quantize_bps((val / benchmark_notional_local) * BPS_FACTOR)

        def _rep(val: Optional[Decimal]) -> Optional[Decimal]:
            if val is None or fx_rate is None:
                return None
            return cfg.quantize_money(val * fx_rate)

        return ImplementationShortfall(
            benchmark_notional_local=cfg.quantize_money(benchmark_notional_local),
            benchmark_notional_reporting=benchmark_notional_rep,
            delay_cost_local=cfg.quantize_money(delay_local_raw),
            execution_cost_local=cfg.quantize_money(exec_local_raw),
            explicit_fees_local=cfg.quantize_money(fees_local_raw),
            opportunity_cost_local=cfg.quantize_money(opp_local_raw) if opp_local_raw is not None else None,
            total_is_local=cfg.quantize_money(total_is_local_raw) if total_is_local_raw is not None else None,
            delay_cost_reporting=_rep(delay_local_raw),
            execution_cost_reporting=_rep(exec_local_raw),
            explicit_fees_reporting=_rep(fees_local_raw),
            opportunity_cost_reporting=_rep(opp_local_raw),
            total_is_reporting=_rep(total_is_local_raw),
            delay_cost_bps=_bps(delay_local_raw),
            execution_cost_bps=_bps(exec_local_raw),
            explicit_fees_bps=_bps(fees_local_raw),
            opportunity_cost_bps=_bps(opp_local_raw),
            total_is_bps=_bps(total_is_local_raw),
            status=is_status,
            reason_codes=tuple(dict.fromkeys(reasons)),
        )

    def _evaluate_child_fill(
        self,
        fill: ChildFill,
        arrival_price: Optional[Decimal],
    ) -> ChildFillMetrics:
        cfg = self._config
        reasons: List[str] = []

        local_notional = cfg.quantize_money(fill.fill_qty * fill.fill_price)
        fx_rate, _, fx_status, fx_reasons = self._fx.get_rate(
            fill.currency, cfg.reporting_currency, fill.exec_ts
        )
        reasons.extend(fx_reasons)
        rep_notional = cfg.quantize_money(local_notional * fx_rate) if fx_rate is not None else None

        asof_q, q_status, q_reasons, _ = self._tape.asof_quote(
            fill.instrument, fill.exec_ts, currency=fill.currency
        )
        reasons.extend(q_reasons)

        asof_mid = cfg.quantize_price(asof_q.mid) if asof_q is not None else None
        eff_half_spread = (
            signed_slippage_bps(fill.side, fill.fill_price, asof_q.mid, cfg)
            if asof_q is not None
            else None
        )
        arr_slip = (
            signed_slippage_bps(fill.side, fill.fill_price, arrival_price, cfg)
            if arrival_price is not None
            else None
        )

        fee_local = cfg.quantize_money(fill.fees.total)
        fee_rep = cfg.quantize_money(fee_local * fx_rate) if fx_rate is not None else None
        fee_bps = (
            cfg.quantize_bps((fee_local / local_notional) * BPS_FACTOR)
            if local_notional > Decimal("0")
            else None
        )

        # Post-trade markout: positive = price moved in our side's direction after fill (favorable / permanent impact)
        markouts: Dict[str, Optional[Decimal]] = {}
        for horizon in cfg.markout_horizons_seconds:
            mq = self._tape.markout_quote(fill.instrument, fill.exec_ts, horizon, currency=fill.currency)
            key = f"{horizon}s"
            if mq is not None and fill.fill_price > Decimal("0"):
                # Signed post-fill move: side.sign * (mid_{t+h} - fill_price) / fill_price * 10_000
                raw_mo = fill.side.sign * ((mq.mid - fill.fill_price) / fill.fill_price) * BPS_FACTOR
                markouts[key] = cfg.quantize_bps(raw_mo)
            else:
                markouts[key] = None

        if fx_status == DataQualityStatus.INSUFFICIENT_DATA or q_status == DataQualityStatus.INSUFFICIENT_DATA:
            status = DataQualityStatus.DEGRADED if asof_mid is not None or fx_rate is not None else DataQualityStatus.INSUFFICIENT_DATA
        else:
            status = DataQualityStatus.VALID

        return ChildFillMetrics(
            fill_id=fill.fill_id,
            parent_order_id=fill.parent_order_id,
            instrument=fill.instrument,
            side=fill.side,
            venue=fill.venue,
            broker=fill.broker,
            liquidity_flag=fill.liquidity_flag,
            exec_ts=fill.exec_ts,
            fill_qty=fill.fill_qty,
            fill_price=cfg.quantize_price(fill.fill_price),
            local_notional=local_notional,
            reporting_notional=rep_notional,
            currency=fill.currency,
            reporting_currency=cfg.reporting_currency,
            fx_rate_used=fx_rate,
            asof_mid_price=asof_mid,
            effective_half_spread_bps=eff_half_spread,
            arrival_slippage_bps=arr_slip,
            explicit_fee_local=fee_local,
            explicit_fee_reporting=fee_rep,
            explicit_fee_bps=fee_bps,
            markout_bps=markouts,
            status=status,
            reason_codes=tuple(dict.fromkeys(reasons)),
        )
