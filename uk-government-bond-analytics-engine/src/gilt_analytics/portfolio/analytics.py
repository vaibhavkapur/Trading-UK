"""Portfolio-level GBP gilt valuation, duration/DV01 aggregation, and risk limit controls."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Sequence

from gilt_analytics.calendar import UKLondonCalendar
from gilt_analytics.config import EngineConfig
from gilt_analytics.conventions import round_gbp
from gilt_analytics.curve.yield_curve import GBPYieldCurve
from gilt_analytics.errors import ValidationError
from gilt_analytics.models import (
    GiltSpec,
    PortfolioPosition,
    PortfolioRiskSummary,
    PositionValuation,
)
from gilt_analytics.pricing.bond_pricer import value_gilt_from_clean_price
from gilt_analytics.validation import evaluate_portfolio_limits, validate_gilt_spec, validate_positions


def evaluate_portfolio(
    portfolio_id: str,
    trade_date: date,
    positions: Sequence[PortfolioPosition],
    gilts_by_isin: Dict[str, GiltSpec],
    curve: GBPYieldCurve,
    calendar: UKLondonCalendar,
    config: EngineConfig,
    settlement_date: Optional[date] = None,
) -> PortfolioRiskSummary:
    """Value every position, attach curve Z-spreads and key-rate DV01s, and aggregate risk."""
    validate_positions(positions)
    settle = (
        settlement_date
        if settlement_date is not None
        else calendar.settlement_date(trade_date, config.settlement_lag_business_days)
    )
    rmode = config.rounding.rounding_mode
    key_pillars = config.curve.key_rate_pillars_years
    kr_bump = config.numerical_tolerances.key_rate_bump_bps

    raw_positions: List[PositionValuation] = []
    total_nominal = Decimal("0.00")
    total_clean = Decimal("0.00")
    total_accrued = Decimal("0.00")
    total_dirty = Decimal("0.00")
    total_dv01 = Decimal("0.00")
    agg_krdv01: Dict[str, Decimal] = {f"{p:g}Y": Decimal("0.00") for p in key_pillars}

    for pos in positions:
        if pos.isin not in gilts_by_isin:
            raise ValidationError(f"Position '{pos.position_id}' references unknown ISIN '{pos.isin}'.")
        gilt = gilts_by_isin[pos.isin]
        validate_gilt_spec(gilt, controls=config.controls)
        if gilt.market_clean_price is None:
            raise ValidationError(f"Gilt {gilt.isin} has no market_clean_price for portfolio valuation.")

        val = value_gilt_from_clean_price(
            gilt=gilt,
            trade_date=trade_date,
            clean_price=gilt.market_clean_price,
            calendar=calendar,
            settlement_date=settle,
            tolerances=config.numerical_tolerances,
            rounding=config.rounding,
        )
        curve_clean, curve_dirty = curve.price_gilt(gilt, settle, calendar, rounding=config.rounding)
        z_spread_bps = curve.solve_z_spread_bps(
            gilt=gilt,
            settlement_date=settle,
            target_dirty_price=val.dirty_price,
            calendar=calendar,
            tolerances=config.numerical_tolerances,
        )
        enriched_val = replace(
            val,
            z_spread_bps=z_spread_bps,
            curve_clean_price=curve_clean,
            curve_dirty_price=curve_dirty,
        )

        scale = pos.nominal_gbp / Decimal("100")
        clean_mv = round_gbp(enriched_val.clean_price * scale, rounding_mode=rmode)
        accrued_mv = round_gbp(enriched_val.accrued_interest * scale, rounding_mode=rmode)
        dirty_mv = round_gbp(enriched_val.dirty_price * scale, rounding_mode=rmode)
        pos_dv01 = round_gbp(enriched_val.dv01_per_100 * scale, rounding_mode=rmode)
        pos_conv_gbp = round_gbp(
            Decimal(repr(enriched_val.convexity)) * dirty_mv * Decimal("1e-8"),
            rounding_mode=rmode,
        )

        kr_per_100 = curve.key_rate_dv01_per_100(
            gilt=gilt,
            settlement_date=settle,
            calendar=calendar,
            key_pillars=key_pillars,
            bump_bps=kr_bump,
            z_spread_bps=z_spread_bps,
        )
        pos_kr: Dict[str, Decimal] = {}
        for label, val_100 in kr_per_100.items():
            amt = round_gbp(Decimal(repr(val_100)) * scale, rounding_mode=rmode)
            pos_kr[label] = amt
            agg_krdv01[label] = agg_krdv01.get(label, Decimal("0.00")) + amt

        total_nominal += round_gbp(pos.nominal_gbp, rounding_mode=rmode)
        total_clean += clean_mv
        total_accrued += accrued_mv
        total_dirty += dirty_mv
        total_dv01 += pos_dv01

        raw_positions.append(
            PositionValuation(
                position=pos,
                valuation=enriched_val,
                clean_market_value_gbp=clean_mv,
                accrued_value_gbp=accrued_mv,
                dirty_market_value_gbp=dirty_mv,
                dv01_gbp=pos_dv01,
                convexity_gbp=pos_conv_gbp,
                key_rate_dv01_gbp=pos_kr,
                weight=0.0,
            )
        )

    total_dirty_f = float(total_dirty)
    weighted_positions: List[PositionValuation] = []
    weights_by_isin: Dict[str, float] = {}
    w_ytm = 0.0
    w_mod_dur = 0.0
    w_conv = 0.0
    for pv in raw_positions:
        w = float(pv.dirty_market_value_gbp) / total_dirty_f if total_dirty_f != 0.0 else 0.0
        weights_by_isin[pv.position.isin] = weights_by_isin.get(pv.position.isin, 0.0) + w
        w_ytm += w * pv.valuation.yield_to_maturity
        w_mod_dur += w * pv.valuation.modified_duration
        w_conv += w * pv.valuation.convexity
        weighted_positions.append(replace(pv, weight=w))

    # Estimate worst ±25bp stress loss via parallel curve shift for control check
    stressed_up_dirty = Decimal("0.00")
    curve_up_25 = curve.parallel_shift(+25.0)
    for pv in weighted_positions:
        gilt = gilts_by_isin[pv.position.isin]
        z_bps = pv.valuation.z_spread_bps or 0.0
        p_up = curve_up_25.dirty_price_gilt_float(gilt, settle, calendar, z_spread_bps=z_bps)
        stressed_up_dirty += round_gbp(
            Decimal(repr(p_up)) * (pv.position.nominal_gbp / Decimal("100")),
            rounding_mode=rmode,
        )
    worst_25bp_loss = max(Decimal("0.00"), total_dirty - stressed_up_dirty)

    breaches = evaluate_portfolio_limits(
        total_dv01_gbp=total_dv01,
        weights_by_isin=weights_by_isin,
        stress_25bp_loss_gbp=worst_25bp_loss,
        controls=config.controls,
    )

    return PortfolioRiskSummary(
        portfolio_id=portfolio_id,
        trade_date=trade_date,
        settlement_date=settle,
        currency=config.currency,
        total_nominal_gbp=round_gbp(total_nominal, rounding_mode=rmode),
        total_clean_value_gbp=round_gbp(total_clean, rounding_mode=rmode),
        total_accrued_value_gbp=round_gbp(total_accrued, rounding_mode=rmode),
        total_dirty_value_gbp=round_gbp(total_dirty, rounding_mode=rmode),
        weighted_ytm=w_ytm,
        weighted_modified_duration=w_mod_dur,
        weighted_convexity=w_conv,
        total_dv01_gbp=round_gbp(total_dv01, rounding_mode=rmode),
        key_rate_dv01_gbp={k: round_gbp(v, rounding_mode=rmode) for k, v in agg_krdv01.items()},
        positions=tuple(weighted_positions),
        limit_breaches=tuple(breaches),
    )
