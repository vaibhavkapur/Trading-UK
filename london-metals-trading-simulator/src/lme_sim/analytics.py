"""Curve-risk attribution, calendar spread decomposition, and stress scenario analytics."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Dict, List

from .ledger import PortfolioLedger
from .market import MarketSnapshot, SyntheticMarketGenerator
from .types import quantize_money, to_decimal


@dataclass(frozen=True)
class PromptExposureBucket:
    symbol: str
    prompt_date: date
    days_from_cash: int
    net_lots: int
    net_tonnes: Decimal
    avg_entry_price: Decimal
    mark_price: Decimal
    unrealized_pnl_usd: Decimal
    delta_per_1usd_move: Decimal  # USD PnL change per +$1/t move at this prompt


@dataclass(frozen=True)
class MetalRiskProfile:
    symbol: str
    net_lots: int
    net_tonnes: Decimal
    gross_lots: int
    gross_tonnes: Decimal
    matched_spread_lots: int
    outright_residual_lots: int
    cash_to_3m_spread: Decimal  # mid(3M) - mid(CASH): >0 contango, <0 backwardation
    parallel_delta_per_1usd: Decimal
    buckets: List[PromptExposureBucket]


@dataclass(frozen=True)
class StressScenarioResult:
    scenario_name: str
    description: str
    regime: str
    cu_cash_price: Decimal
    cu_3m_price: Decimal
    cu_cash_to_3m_spread: Decimal
    unrealized_pnl_usd: Decimal
    pnl_change_vs_base_usd: Decimal
    horizon_carry_usd: Decimal
    stressed_equity_usd: Decimal
    stressed_initial_margin_usd: Decimal
    margin_utilization_ratio: Decimal
    margin_breach: bool


def compute_curve_risk(
    ledger: PortfolioLedger,
    snapshot: MarketSnapshot,
) -> List[MetalRiskProfile]:
    """Decompose portfolio positions into per-metal outright, calendar-spread, and bucket risks."""
    profiles: List[MetalRiskProfile] = []
    symbols = sorted({pos.symbol for pos in ledger.open_positions()})

    for sym in symbols:
        curve = snapshot.get_curve(sym)
        long_lots = 0
        short_lots = 0
        buckets: List[PromptExposureBucket] = []

        for pos in ledger.open_positions():
            if pos.symbol != sym:
                continue
            mark = curve.mid_price_for_prompt(pos.prompt_date)
            days_from_cash = (pos.prompt_date - curve.cash_prompt).days
            if pos.net_lots > 0:
                long_lots += pos.net_lots
            else:
                short_lots += abs(pos.net_lots)

            buckets.append(
                PromptExposureBucket(
                    symbol=sym,
                    prompt_date=pos.prompt_date,
                    days_from_cash=days_from_cash,
                    net_lots=pos.net_lots,
                    net_tonnes=pos.net_tonnes,
                    avg_entry_price=pos.avg_entry_price.quantize(Decimal("0.01")),
                    mark_price=mark,
                    unrealized_pnl_usd=pos.unrealized_pnl(mark),
                    delta_per_1usd_move=quantize_money(pos.net_tonnes),
                )
            )

        spec = ledger.contracts.get(sym)
        net_lots = long_lots - short_lots
        gross_lots = long_lots + short_lots
        matched_spread = min(long_lots, short_lots)
        outright_res = abs(net_lots)
        cash_d = curve.tenor_points["CASH"][0]
        three_m_d = curve.tenor_points["3M"][0]
        spread_c_3m = curve.calendar_spread(cash_d, three_m_d)

        profiles.append(
            MetalRiskProfile(
                symbol=sym,
                net_lots=net_lots,
                net_tonnes=spec.lots_to_tonnes(net_lots),
                gross_lots=gross_lots,
                gross_tonnes=spec.lots_to_tonnes(gross_lots),
                matched_spread_lots=matched_spread,
                outright_residual_lots=outright_res,
                cash_to_3m_spread=spread_c_3m,
                parallel_delta_per_1usd=quantize_money(spec.lots_to_tonnes(net_lots)),
                buckets=buckets,
            )
        )
    return profiles


def run_stress_scenarios(
    ledger: PortfolioLedger,
    base_snapshot: MarketSnapshot,
    market_gen: SyntheticMarketGenerator,
    scenarios: List[Dict[str, Any]],
    max_margin_utilization: Decimal = Decimal("0.80"),
) -> List[StressScenarioResult]:
    """Evaluate contango, backwardation, and margin shock scenarios on the current book."""
    base_summary = ledger.summary(base_snapshot)
    results: List[StressScenarioResult] = []

    for sc in scenarios:
        name = str(sc["name"])
        desc = str(sc.get("description", ""))
        regime = str(sc.get("regime", "contango"))
        spot_shock = to_decimal(sc.get("spot_shock_pct", "0.00"), "spot_shock_pct")
        slope = to_decimal(sc.get("curve_slope_bps_per_month", "45"), "curve_slope_bps_per_month")
        fin_rate = to_decimal(sc.get("annual_financing_rate", "0.0525"), "annual_financing_rate")
        im_mult = to_decimal(
            sc.get("initial_margin_multiplier", "1.00"), "initial_margin_multiplier"
        )
        depth_scale = to_decimal(sc.get("depth_scale", "1.00"), "depth_scale")
        horizon_days = int(sc.get("horizon_days", 30))

        stressed_snap = market_gen.generate_snapshot(
            snapshot_id=f"stress-{name}",
            valuation_date=base_snapshot.valuation_date,
            as_of_utc=base_snapshot.as_of_utc,
            regime=regime,
            spot_shock_pct=spot_shock,
            curve_slope_bps_per_month=slope,
            depth_scale=depth_scale,
        )

        # Evaluate unrealized PnL and projected horizon carry without mutating the live ledger
        unrealized = Decimal("0.00")
        horizon_carry = Decimal("0.00")
        day_frac = Decimal(horizon_days) / Decimal(ledger.day_count_basis)

        for pos in ledger.open_positions():
            spec = ledger.contracts.get(pos.symbol)
            mark = stressed_snap.get_curve(pos.symbol).mid_price_for_prompt(pos.prompt_date)
            unrealized = quantize_money(unrealized + pos.unrealized_pnl(mark))
            fin = quantize_money(-(pos.net_tonnes * mark) * fin_rate * day_frac)
            rent = (
                quantize_money(-pos.net_tonnes * spec.warehouse_rent_per_tonne_day * Decimal(horizon_days))
                if pos.net_lots > 0
                else Decimal("0.00")
            )
            horizon_carry = quantize_money(horizon_carry + fin + rent)

        stressed_im = ledger.calculate_initial_margin(stressed_snap, margin_multiplier=im_mult)
        stressed_equity = quantize_money(ledger.cash_balance_usd + unrealized + horizon_carry)
        pnl_vs_base = quantize_money(unrealized - base_summary.unrealized_pnl_usd)

        if stressed_equity <= Decimal("0"):
            util = Decimal("9.9999")
        else:
            util = (stressed_im / stressed_equity).quantize(Decimal("0.0001"))

        cu_curve = stressed_snap.get_curve("CU_SYN")
        cu_cash_d, cu_cash_px = cu_curve.tenor_points["CASH"]
        cu_3m_d, cu_3m_px = cu_curve.tenor_points["3M"]

        results.append(
            StressScenarioResult(
                scenario_name=name,
                description=desc,
                regime=regime,
                cu_cash_price=cu_cash_px,
                cu_3m_price=cu_3m_px,
                cu_cash_to_3m_spread=cu_curve.calendar_spread(cu_cash_d, cu_3m_d),
                unrealized_pnl_usd=unrealized,
                pnl_change_vs_base_usd=pnl_vs_base,
                horizon_carry_usd=horizon_carry,
                stressed_equity_usd=stressed_equity,
                stressed_initial_margin_usd=stressed_im,
                margin_utilization_ratio=util,
                margin_breach=(util > max_margin_utilization),
            )
        )

    return results
