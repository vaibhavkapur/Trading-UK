"""Conventional UK gilt cash-flow schedule builder following DMO Act/Act ICMA rules."""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from typing import List, Optional, Tuple

from gilt_analytics.calendar import UKLondonCalendar, add_months, month_step_for_frequency
from gilt_analytics.errors import ValidationError
from gilt_analytics.models import CouponPeriod, GiltSpec
from gilt_analytics.validation import validate_gilt_spec


def _is_month_end(d: date) -> bool:
    return (d + timedelta(days=1)).month != d.month


def _step_coupon_date(anchor: date, step_index: int, months_per_period: int, eom: bool) -> date:
    """Step backward/forward from anchor date preserving end-of-month if anchor is month-end."""
    target = add_months(anchor, step_index * months_per_period)
    if eom:
        # Snap to end of target month
        if target.month == 12:
            next_m = date(target.year + 1, 1, 1)
        else:
            next_m = date(target.year, target.month + 1, 1)
        return next_m - timedelta(days=1)
    return target


def _compute_irregular_first_coupon_fraction(
    issue_date: date,
    first_coupon_date: date,
    months_per_period: int,
    eom: bool,
) -> Tuple[Decimal, date, date]:
    """Compute DMO Act/Act ICMA quasi-coupon fraction for short or long first coupon.

    Returns (fraction_of_regular_coupon, quasi_start_for_final_subperiod, first_coupon_date).
    """
    # Step backward from first_coupon_date in regular quasi-periods until <= issue_date
    quasi_dates = [first_coupon_date]
    k = 1
    while True:
        prev_q = _step_coupon_date(first_coupon_date, -k, months_per_period, eom)
        quasi_dates.append(prev_q)
        if prev_q <= issue_date:
            break
        k += 1

    # quasi_dates is descending: [first_coupon, q_1, ..., q_k] where q_k <= issue_date < q_{k-1}
    full_subperiods = k - 1
    partial_start = quasi_dates[-1]
    partial_end = quasi_dates[-2]
    partial_days = (partial_end - issue_date).days
    quasi_period_days = (partial_end - partial_start).days
    fraction = Decimal(full_subperiods) + (Decimal(partial_days) / Decimal(quasi_period_days))
    return fraction, partial_start, partial_end


def build_gilt_schedule(
    gilt: GiltSpec,
    calendar: UKLondonCalendar,
) -> Tuple[CouponPeriod, ...]:
    """Construct the full unadjusted accrual and adjusted payment schedule for a conventional gilt.

    Follows UK DMO conventions:
    - Coupon accrual dates roll backward from maturity_date at fixed calendar intervals.
    - Payment dates adjust forward to the next UK London business day (Following), while
      accrual remains unadjusted (Act/Act ICMA).
    - Ex-dividend date is `gilt.ex_dividend_days` (default 7) UK business days before
      the unadjusted coupon due date.
    - Supports regular schedules as well as short or long irregular first coupon periods.
    """
    validate_gilt_spec(gilt)
    months_per_period = month_step_for_frequency(gilt.frequency)
    eom = _is_month_end(gilt.maturity_date)

    # Generate regular unadjusted coupon dates backward from maturity_date
    regular_dates_desc: List[date] = [gilt.maturity_date]
    step = 1
    while True:
        prev_d = _step_coupon_date(gilt.maturity_date, -step, months_per_period, eom)
        if gilt.first_coupon_date is not None:
            if prev_d < gilt.first_coupon_date:
                break
            regular_dates_desc.append(prev_d)
            if prev_d == gilt.first_coupon_date:
                break
        else:
            if prev_d <= gilt.issue_date:
                regular_dates_desc.append(prev_d)
                break
            regular_dates_desc.append(prev_d)
        step += 1

    coupon_dates = list(reversed(regular_dates_desc))

    # Build (accrual_start, accrual_end) pairs
    periods: List[CouponPeriod] = []
    regular_coupon_per_100 = (gilt.coupon_rate * Decimal("100")) / Decimal(gilt.frequency)

    if gilt.first_coupon_date is not None:
        if gilt.first_coupon_date != coupon_dates[0]:
            raise ValidationError(
                f"Gilt {gilt.isin} first_coupon_date ({gilt.first_coupon_date}) does not align with "
                f"regular maturity roll dates ending at {gilt.maturity_date} (nearest {coupon_dates[0]})."
            )
        # Check if first period is regular or irregular
        expected_regular_start = _step_coupon_date(gilt.first_coupon_date, -1, months_per_period, eom)
        first_is_irregular = gilt.issue_date != expected_regular_start
        period_boundaries: List[Tuple[date, date, bool]] = [
            (gilt.issue_date, gilt.first_coupon_date, first_is_irregular)
        ]
        for idx in range(len(coupon_dates) - 1):
            period_boundaries.append((coupon_dates[idx], coupon_dates[idx + 1], False))
    else:
        # coupon_dates[0] <= issue_date < coupon_dates[1]
        first_is_irregular = coupon_dates[0] != gilt.issue_date
        period_boundaries = [(gilt.issue_date, coupon_dates[1], first_is_irregular)]
        for idx in range(1, len(coupon_dates) - 1):
            period_boundaries.append((coupon_dates[idx], coupon_dates[idx + 1], False))

    total_periods = len(period_boundaries)
    for idx, (start_d, end_d, is_irreg) in enumerate(period_boundaries):
        if is_irreg:
            frac, q_start, q_end = _compute_irregular_first_coupon_fraction(
                issue_date=start_d,
                first_coupon_date=end_d,
                months_per_period=months_per_period,
                eom=eom,
            )
            cpn_amt = regular_coupon_per_100 * frac
            quasi_start = q_start
            quasi_end = q_end
        else:
            cpn_amt = regular_coupon_per_100
            quasi_start = start_d
            quasi_end = end_d

        principal_amt = gilt.redemption_value if idx == total_periods - 1 else Decimal("0")
        pay_d = calendar.adjust_following(end_d)
        ex_div_d = calendar.ex_dividend_date(end_d, gilt.ex_dividend_days)

        periods.append(
            CouponPeriod(
                period_index=idx,
                accrual_start=start_d,
                accrual_end=end_d,
                payment_date=pay_d,
                ex_dividend_date=ex_div_d,
                coupon_amount_per_100=cpn_amt,
                principal_amount_per_100=principal_amt,
                is_irregular=is_irreg,
                quasi_start=quasi_start,
                quasi_end=quasi_end,
            )
        )

    return tuple(periods)


def find_active_period(
    schedule: Tuple[CouponPeriod, ...],
    settlement_date: date,
) -> Tuple[int, CouponPeriod]:
    """Return the index and CouponPeriod containing settlement_date (accrual_start <= set < accrual_end)."""
    for idx, period in enumerate(schedule):
        if period.accrual_start <= settlement_date < period.accrual_end:
            return idx, period
    raise ValidationError(
        f"Settlement date {settlement_date} does not fall within schedule range "
        f"[{schedule[0].accrual_start}, {schedule[-1].accrual_end})."
    )
