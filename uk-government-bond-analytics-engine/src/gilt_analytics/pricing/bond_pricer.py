"""Conventional UK gilt pricing, accrued interest, YTM inversion, and analytic/FD risk."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import math
from typing import List, Optional, Tuple

from gilt_analytics.calendar import UKLondonCalendar, add_months, month_step_for_frequency
from gilt_analytics.config import NumericalTolerances, RoundingConfig
from gilt_analytics.conventions import round_price_per_100
from gilt_analytics.errors import ConvergenceError, ValidationError
from gilt_analytics.models import (
    AccruedInterestResult,
    CouponPeriod,
    GiltSpec,
    GiltValuation,
)
from gilt_analytics.pricing.schedule import (
    _is_month_end,
    _step_coupon_date,
    build_gilt_schedule,
    find_active_period,
)
from gilt_analytics.validation import validate_gilt_spec, validate_settlement_window


def _remaining_quasi_periods_to_first_coupon(
    settlement_date: date,
    period: CouponPeriod,
    frequency: int,
) -> float:
    """Compute fractional coupon periods w from settlement_date to period.accrual_end."""
    if not period.is_irregular:
        s = (period.accrual_end - period.accrual_start).days
        t = (period.accrual_end - settlement_date).days
        return float(t) / float(s)

    months_per_period = month_step_for_frequency(frequency)
    eom = _is_month_end(period.accrual_end)
    quasi_dates = [period.accrual_end]
    k = 1
    while True:
        prev_q = _step_coupon_date(period.accrual_end, -k, months_per_period, eom)
        quasi_dates.append(prev_q)
        if prev_q <= settlement_date:
            break
        k += 1
    full_after = k - 1
    q_lo = quasi_dates[-1]
    q_hi = quasi_dates[-2]
    frac = float((q_hi - settlement_date).days) / float((q_hi - q_lo).days)
    return float(full_after) + frac


def accrued_interest(
    gilt: GiltSpec,
    settlement_date: date,
    calendar: UKLondonCalendar,
    schedule: Optional[Tuple[CouponPeriod, ...]] = None,
    rounding: Optional[RoundingConfig] = None,
) -> AccruedInterestResult:
    """Calculate UK DMO Act/Act ICMA accrued interest (including 7-business-day negative ex-div AI)."""
    validate_gilt_spec(gilt)
    validate_settlement_window(gilt, settlement_date)
    sched = schedule if schedule is not None else build_gilt_schedule(gilt, calendar)
    _, period = find_active_period(sched, settlement_date)

    dp = rounding.accrued_per_100_dp if rounding is not None else 6
    rmode = rounding.rounding_mode if rounding is not None else "ROUND_HALF_UP"

    regular_coupon_per_100 = (gilt.coupon_rate * Decimal("100")) / Decimal(gilt.frequency)
    is_ex_div = (gilt.ex_dividend_days > 0) and (settlement_date >= period.ex_dividend_date)

    accrued_days = (settlement_date - period.accrual_start).days
    remaining_days = (period.accrual_end - settlement_date).days

    if not period.is_irregular:
        period_days = (period.accrual_end - period.accrual_start).days
        if is_ex_div:
            # Buyer does not receive upcoming coupon -> negative accrued interest per DMO rules
            raw_ai = -regular_coupon_per_100 * (Decimal(remaining_days) / Decimal(period_days))
            frac = -float(remaining_days) / float(period_days)
        else:
            raw_ai = regular_coupon_per_100 * (Decimal(accrued_days) / Decimal(period_days))
            frac = float(accrued_days) / float(period_days)
    else:
        # Irregular first coupon: DMO Act/Act ICMA quasi-coupon decomposition
        months_per_period = month_step_for_frequency(gilt.frequency)
        eom = _is_month_end(period.accrual_end)
        if is_ex_div:
            q_prev = _step_coupon_date(period.accrual_end, -1, months_per_period, eom)
            period_days = (period.accrual_end - q_prev).days
            raw_ai = -regular_coupon_per_100 * (Decimal(remaining_days) / Decimal(period_days))
            frac = -float(remaining_days) / float(period_days)
        else:
            # Build quasi-dates backward from accrual_end until <= issue_date
            quasi_dates = [period.accrual_end]
            k = 1
            while True:
                prev_q = _step_coupon_date(period.accrual_end, -k, months_per_period, eom)
                quasi_dates.append(prev_q)
                if prev_q <= period.accrual_start:
                    break
                k += 1
            # Sum fractions across quasi-periods from accrual_start to settlement_date
            quasi_asc = list(reversed(quasi_dates))
            frac_dec = Decimal("0")
            for q_a, q_b in zip(quasi_asc[:-1], quasi_asc[1:]):
                seg_start = max(period.accrual_start, q_a)
                seg_end = min(settlement_date, q_b)
                if seg_end > seg_start:
                    frac_dec += Decimal((seg_end - seg_start).days) / Decimal((q_b - q_a).days)
            period_days = (period.quasi_end - period.quasi_start).days if (period.quasi_start and period.quasi_end) else (period.accrual_end - period.accrual_start).days
            raw_ai = regular_coupon_per_100 * frac_dec
            frac = float(frac_dec)

    return AccruedInterestResult(
        settlement_date=settlement_date,
        accrual_start=period.accrual_start,
        accrual_end=period.accrual_end,
        ex_dividend_date=period.ex_dividend_date,
        is_ex_dividend=is_ex_div,
        accrued_days=accrued_days,
        period_days=period_days,
        remaining_days=remaining_days,
        accrued_per_100=round_price_per_100(raw_ai, dp=dp, rounding_mode=rmode),
        accrued_fraction_of_period=frac,
    )


def _cash_flows_with_exponents(
    gilt: GiltSpec,
    settlement_date: date,
    calendar: UKLondonCalendar,
    schedule: Optional[Tuple[CouponPeriod, ...]] = None,
) -> Tuple[List[Tuple[float, float, date]], AccruedInterestResult, Tuple[CouponPeriod, ...]]:
    """Return list of (period_exponent, cash_flow_per_100, payment_date) for buyer at settlement."""
    sched = schedule if schedule is not None else build_gilt_schedule(gilt, calendar)
    active_idx, active_period = find_active_period(sched, settlement_date)
    ai = accrued_interest(gilt, settlement_date, calendar, schedule=sched)
    w = _remaining_quasi_periods_to_first_coupon(settlement_date, active_period, gilt.frequency)

    flows: List[Tuple[float, float, date]] = []
    for k, period in enumerate(sched[active_idx:]):
        exponent = w + float(k)
        if k == 0 and ai.is_ex_dividend:
            # Buyer misses the next coupon; retains redemption principal if final period
            cf = float(period.principal_amount_per_100)
        else:
            cf = float(period.total_cash_flow_per_100)
        if cf > 0.0:
            flows.append((exponent, cf, period.payment_date))
    return flows, ai, sched


def _dirty_price_and_derivatives(
    flows: List[Tuple[float, float, date]],
    ytm: float,
    frequency: int,
) -> Tuple[float, float, float, float]:
    """Compute (dirty_price, dP/dy, d2P/dy2, macaulay_duration) at annualised yield ytm."""
    f = float(frequency)
    base = 1.0 + ytm / f
    if base <= 0.0:
        raise ValidationError(f"Yield {ytm:.6f} produces non-positive compounding base (1 + y/f = {base}).")

    dirty = 0.0
    weighted_t = 0.0
    second_moment = 0.0
    for exponent, cf, _ in flows:
        pv = cf * (base ** (-exponent))
        tau = exponent / f
        dirty += pv
        weighted_t += tau * pv
        second_moment += tau * (tau + 1.0 / f) * pv

    d1 = -weighted_t / base
    d2 = second_moment / (base * base)
    mac_dur = weighted_t / dirty if dirty > 0.0 else 0.0
    return dirty, d1, d2, mac_dur


def price_from_yield(
    gilt: GiltSpec,
    settlement_date: date,
    ytm: float,
    calendar: UKLondonCalendar,
    schedule: Optional[Tuple[CouponPeriod, ...]] = None,
    rounding: Optional[RoundingConfig] = None,
) -> Tuple[Decimal, Decimal, AccruedInterestResult]:
    """Price a conventional gilt from annualised semi-annual YTM.

    Returns (clean_price, dirty_price, accrued_interest_result) per £100 nominal.
    """
    validate_gilt_spec(gilt)
    validate_settlement_window(gilt, settlement_date)
    flows, ai, _ = _cash_flows_with_exponents(gilt, settlement_date, calendar, schedule=schedule)
    dirty_f, _, _, _ = _dirty_price_and_derivatives(flows, ytm, gilt.frequency)

    dp = rounding.price_per_100_dp if rounding is not None else 6
    rmode = rounding.rounding_mode if rounding is not None else "ROUND_HALF_UP"
    dirty_dec = round_price_per_100(Decimal(repr(dirty_f)), dp=dp, rounding_mode=rmode)
    clean_dec = round_price_per_100(dirty_dec - ai.accrued_per_100, dp=dp, rounding_mode=rmode)
    return clean_dec, dirty_dec, ai


def yield_from_dirty_price(
    gilt: GiltSpec,
    settlement_date: date,
    target_dirty_price: Decimal,
    calendar: UKLondonCalendar,
    schedule: Optional[Tuple[CouponPeriod, ...]] = None,
    tolerances: Optional[NumericalTolerances] = None,
) -> float:
    """Invert dirty price per £100 nominal to annualised YTM using safeguarded Newton-Raphson + Brent."""
    validate_gilt_spec(gilt)
    validate_settlement_window(gilt, settlement_date)
    target = float(target_dirty_price)
    if target <= 0.0:
        raise ValidationError(f"target_dirty_price must be positive, got {target_dirty_price}.")

    tol = tolerances.ytm_solver_tol if tolerances is not None else 1e-12
    flows, _, _ = _cash_flows_with_exponents(gilt, settlement_date, calendar, schedule=schedule)
    if not flows:
        raise ValidationError(f"Gilt {gilt.isin} has no remaining buyer cash flows after {settlement_date}.")

    f = float(gilt.frequency)

    def objective(y: float) -> float:
        p, _, _, _ = _dirty_price_and_derivatives(flows, y, gilt.frequency)
        return p - target

    # Establish strict monotone bracket [lo, hi] where objective(lo) >= 0 >= objective(hi)
    lo = -0.15
    hi = 0.50
    while objective(lo) < 0.0:
        lo = lo - 0.25 if lo > -0.8 * f else (lo - f) / 2.0
        if lo <= -0.999 * f:
            raise ValidationError(
                f"Dirty price {target_dirty_price} exceeds maximum attainable bond price for {gilt.isin}."
            )
    while objective(hi) > 0.0:
        hi *= 2.0
        if hi > 10.0:
            raise ValidationError(
                f"Dirty price {target_dirty_price} implies yield > 1000% for {gilt.isin}."
            )

    # Initial guess near coupon rate, clamped inside bracket
    y = float(gilt.coupon_rate)
    if not (lo < y < hi):
        y = 0.5 * (lo + hi)

    for _ in range(100):
        p, dp_dy, _, _ = _dirty_price_and_derivatives(flows, y, gilt.frequency)
        diff = p - target
        if abs(diff) < tol * max(1.0, target):
            return y

        if diff > 0.0:
            lo = max(lo, y)
        else:
            hi = min(hi, y)

        if abs(hi - lo) < tol:
            return 0.5 * (lo + hi)

        # Safeguarded Newton step
        if abs(dp_dy) > 1e-14:
            y_new = y - diff / dp_dy
        else:
            y_new = 0.5 * (lo + hi)

        if not (lo < y_new < hi):
            y_new = 0.5 * (lo + hi)
        y = y_new

    raise ConvergenceError(
        f"YTM solver failed to converge for {gilt.isin} at dirty_price={target_dirty_price} "
        f"within tolerance {tol} (final bracket [{lo:.8f}, {hi:.8f}])."
    )


def yield_from_clean_price(
    gilt: GiltSpec,
    settlement_date: date,
    target_clean_price: Decimal,
    calendar: UKLondonCalendar,
    schedule: Optional[Tuple[CouponPeriod, ...]] = None,
    tolerances: Optional[NumericalTolerances] = None,
    rounding: Optional[RoundingConfig] = None,
) -> float:
    """Invert clean price per £100 nominal to annualised YTM."""
    sched = schedule if schedule is not None else build_gilt_schedule(gilt, calendar)
    ai = accrued_interest(gilt, settlement_date, calendar, schedule=sched, rounding=rounding)
    dirty_target = target_clean_price + ai.accrued_per_100
    return yield_from_dirty_price(
        gilt=gilt,
        settlement_date=settlement_date,
        target_dirty_price=dirty_target,
        calendar=calendar,
        schedule=sched,
        tolerances=tolerances,
    )


def value_gilt_from_yield(
    gilt: GiltSpec,
    trade_date: date,
    ytm: float,
    calendar: UKLondonCalendar,
    settlement_date: Optional[date] = None,
    tolerances: Optional[NumericalTolerances] = None,
    rounding: Optional[RoundingConfig] = None,
) -> GiltValuation:
    """Compute complete gilt valuation, duration, convexity, and analytic + FD DV01 from YTM."""
    validate_gilt_spec(gilt)
    settle = (
        settlement_date
        if settlement_date is not None
        else calendar.settlement_date(trade_date, gilt.settlement_lag_days)
    )
    validate_settlement_window(gilt, settle)

    sched = build_gilt_schedule(gilt, calendar)
    flows, ai, _ = _cash_flows_with_exponents(gilt, settle, calendar, schedule=sched)
    dirty_f, d1, d2, mac_dur = _dirty_price_and_derivatives(flows, ytm, gilt.frequency)

    f = float(gilt.frequency)
    mod_dur = mac_dur / (1.0 + ytm / f)
    convexity = d2 / dirty_f if dirty_f > 0.0 else 0.0
    analytic_dv01_f = -d1 * 1e-4  # GBP per £100 nominal for +1bp yield rise

    # Central finite-difference DV01 verification
    bump_bps = tolerances.dv01_bump_bps if tolerances is not None else 0.5
    dy = bump_bps * 1e-4
    p_down, _, _, _ = _dirty_price_and_derivatives(flows, ytm - dy, gilt.frequency)
    p_up, _, _, _ = _dirty_price_and_derivatives(flows, ytm + dy, gilt.frequency)
    fd_dv01_f = (p_down - p_up) / (2.0 * bump_bps)
    rel_err = abs(analytic_dv01_f - fd_dv01_f) / max(abs(analytic_dv01_f), 1e-12)

    dp = rounding.price_per_100_dp if rounding is not None else 6
    rmode = rounding.rounding_mode if rounding is not None else "ROUND_HALF_UP"
    dirty_dec = round_price_per_100(Decimal(repr(dirty_f)), dp=dp, rounding_mode=rmode)
    clean_dec = round_price_per_100(dirty_dec - ai.accrued_per_100, dp=dp, rounding_mode=rmode)

    return GiltValuation(
        isin=gilt.isin,
        short_name=gilt.short_name,
        trade_date=trade_date,
        settlement_date=settle,
        currency=gilt.currency,
        is_ex_dividend=ai.is_ex_dividend,
        ex_dividend_date=ai.ex_dividend_date,
        next_coupon_date=ai.accrual_end,
        clean_price=clean_dec,
        accrued_interest=ai.accrued_per_100,
        dirty_price=dirty_dec,
        yield_to_maturity=ytm,
        macaulay_duration=mac_dur,
        modified_duration=mod_dur,
        convexity=convexity,
        dv01_per_100=round_price_per_100(Decimal(repr(analytic_dv01_f)), dp=dp, rounding_mode=rmode),
        fd_dv01_per_100=round_price_per_100(Decimal(repr(fd_dv01_f)), dp=dp, rounding_mode=rmode),
        dv01_fd_rel_error=rel_err,
        remaining_cash_flows=len(flows),
    )


def value_gilt_from_clean_price(
    gilt: GiltSpec,
    trade_date: date,
    clean_price: Decimal,
    calendar: UKLondonCalendar,
    settlement_date: Optional[date] = None,
    tolerances: Optional[NumericalTolerances] = None,
    rounding: Optional[RoundingConfig] = None,
) -> GiltValuation:
    """Invert clean market price to YTM and compute full valuation and risk metrics."""
    validate_gilt_spec(gilt)
    settle = (
        settlement_date
        if settlement_date is not None
        else calendar.settlement_date(trade_date, gilt.settlement_lag_days)
    )
    validate_settlement_window(gilt, settle)
    sched = build_gilt_schedule(gilt, calendar)
    ytm = yield_from_clean_price(
        gilt=gilt,
        settlement_date=settle,
        target_clean_price=clean_price,
        calendar=calendar,
        schedule=sched,
        tolerances=tolerances,
        rounding=rounding,
    )
    return value_gilt_from_yield(
        gilt=gilt,
        trade_date=trade_date,
        ytm=ytm,
        calendar=calendar,
        settlement_date=settle,
        tolerances=tolerances,
        rounding=rounding,
    )
