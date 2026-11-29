"""Curve stress scenario engine (parallel ±25bp, steepener, flattener, butterfly, key-rate)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Dict, List, Optional, Sequence

from gilt_analytics.calendar import UKLondonCalendar
from gilt_analytics.config import EngineConfig
from gilt_analytics.conventions import round_gbp
from gilt_analytics.curve.yield_curve import GBPYieldCurve
from gilt_analytics.models import (
    GiltSpec,
    PortfolioRiskSummary,
    ScenarioOutcome,
)


@dataclass(frozen=True)
class ScenarioSpec:
    name: str
    description: str
    parallel_bps: Optional[float] = None
    pillar_shifts_bps: Optional[Dict[float, float]] = None


def default_uk_gilt_scenarios() -> List[ScenarioSpec]:
    """Standard UK gilt desk stress suite including headline ±25bp parallel shifts."""
    return [
        ScenarioSpec(
            name="PARALLEL_-25BP",
            description="Parallel -25bp GBP curve rally (BoE dovish cut / risk-off)",
            parallel_bps=-25.0,
        ),
        ScenarioSpec(
            name="PARALLEL_+25BP",
            description="Parallel +25bp GBP curve sell-off (BoE hawkish hike / supply shock)",
            parallel_bps=+25.0,
        ),
        ScenarioSpec(
            name="PARALLEL_-100BP",
            description="Parallel -100bp severe rally stress",
            parallel_bps=-100.0,
        ),
        ScenarioSpec(
            name="PARALLEL_+100BP",
            description="Parallel +100bp severe sell-off stress",
            parallel_bps=+100.0,
        ),
        ScenarioSpec(
            name="BEAR_STEEPENER",
            description="2Y +10bp, 5Y +15bp, 10Y +25bp, 20Y +35bp, 30Y +40bp (fiscal term-premium shock)",
            pillar_shifts_bps={2.0: 10.0, 5.0: 15.0, 10.0: 25.0, 20.0: 35.0, 30.0: 40.0},
        ),
        ScenarioSpec(
            name="BULL_FLATTENER",
            description="2Y -10bp, 5Y -15bp, 10Y -25bp, 20Y -30bp, 30Y -35bp (disinflation long-end rally)",
            pillar_shifts_bps={2.0: -10.0, 5.0: -15.0, 10.0: -25.0, 20.0: -30.0, 30.0: -35.0},
        ),
        ScenarioSpec(
            name="BUTTERFLY_2S10S30S",
            description="2Y +15bp, 10Y -20bp, 30Y +15bp (belly outperformance butterfly)",
            pillar_shifts_bps={2.0: 15.0, 5.0: -5.0, 10.0: -20.0, 20.0: 0.0, 30.0: 15.0},
        ),
        ScenarioSpec(
            name="KEY_RATE_10Y_+25BP",
            description="Localized +25bp shock at 10Y benchmark pillar",
            pillar_shifts_bps={10.0: 25.0},
        ),
        ScenarioSpec(
            name="KEY_RATE_30Y_+25BP",
            description="Localized +25bp shock at 30Y ultra-long pillar",
            pillar_shifts_bps={30.0: 25.0},
        ),
    ]


def run_curve_scenarios(
    summary: PortfolioRiskSummary,
    gilts_by_isin: Dict[str, GiltSpec],
    base_curve: GBPYieldCurve,
    calendar: UKLondonCalendar,
    config: EngineConfig,
    scenarios: Optional[Sequence[ScenarioSpec]] = None,
) -> List[ScenarioOutcome]:
    """Revalue the entire gilt portfolio under each curve scenario holding Z-spreads constant."""
    suite = list(scenarios) if scenarios is not None else default_uk_gilt_scenarios()
    rmode = config.rounding.rounding_mode
    key_pillars = config.curve.key_rate_pillars_years
    settle = summary.settlement_date

    outcomes: List[ScenarioOutcome] = []
    for spec in suite:
        if spec.parallel_bps is not None:
            stressed_curve = base_curve.parallel_shift(spec.parallel_bps)
            shifts_display = {"ALL": float(spec.parallel_bps)}
        elif spec.pillar_shifts_bps is not None:
            stressed_curve = base_curve.multi_pillar_shift(
                shifts_by_pillar_bps=spec.pillar_shifts_bps,
                key_pillars=key_pillars,
                label=spec.name,
            )
            shifts_display = {f"{k:g}Y": float(v) for k, v in sorted(spec.pillar_shifts_bps.items())}
        else:
            stressed_curve = base_curve
            shifts_display = {}

        stressed_total_dirty = Decimal("0.00")
        pos_pnls: Dict[str, Decimal] = {}
        taylor_total = Decimal("0.00")

        for pv in summary.positions:
            gilt = gilts_by_isin[pv.position.isin]
            z_bps = pv.valuation.z_spread_bps or 0.0
            scale = pv.position.nominal_gbp / Decimal("100")

            # Exact full revaluation holding Z-spread constant
            stressed_p = stressed_curve.dirty_price_gilt_float(gilt, settle, calendar, z_spread_bps=z_bps)
            stressed_mv = round_gbp(Decimal(repr(stressed_p)) * scale, rounding_mode=rmode)
            pos_pnl = round_gbp(stressed_mv - pv.dirty_market_value_gbp, rounding_mode=rmode)

            stressed_total_dirty += stressed_mv
            pos_pnls[pv.position.position_id] = pos_pnl

            # Taylor approximation: 2nd-order duration+convexity for parallel, 1st-order KRDV01 for non-parallel
            if spec.parallel_bps is not None:
                dy_bps = spec.parallel_bps
                dy = dy_bps * 1e-4
                curve_dv01_100 = base_curve.curve_parallel_dv01_per_100(
                    gilt, settle, calendar, bump_bps=1.0, z_spread_bps=z_bps
                )
                first_order = -curve_dv01_100 * float(scale) * dy_bps
                second_order = 0.5 * pv.valuation.convexity * float(pv.dirty_market_value_gbp) * (dy * dy)
                taylor_total += Decimal(repr(first_order + second_order))
            elif spec.pillar_shifts_bps is not None:
                kr_approx = 0.0
                for pillar_y, shift_bps in spec.pillar_shifts_bps.items():
                    label = f"{pillar_y:g}Y"
                    kr_approx -= float(pv.key_rate_dv01_gbp.get(label, Decimal("0.00"))) * shift_bps
                taylor_total += Decimal(repr(kr_approx))

        pnl_gbp = round_gbp(stressed_total_dirty - summary.total_dirty_value_gbp, rounding_mode=rmode)
        taylor_gbp = round_gbp(taylor_total, rounding_mode=rmode)
        residual_gbp = round_gbp(pnl_gbp - taylor_gbp, rounding_mode=rmode)
        pnl_pct = (
            (float(pnl_gbp) / float(summary.total_dirty_value_gbp)) * 100.0
            if summary.total_dirty_value_gbp != Decimal("0.00")
            else 0.0
        )

        outcomes.append(
            ScenarioOutcome(
                scenario_name=spec.name,
                description=spec.description,
                shifts_bps=shifts_display,
                base_dirty_value_gbp=summary.total_dirty_value_gbp,
                stressed_dirty_value_gbp=round_gbp(stressed_total_dirty, rounding_mode=rmode),
                pnl_gbp=pnl_gbp,
                pnl_pct=pnl_pct,
                taylor_approx_pnl_gbp=taylor_gbp,
                unexplained_residual_gbp=residual_gbp,
                position_pnls_gbp=pos_pnls,
            )
        )

    return outcomes
