"""Sequential GBP yield curve bootstrapper from UK Treasury bills and conventional gilts."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from gilt_analytics.calendar import UKLondonCalendar
from gilt_analytics.config import NumericalTolerances
from gilt_analytics.conventions import year_fraction
from gilt_analytics.curve.interpolation import LogLinearDiscountInterpolator
from gilt_analytics.curve.yield_curve import GBPYieldCurve
from gilt_analytics.errors import CurveBootstrapError
from gilt_analytics.models import (
    BootstrapInstrument,
    CompoundingConvention,
    DayCountConvention,
    GiltSpec,
    ProvenanceMetadata,
)
from gilt_analytics.pricing.bond_pricer import accrued_interest, _cash_flows_with_exponents
from gilt_analytics.pricing.schedule import build_gilt_schedule


def load_bootstrap_instruments(
    path: Path,
) -> Tuple[date, List[BootstrapInstrument], Optional[ProvenanceMetadata]]:
    """Load synthetic GBP bootstrap instrument fixtures."""
    with Path(path).open("r", encoding="utf-8") as f:
        raw = json.load(f)
    val_date = date.fromisoformat(str(raw["valuation_date"]))
    provenance = ProvenanceMetadata.from_dict(raw["metadata"]) if "metadata" in raw else None
    instruments: List[BootstrapInstrument] = []
    for item in raw["instruments"]:
        instruments.append(
            BootstrapInstrument(
                instrument_id=str(item["instrument_id"]),
                instrument_type=str(item["instrument_type"]),
                maturity_date=date.fromisoformat(str(item["maturity_date"])),
                simple_yield=float(item["simple_yield"]) if item.get("simple_yield") is not None else None,
                isin=str(item["isin"]) if item.get("isin") is not None else None,
                coupon_rate=Decimal(str(item["coupon_rate"])) if item.get("coupon_rate") is not None else None,
                frequency=int(item.get("frequency", 2)),
                issue_date=date.fromisoformat(str(item["issue_date"])) if item.get("issue_date") is not None else None,
                clean_price=Decimal(str(item["clean_price"])) if item.get("clean_price") is not None else None,
            )
        )
    return val_date, instruments, provenance


def bootstrap_gbp_curve(
    valuation_date: date,
    instruments: Sequence[BootstrapInstrument],
    calendar: UKLondonCalendar,
    curve_id: str = "GBP_BOOTSTRAPPED",
    interpolation: str = "log_linear_df",
    provenance: Optional[ProvenanceMetadata] = None,
    tolerances: Optional[NumericalTolerances] = None,
) -> GBPYieldCurve:
    """Bootstrap a GBP discount/zero curve sequentially from T-bills and conventional gilts.

    Intermediate cash flows occurring between the last known knot and the current bond's
    maturity are priced via log-linear discount-factor interpolation so every input
    instrument reprices exactly within numerical tolerance.
    """
    if len(instruments) < 2:
        raise CurveBootstrapError("Curve bootstrap requires at least 2 instruments.")

    tol = tolerances.bootstrap_tol if tolerances is not None else 1e-11
    sorted_inst = sorted(instruments, key=lambda x: x.maturity_date)

    knots_t: List[float] = []
    knots_df: List[float] = []
    knot_labels: List[str] = []

    for inst in sorted_inst:
        if inst.maturity_date <= valuation_date:
            raise CurveBootstrapError(
                f"Instrument {inst.instrument_id} maturity {inst.maturity_date} <= valuation_date {valuation_date}."
            )
        t_mat = year_fraction(valuation_date, inst.maturity_date, convention=DayCountConvention.ACT_365F)
        if knots_t and t_mat <= knots_t[-1] + 1e-9:
            raise CurveBootstrapError(
                f"Instrument {inst.instrument_id} has duplicate or non-increasing maturity {inst.maturity_date}."
            )

        if inst.instrument_type == "TREASURY_BILL":
            if inst.simple_yield is None:
                raise CurveBootstrapError(f"Treasury bill {inst.instrument_id} missing simple_yield.")
            denom = 1.0 + inst.simple_yield * t_mat
            if denom <= 0.0:
                raise CurveBootstrapError(f"Treasury bill {inst.instrument_id} has invalid yield {inst.simple_yield}.")
            df_mat = 1.0 / denom
            knots_t.append(t_mat)
            knots_df.append(df_mat)
            knot_labels.append(inst.instrument_id)

        elif inst.instrument_type == "CONVENTIONAL_GILT":
            if inst.coupon_rate is None or inst.clean_price is None or inst.issue_date is None:
                raise CurveBootstrapError(
                    f"Bootstrap gilt {inst.instrument_id} requires coupon_rate, clean_price, and issue_date."
                )
            gilt = GiltSpec(
                isin=inst.isin or "GB00BOOT0000",
                short_name=inst.instrument_id,
                coupon_rate=inst.coupon_rate,
                issue_date=inst.issue_date,
                maturity_date=inst.maturity_date,
                frequency=inst.frequency,
                market_clean_price=inst.clean_price,
            )
            sched = build_gilt_schedule(gilt, calendar)
            ai = accrued_interest(gilt, valuation_date, calendar, schedule=sched)
            target_dirty = float(inst.clean_price + ai.accrued_per_100)
            flows, _, _ = _cash_flows_with_exponents(gilt, valuation_date, calendar, schedule=sched)

            # Use payment date year fractions consistent with GBPYieldCurve.dirty_price_gilt_float
            cf_times = [
                (year_fraction(valuation_date, pay_d, convention=DayCountConvention.ACT_365F), cf)
                for _, cf, pay_d in flows
            ]
            t_final = cf_times[-1][0]
            if knots_t and t_final <= knots_t[-1] + 1e-9:
                raise CurveBootstrapError(
                    f"Gilt {inst.instrument_id} final payment time {t_final:.4f} does not extend curve."
                )

            def residual(log_df_candidate: float) -> float:
                df_cand = math.exp(log_df_candidate)
                interp = LogLinearDiscountInterpolator(
                    knots_t + [t_final],
                    knots_df + [df_cand],
                )
                pv = sum(cf * interp.discount_factor(t_cf) for t_cf, cf in cf_times)
                return pv - target_dirty

            # Monotone in log_df_candidate: higher log_df -> higher DF -> higher PV
            lo_log = -0.30 * t_final  # corresponds to +30% continuous zero rate
            hi_log = 0.05 * t_final   # corresponds to -5% continuous zero rate
            f_lo = residual(lo_log)
            f_hi = residual(hi_log)
            if f_lo > 0.0 or f_hi < 0.0:
                raise CurveBootstrapError(
                    f"Failed to bracket discount factor for {inst.instrument_id} "
                    f"(target dirty={target_dirty:.4f}, residual range=[{f_lo:.4f}, {f_hi:.4f}])."
                )

            # Bisection / secant hybrid for rock-solid convergence
            for _ in range(120):
                mid = 0.5 * (lo_log + hi_log)
                val = residual(mid)
                if abs(val) < tol * max(1.0, target_dirty) or (hi_log - lo_log) < 1e-13:
                    lo_log = hi_log = mid
                    break
                if val < 0.0:
                    lo_log = mid
                else:
                    hi_log = mid

            df_solved = math.exp(0.5 * (lo_log + hi_log))
            if df_solved <= 0.0:
                raise CurveBootstrapError(f"Non-positive discount factor solved for {inst.instrument_id}.")
            knots_t.append(t_final)
            knots_df.append(df_solved)
            knot_labels.append(inst.instrument_id)

        else:
            raise CurveBootstrapError(
                f"Unsupported bootstrap instrument_type '{inst.instrument_type}' for {inst.instrument_id}."
            )

    times_and_dfs = list(zip(knot_labels, knots_t, knots_df))
    return GBPYieldCurve.from_discount_factors(
        curve_id=curve_id,
        valuation_date=valuation_date,
        times_and_dfs=times_and_dfs,
        compounding=CompoundingConvention.SEMI_ANNUAL,
        interpolation=interpolation,
        provenance=provenance,
    )
