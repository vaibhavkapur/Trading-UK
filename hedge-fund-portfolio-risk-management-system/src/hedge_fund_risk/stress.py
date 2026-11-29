"""Liquidity proxy analytics and historical/synthetic multi-asset stress testing."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from .config import RiskConfig
from .models import (
    LiquidityPositionMetric,
    LiquiditySummary,
    StressScenario,
    StressScenarioResult,
    ValuationSnapshot,
    round_money,
    to_decimal,
)


def load_stress_scenarios(path: Path) -> Tuple[Tuple[StressScenario, ...], str]:
    """Load stress scenarios JSON fixture and return scenarios plus SHA-256 hash."""
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()[:16]
    payload = json.loads(raw.decode("utf-8"))
    scenarios: List[StressScenario] = []
    for item in payload.get("scenarios", []):
        scenarios.append(
            StressScenario(
                scenario_id=str(item["scenario_id"]),
                name=str(item["name"]),
                category=str(item["category"]),
                description=str(item["description"]),
                factor_shocks={str(k): float(v) for k, v in item.get("factor_shocks", {}).items()},
                fx_shocks={str(k).upper(): float(v) for k, v in item.get("fx_shocks", {}).items()},
                liquidity_spread_multiplier=float(item.get("liquidity_spread_multiplier", 1.0)),
            )
        )
    return tuple(scenarios), digest


def _liquidity_bucket(dtl: float, buckets_days: Sequence[int]) -> str:
    prev = 0
    for b in buckets_days:
        if dtl <= float(b):
            return f"<= {b}d" if prev == 0 else f"{prev}-{b}d"
        prev = b
    return f"> {buckets_days[-1]}d" if buckets_days else "> 20d"


def compute_liquidity_summary(
    snapshot: ValuationSnapshot,
    config: RiskConfig,
) -> LiquiditySummary:
    """Compute ADV days-to-liquidate proxies, horizon buckets, and normal exit cost estimates."""
    part_rate = config.liquidity.max_adv_participation_rate
    haircut_bps_per_dtl = config.liquidity.stress_haircut_bps_per_dtl
    buckets = config.liquidity.buckets_days

    pos_metrics: List[LiquidityPositionMetric] = []
    bucket_gross: Dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    total_gross = Decimal("0.00")
    illiquid_over_5d_gross = Decimal("0.00")
    total_cost = Decimal("0.00")
    weighted_dtl_num = 0.0
    max_dtl = 0.0

    for vp in snapshot.valued_positions:
        abs_mv = abs(vp.market_value_gbp)
        total_gross += abs_mv
        adv = vp.quote.adv_units
        max_daily = adv * to_decimal(part_rate)
        abs_qty = abs(vp.position.quantity)
        if max_daily > Decimal("0"):
            dtl = float(abs_qty / max_daily)
        else:
            dtl = 999.0

        bucket = _liquidity_bucket(dtl, buckets)
        bucket_gross[bucket] += abs_mv
        if dtl > 5.0:
            illiquid_over_5d_gross += abs_mv

        # Normal exit cost = half bid-ask spread + market impact haircut for positions taking >1d
        half_spread_bps = 0.5 * vp.quote.bid_ask_bps
        impact_bps = haircut_bps_per_dtl * max(0.0, dtl - 1.0)
        total_bps = half_spread_bps + impact_bps
        est_cost = round_money(
            abs_mv * to_decimal(total_bps / 10000.0),
            decimal_places=config.money_decimal_places,
            rounding_mode=config.rounding_mode,
        )
        total_cost += est_cost
        weighted_dtl_num += float(abs_mv) * dtl
        if dtl > max_dtl:
            max_dtl = dtl

        pos_metrics.append(
            LiquidityPositionMetric(
                instrument_id=vp.position.instrument_id,
                abs_market_value_gbp=abs_mv,
                adv_units=adv,
                max_daily_units=round_money(max_daily, 2, config.rounding_mode),
                days_to_liquidate=round(dtl, 4),
                bucket=bucket,
                bid_ask_bps=vp.quote.bid_ask_bps,
                est_liquidation_cost_gbp=est_cost,
            )
        )

    pos_metrics.sort(key=lambda m: m.days_to_liquidate, reverse=True)
    total_gross_f = float(total_gross)
    weighted_avg_dtl = (weighted_dtl_num / total_gross_f) if total_gross_f > 0.0 else 0.0
    illiquid_pct = (float(illiquid_over_5d_gross) / total_gross_f) if total_gross_f > 0.0 else 0.0

    bucket_pct = {
        b: (float(val) / total_gross_f) if total_gross_f > 0.0 else 0.0
        for b, val in sorted(bucket_gross.items())
    }

    return LiquiditySummary(
        positions=tuple(pos_metrics),
        weighted_avg_dtl=round(weighted_avg_dtl, 4),
        max_dtl=round(max_dtl, 4),
        bucket_breakdown_pct_gross=bucket_pct,
        illiquid_over_5d_pct_gross=illiquid_pct,
        total_normal_liquidation_cost_gbp=round_money(
            total_cost, config.money_decimal_places, config.rounding_mode
        ),
    )


def run_stress_scenarios(
    snapshot: ValuationSnapshot,
    scenarios: Sequence[StressScenario],
    liquidity: LiquiditySummary,
    config: RiskConfig,
) -> Tuple[StressScenarioResult, ...]:
    """Evaluate historical and synthetic multi-asset stress shocks (including FX and liquidity costs)."""
    nav_float = float(snapshot.nav_gbp)
    if nav_float <= 0.0:
        raise ValueError(f"Portfolio NAV must be positive for stress testing; got {nav_float}")

    results: List[StressScenarioResult] = []
    for scen in scenarios:
        pos_pnls: List[Tuple[str, Decimal]] = []
        by_asset: Dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
        total_pnl = Decimal("0.00")

        for vp in snapshot.valued_positions:
            ccy = vp.position.currency
            fx_shock = scen.fx_shocks.get(ccy, 0.0) if ccy != snapshot.base_currency else 0.0

            if vp.position.is_nonlinear and vp.quote.underlying_price is not None:
                # Second-order delta-gamma stress approximation for equity options
                # Underlying shock inferred from equity factor betas (use absolute factor beta sign)
                underlying_ret = 0.0
                for factor_name, beta in vp.quote.factor_betas.items():
                    if factor_name in scen.factor_shocks:
                        underlying_ret += abs(beta) * scen.factor_shocks[factor_name]
                s0 = float(vp.quote.underlying_price)
                ds = s0 * underlying_ret
                unit_pnl_local = vp.quote.delta * ds + 0.5 * vp.quote.gamma * (ds ** 2)
                raw_local_pnl = (
                    float(vp.position.quantity)
                    * float(vp.position.contract_multiplier)
                    * unit_pnl_local
                )
                mv_local_f = float(vp.market_value_local)
                # Long option value cannot fall below zero
                if vp.position.quantity > Decimal("0") and (mv_local_f + raw_local_pnl) < 0.0:
                    raw_local_pnl = -mv_local_f
                new_mv_gbp = (mv_local_f + raw_local_pnl) * float(vp.fx_rate_to_gbp) * (1.0 + fx_shock)
                pnl_gbp_f = new_mv_gbp - float(vp.market_value_gbp)
            else:
                local_ret = 0.0
                for factor_name, beta in vp.quote.factor_betas.items():
                    if factor_name in scen.factor_shocks:
                        local_ret += beta * scen.factor_shocks[factor_name]
                # Compounded GBP total return = (1 + r_local)*(1 + r_fx) - 1
                total_ret = (1.0 + local_ret) * (1.0 + fx_shock) - 1.0
                pnl_gbp_f = float(vp.market_value_gbp) * total_ret

            pnl_dec = round_money(
                to_decimal(pnl_gbp_f),
                decimal_places=config.money_decimal_places,
                rounding_mode=config.rounding_mode,
            )
            pos_pnls.append((vp.position.instrument_id, pnl_dec))
            by_asset[vp.position.asset_class] += pnl_dec
            total_pnl += pnl_dec

        # Non-GBP cash FX translation P&L under stress
        for vc in snapshot.valued_cash:
            if vc.currency == snapshot.base_currency:
                continue
            fx_shock = scen.fx_shocks.get(vc.currency, 0.0)
            if fx_shock == 0.0:
                continue
            cash_pnl = round_money(
                vc.gbp_value * to_decimal(fx_shock),
                decimal_places=config.money_decimal_places,
                rounding_mode=config.rounding_mode,
            )
            pos_pnls.append((f"CASH_{vc.currency}", cash_pnl))
            by_asset["cash_fx"] += cash_pnl
            total_pnl += cash_pnl

        total_pnl = round_money(total_pnl, config.money_decimal_places, config.rounding_mode)
        liq_cost = round_money(
            liquidity.total_normal_liquidation_cost_gbp * to_decimal(scen.liquidity_spread_multiplier),
            decimal_places=config.money_decimal_places,
            rounding_mode=config.rounding_mode,
        )
        stressed_total = round_money(
            total_pnl - liq_cost, config.money_decimal_places, config.rounding_mode
        )

        sorted_losers = sorted(pos_pnls, key=lambda x: x[1])[:3]
        sorted_gainers = sorted(pos_pnls, key=lambda x: x[1], reverse=True)[:3]

        pnl_pct = float(total_pnl) / nav_float
        stressed_pct = float(stressed_total) / nav_float
        loss_pct = max(0.0, -stressed_pct)

        results.append(
            StressScenarioResult(
                scenario_id=scen.scenario_id,
                name=scen.name,
                category=scen.category,
                description=scen.description,
                pnl_gbp=total_pnl,
                pnl_pct_nav=pnl_pct,
                liquidity_cost_gbp=liq_cost,
                total_stressed_pnl_gbp=stressed_total,
                total_stressed_pnl_pct_nav=stressed_pct,
                loss_pct_nav=loss_pct,
                by_asset_class_pnl_gbp={
                    k: round_money(v, config.money_decimal_places, config.rounding_mode)
                    for k, v in sorted(by_asset.items())
                },
                top_losers=tuple(sorted_losers),
                top_gainers=tuple(sorted_gainers),
            )
        )

    return tuple(results)
