"""GBP nominal yield curve representation, discounting, Z-spread, and key-rate stressing."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

from gilt_analytics.calendar import UKLondonCalendar
from gilt_analytics.config import NumericalTolerances, RoundingConfig
from gilt_analytics.conventions import round_price_per_100, year_fraction
from gilt_analytics.curve.interpolation import (
    LinearInterpolator,
    LogLinearDiscountInterpolator,
    NaturalCubicSplineInterpolator,
)
from gilt_analytics.errors import ConvergenceError, CurveBootstrapError, ValidationError
from gilt_analytics.models import (
    CompoundingConvention,
    CurvePillar,
    DayCountConvention,
    GiltSpec,
    ProvenanceMetadata,
)
from gilt_analytics.pricing.bond_pricer import accrued_interest, _cash_flows_with_exponents
from gilt_analytics.pricing.schedule import build_gilt_schedule
from gilt_analytics.validation import validate_gilt_spec, validate_settlement_window


def tent_weight(t: float, pillar_idx: int, pillars: Sequence[float]) -> float:
    """Ho (1992) triangular key-rate tent function whose weights sum to 1.0 at every t >= 0."""
    n = len(pillars)
    if n == 0:
        raise ValidationError("Key-rate pillars must not be empty.")
    if n == 1:
        return 1.0
    p = float(pillars[pillar_idx])
    if pillar_idx == 0:
        p_next = float(pillars[1])
        if t <= p:
            return 1.0
        if t >= p_next:
            return 0.0
        return (p_next - t) / (p_next - p)
    if pillar_idx == n - 1:
        p_prev = float(pillars[n - 2])
        if t >= p:
            return 1.0
        if t <= p_prev:
            return 0.0
        return (t - p_prev) / (p - p_prev)

    p_prev = float(pillars[pillar_idx - 1])
    p_next = float(pillars[pillar_idx + 1])
    if t <= p_prev or t >= p_next:
        return 0.0
    if t <= p:
        return (t - p_prev) / (p - p_prev)
    return (p_next - t) / (p_next - p)


def _zero_rate_to_df(rate: float, t: float, compounding: CompoundingConvention) -> float:
    if t <= 0.0:
        return 1.0
    if compounding == CompoundingConvention.CONTINUOUS:
        return math.exp(-rate * t)
    if compounding == CompoundingConvention.SEMI_ANNUAL:
        base = 1.0 + rate / 2.0
        if base <= 0.0:
            raise CurveBootstrapError(f"Invalid semi-annual zero rate {rate} at t={t}.")
        return base ** (-2.0 * t)
    if compounding == CompoundingConvention.ANNUAL:
        base = 1.0 + rate
        if base <= 0.0:
            raise CurveBootstrapError(f"Invalid annual zero rate {rate} at t={t}.")
        return base ** (-t)
    raise CurveBootstrapError(f"Unsupported compounding convention: {compounding}")


def _df_to_zero_rate(df: float, t: float, compounding: CompoundingConvention) -> float:
    if df <= 0.0:
        raise CurveBootstrapError(f"Non-positive discount factor {df} at t={t}.")
    if t <= 0.0:
        return 0.0
    if compounding == CompoundingConvention.CONTINUOUS:
        return -math.log(df) / t
    if compounding == CompoundingConvention.SEMI_ANNUAL:
        return 2.0 * (df ** (-1.0 / (2.0 * t)) - 1.0)
    if compounding == CompoundingConvention.ANNUAL:
        return df ** (-1.0 / t) - 1.0
    raise CurveBootstrapError(f"Unsupported compounding convention: {compounding}")


class GBPYieldCurve:
    """GBP nominal government zero-coupon yield curve with interpolation and scenario stressing."""

    def __init__(
        self,
        curve_id: str,
        valuation_date: date,
        pillars: Sequence[CurvePillar],
        compounding: CompoundingConvention = CompoundingConvention.SEMI_ANNUAL,
        interpolation: str = "cubic_spline_zero",
        currency: str = "GBP",
        day_count: DayCountConvention = DayCountConvention.ACT_365F,
        provenance: Optional[ProvenanceMetadata] = None,
        shift_profile: Optional[Tuple[Tuple[float, ...], Tuple[float, ...]]] = None,
    ) -> None:
        if len(pillars) < 2:
            raise CurveBootstrapError("GBPYieldCurve requires at least 2 pillars.")
        sorted_pillars = sorted(pillars, key=lambda p: p.maturity_years)
        for i in range(len(sorted_pillars) - 1):
            if sorted_pillars[i + 1].maturity_years <= sorted_pillars[i].maturity_years:
                raise CurveBootstrapError("Curve pillar maturities must be strictly increasing.")
            if sorted_pillars[i].maturity_years <= 0.0:
                raise CurveBootstrapError("Curve pillar maturities must be strictly positive.")

        self.curve_id = curve_id
        self.valuation_date = valuation_date
        self.pillars: Tuple[CurvePillar, ...] = tuple(sorted_pillars)
        self.compounding = compounding
        self.interpolation = interpolation
        self.currency = currency
        self.day_count = day_count
        self.provenance = provenance
        # Optional exact piecewise-linear tent shift overlay: (key_pillars_years, shifts_decimal)
        self._shift_profile = shift_profile

        ts = [p.maturity_years for p in self.pillars]
        zs = [p.zero_rate for p in self.pillars]
        dfs = [_zero_rate_to_df(z, t, self.compounding) for t, z in zip(ts, zs)]

        if interpolation == "linear_zero":
            self._zero_interp = LinearInterpolator(ts, zs)
            self._df_interp = None
        elif interpolation == "cubic_spline_zero":
            self._zero_interp = NaturalCubicSplineInterpolator(ts, zs)
            self._df_interp = None
        elif interpolation == "log_linear_df":
            self._zero_interp = None
            self._df_interp = LogLinearDiscountInterpolator(ts, dfs)
        else:
            raise CurveBootstrapError(
                f"Unsupported interpolation method '{interpolation}'. "
                "Choose 'linear_zero', 'cubic_spline_zero', or 'log_linear_df'."
            )

    @classmethod
    def from_boe_fixture(
        cls,
        path: Path,
        interpolation: str = "cubic_spline_zero",
    ) -> "GBPYieldCurve":
        with Path(path).open("r", encoding="utf-8") as f:
            raw = json.load(f)
        provenance = ProvenanceMetadata.from_dict(raw["metadata"]) if "metadata" in raw else None
        pillars = [
            CurvePillar(
                tenor_label=str(p["tenor_label"]),
                maturity_years=float(p["maturity_years"]),
                zero_rate=float(p["zero_rate"]),
            )
            for p in raw["pillars"]
        ]
        return cls(
            curve_id=str(raw["curve_id"]),
            valuation_date=date.fromisoformat(str(raw["valuation_date"])),
            pillars=pillars,
            compounding=CompoundingConvention(str(raw.get("rate_compounding", "SEMI_ANNUAL"))),
            interpolation=interpolation,
            currency=str(raw.get("currency", "GBP")),
            day_count=DayCountConvention(str(raw.get("day_count", "ACT/365F"))),
            provenance=provenance,
        )

    @classmethod
    def from_discount_factors(
        cls,
        curve_id: str,
        valuation_date: date,
        times_and_dfs: Sequence[Tuple[str, float, float]],
        compounding: CompoundingConvention = CompoundingConvention.SEMI_ANNUAL,
        interpolation: str = "log_linear_df",
        provenance: Optional[ProvenanceMetadata] = None,
    ) -> "GBPYieldCurve":
        pillars = [
            CurvePillar(
                tenor_label=label,
                maturity_years=t,
                zero_rate=_df_to_zero_rate(df, t, compounding),
            )
            for label, t, df in times_and_dfs
        ]
        return cls(
            curve_id=curve_id,
            valuation_date=valuation_date,
            pillars=pillars,
            compounding=compounding,
            interpolation=interpolation,
            provenance=provenance,
        )

    def _shift_at(self, t: float) -> float:
        if self._shift_profile is None:
            return 0.0
        k_pillars, k_shifts = self._shift_profile
        total = 0.0
        for idx, shift_dec in enumerate(k_shifts):
            if shift_dec != 0.0:
                total += shift_dec * tent_weight(t, idx, k_pillars)
        return total

    def zero_rate(
        self,
        t: float,
        compounding: Optional[CompoundingConvention] = None,
    ) -> float:
        """Return zero rate at maturity t (years) in requested compounding convention."""
        t = float(t)
        target_comp = compounding if compounding is not None else self.compounding
        if t <= 0.0:
            base_z = self.pillars[0].zero_rate + self._shift_at(0.0)
            if target_comp == self.compounding:
                return base_z
            df = _zero_rate_to_df(base_z, 1e-4, self.compounding)
            return _df_to_zero_rate(df, 1e-4, target_comp)

        if self._zero_interp is not None:
            z = self._zero_interp(t) + self._shift_at(t)
            if target_comp == self.compounding:
                return z
            df = _zero_rate_to_df(z, t, self.compounding)
            return _df_to_zero_rate(df, t, target_comp)

        assert self._df_interp is not None
        base_df = self._df_interp.discount_factor(t)
        base_z = _df_to_zero_rate(base_df, t, self.compounding)
        shifted_z = base_z + self._shift_at(t)
        if target_comp == self.compounding:
            return shifted_z
        df = _zero_rate_to_df(shifted_z, t, self.compounding)
        return _df_to_zero_rate(df, t, target_comp)

    def discount_factor(self, t: float) -> float:
        """Return discount factor DF(0, t) for maturity t in years."""
        t = float(t)
        if t <= 0.0:
            return 1.0
        if self._df_interp is not None and self._shift_profile is None:
            return self._df_interp.discount_factor(t)
        z = self.zero_rate(t, compounding=self.compounding)
        return _zero_rate_to_df(z, t, self.compounding)

    def discount_factor_for_date(self, target_date: date) -> float:
        t = year_fraction(self.valuation_date, target_date, convention=self.day_count)
        return self.discount_factor(t)

    def forward_rate(
        self,
        t1: float,
        t2: float,
        compounding: CompoundingConvention = CompoundingConvention.SEMI_ANNUAL,
    ) -> float:
        """Implied forward rate between maturities t1 and t2 (years)."""
        if t2 <= t1 or t1 < 0.0:
            raise ValidationError(f"Forward period must satisfy 0 <= t1 < t2; got [{t1}, {t2}].")
        df1 = self.discount_factor(t1)
        df2 = self.discount_factor(t2)
        dt = t2 - t1
        fwd_df = df2 / df1
        return _df_to_zero_rate(fwd_df, dt, compounding)

    def par_yield(self, maturity_years: float, frequency: int = 2) -> float:
        """Compute theoretical par coupon yield for a regular bond maturing at maturity_years."""
        if maturity_years <= 0.0:
            raise ValidationError("maturity_years must be positive.")
        step = 1.0 / float(frequency)
        n_steps = max(1, int(round(maturity_years * frequency)))
        annuity = 0.0
        for k in range(1, n_steps + 1):
            tk = min(k * step, maturity_years)
            annuity += step * self.discount_factor(tk)
        df_end = self.discount_factor(maturity_years)
        return (1.0 - df_end) / annuity

    def parallel_shift(self, shift_bps: float) -> "GBPYieldCurve":
        """Return a new GBPYieldCurve shifted uniformly by shift_bps basis points."""
        shift_dec = float(shift_bps) * 1e-4
        shifted_pillars = [
            CurvePillar(p.tenor_label, p.maturity_years, p.zero_rate + shift_dec)
            for p in self.pillars
        ]
        return GBPYieldCurve(
            curve_id=f"{self.curve_id}_PAR_{shift_bps:+.1f}bp",
            valuation_date=self.valuation_date,
            pillars=shifted_pillars,
            compounding=self.compounding,
            interpolation=self.interpolation,
            currency=self.currency,
            day_count=self.day_count,
            provenance=self.provenance,
            shift_profile=self._shift_profile,
        )

    def multi_pillar_shift(
        self,
        shifts_by_pillar_bps: Dict[float, float],
        key_pillars: Sequence[float],
        label: str = "SCENARIO",
    ) -> "GBPYieldCurve":
        """Apply a Ho (1992) tent-function shift profile across specified key-rate pillars."""
        sorted_keys = tuple(sorted(float(k) for k in key_pillars))
        existing_shifts = [0.0] * len(sorted_keys)
        if self._shift_profile is not None and self._shift_profile[0] == sorted_keys:
            existing_shifts = list(self._shift_profile[1])
        new_shifts = tuple(
            existing_shifts[i] + float(shifts_by_pillar_bps.get(k, 0.0)) * 1e-4
            for i, k in enumerate(sorted_keys)
        )
        return GBPYieldCurve(
            curve_id=f"{self.curve_id}_{label}",
            valuation_date=self.valuation_date,
            pillars=self.pillars,
            compounding=self.compounding,
            interpolation=self.interpolation,
            currency=self.currency,
            day_count=self.day_count,
            provenance=self.provenance,
            shift_profile=(sorted_keys, new_shifts),
        )

    def key_rate_shift(
        self,
        target_pillar_years: float,
        shift_bps: float,
        key_pillars: Sequence[float],
    ) -> "GBPYieldCurve":
        """Return a new curve bumped at a single key-rate pillar via Ho tent weights."""
        return self.multi_pillar_shift(
            shifts_by_pillar_bps={float(target_pillar_years): float(shift_bps)},
            key_pillars=key_pillars,
            label=f"KR_{target_pillar_years:g}Y_{shift_bps:+.1f}bp",
        )

    def dirty_price_gilt_float(
        self,
        gilt: GiltSpec,
        settlement_date: date,
        calendar: UKLondonCalendar,
        z_spread_bps: float = 0.0,
    ) -> float:
        """Discount a conventional gilt's remaining buyer cash flows off this curve + continuous Z-spread."""
        validate_gilt_spec(gilt)
        validate_settlement_window(gilt, settlement_date)
        sched = build_gilt_schedule(gilt, calendar)
        flows, _, _ = _cash_flows_with_exponents(gilt, settlement_date, calendar, schedule=sched)
        z_dec = float(z_spread_bps) * 1e-4
        total_pv = 0.0
        for _, cf, pay_date in flows:
            t = year_fraction(settlement_date, pay_date, convention=self.day_count)
            df = self.discount_factor(t) * math.exp(-z_dec * t)
            total_pv += cf * df
        return total_pv

    def price_gilt(
        self,
        gilt: GiltSpec,
        settlement_date: date,
        calendar: UKLondonCalendar,
        z_spread_bps: float = 0.0,
        rounding: Optional[RoundingConfig] = None,
    ) -> Tuple[Decimal, Decimal]:
        """Return (clean_price, dirty_price) per £100 nominal discounted on this curve."""
        dirty_f = self.dirty_price_gilt_float(gilt, settlement_date, calendar, z_spread_bps=z_spread_bps)
        ai = accrued_interest(gilt, settlement_date, calendar, rounding=rounding)
        dp = rounding.price_per_100_dp if rounding is not None else 6
        rmode = rounding.rounding_mode if rounding is not None else "ROUND_HALF_UP"
        dirty_dec = round_price_per_100(Decimal(repr(dirty_f)), dp=dp, rounding_mode=rmode)
        clean_dec = round_price_per_100(dirty_dec - ai.accrued_per_100, dp=dp, rounding_mode=rmode)
        return clean_dec, dirty_dec

    def solve_z_spread_bps(
        self,
        gilt: GiltSpec,
        settlement_date: date,
        target_dirty_price: Decimal,
        calendar: UKLondonCalendar,
        tolerances: Optional[NumericalTolerances] = None,
    ) -> float:
        """Solve constant continuous Z-spread (in bps) matching market dirty price."""
        target = float(target_dirty_price)
        tol = tolerances.ytm_solver_tol if tolerances is not None else 1e-12
        lo, hi = -2000.0, 2000.0

        def f(z_bps: float) -> float:
            return self.dirty_price_gilt_float(gilt, settlement_date, calendar, z_spread_bps=z_bps) - target

        f_lo, f_hi = f(lo), f(hi)
        if f_lo < 0.0 or f_hi > 0.0:
            raise ConvergenceError(
                f"Cannot bracket Z-spread in [{lo}, {hi}] bps for {gilt.isin} at dirty price {target_dirty_price}."
            )

        for _ in range(100):
            mid = 0.5 * (lo + hi)
            val = f(mid)
            if abs(val) < tol * max(1.0, target) or (hi - lo) < 1e-9:
                return mid
            if val > 0.0:
                lo = mid
            else:
                hi = mid
        return 0.5 * (lo + hi)

    def key_rate_dv01_per_100(
        self,
        gilt: GiltSpec,
        settlement_date: date,
        calendar: UKLondonCalendar,
        key_pillars: Sequence[float],
        bump_bps: float = 1.0,
        z_spread_bps: float = 0.0,
    ) -> Dict[str, float]:
        """Compute central finite-difference Key-Rate DV01 per £100 nominal for each pillar."""
        result: Dict[str, float] = {}
        for p in key_pillars:
            c_up = self.key_rate_shift(p, +bump_bps, key_pillars)
            c_dn = self.key_rate_shift(p, -bump_bps, key_pillars)
            p_up = c_up.dirty_price_gilt_float(gilt, settlement_date, calendar, z_spread_bps=z_spread_bps)
            p_dn = c_dn.dirty_price_gilt_float(gilt, settlement_date, calendar, z_spread_bps=z_spread_bps)
            krdv01 = (p_dn - p_up) / (2.0 * bump_bps)
            label = f"{p:g}Y"
            result[label] = krdv01
        return result

    def curve_parallel_dv01_per_100(
        self,
        gilt: GiltSpec,
        settlement_date: date,
        calendar: UKLondonCalendar,
        bump_bps: float = 1.0,
        z_spread_bps: float = 0.0,
    ) -> float:
        """Compute central finite-difference parallel zero-curve DV01 per £100 nominal."""
        c_up = self.parallel_shift(+bump_bps)
        c_dn = self.parallel_shift(-bump_bps)
        p_up = c_up.dirty_price_gilt_float(gilt, settlement_date, calendar, z_spread_bps=z_spread_bps)
        p_dn = c_dn.dirty_price_gilt_float(gilt, settlement_date, calendar, z_spread_bps=z_spread_bps)
        return (p_dn - p_up) / (2.0 * bump_bps)
