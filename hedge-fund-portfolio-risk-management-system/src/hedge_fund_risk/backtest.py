"""Rolling VaR exception backtesting, Kupiec POF test, and Basel traffic-light classification."""

from __future__ import annotations

import math
from typing import List, Sequence

from .models import BacktestSummary
from .var_es import historical_var_es_from_losses


def chi2_df1_survival(stat: float) -> float:
    """Exact survival function P(Chi2(df=1) >= stat) = erfc(sqrt(stat / 2))."""
    if stat <= 0.0:
        return 1.0
    return math.erfc(math.sqrt(stat / 2.0))


def kupiec_pof_test(
    observations: int,
    exceptions: int,
    confidence_level: float,
    significance_level: float = 0.05,
) -> tuple:
    """Kupiec (1995) Proportion of Failures (POF) unconditional coverage test.

    Returns (lr_stat, p_value, rejected).
    """
    if observations < 1:
        raise ValueError("observations must be >= 1")
    if exceptions < 0 or exceptions > observations:
        raise ValueError("exceptions must be between 0 and observations")
    p = 1.0 - confidence_level
    if not (0.0 < p < 1.0):
        raise ValueError("confidence_level must be strictly in (0, 1)")

    n = observations
    x = exceptions
    p_hat = x / float(n)

    # Log-likelihood under null H0: true exception rate = p
    ll_null = (n - x) * math.log(1.0 - p) + x * math.log(p)

    # Log-likelihood under alternative H1: true exception rate = p_hat
    if x == 0:
        ll_alt = 0.0
    elif x == n:
        ll_alt = 0.0
    else:
        ll_alt = (n - x) * math.log(1.0 - p_hat) + x * math.log(p_hat)

    lr_stat = max(0.0, -2.0 * (ll_null - ll_alt))
    p_value = chi2_df1_survival(lr_stat)
    rejected = p_value < significance_level
    return lr_stat, p_value, rejected


def classify_basel_zone(observations: int, exceptions: int) -> str:
    """Classify 99% VaR exception count into Basel Green / Amber / Red zone (250-day scaled)."""
    if observations <= 0:
        return "UNKNOWN"
    scaled_250 = (exceptions / float(observations)) * 250.0
    if scaled_250 <= 4.5:
        return "GREEN"
    if scaled_250 <= 9.5:
        return "AMBER"
    return "RED"


def run_var_backtest(
    dates: Sequence[str],
    pnl_series: Sequence[float],
    confidence_level: float = 0.99,
    rolling_window_days: int = 120,
    kupiec_significance_level: float = 0.05,
) -> BacktestSummary:
    """Run strict out-of-sample rolling historical VaR exception backtest (no look-ahead)."""
    total = len(pnl_series)
    if len(dates) != total:
        raise ValueError("dates and pnl_series must have the same length")
    if total <= rolling_window_days:
        raise ValueError(
            f"Series length {total} must exceed rolling_window_days {rolling_window_days}"
        )

    losses = [-float(p) for p in pnl_series]
    exception_dates: List[str] = []
    cur_streak = 0
    max_streak = 0

    for t in range(rolling_window_days, total):
        train_losses = losses[t - rolling_window_days : t]
        var_1d, _ = historical_var_es_from_losses(
            train_losses, confidence_level=confidence_level, horizon_days=1
        )
        realized_loss = losses[t]
        if realized_loss > var_1d:
            exception_dates.append(str(dates[t]))
            cur_streak += 1
            if cur_streak > max_streak:
                max_streak = cur_streak
        else:
            cur_streak = 0

    n_tested = total - rolling_window_days
    n_exc = len(exception_dates)
    expected = n_tested * (1.0 - confidence_level)
    rate = n_exc / float(n_tested)
    lr_stat, p_val, rejected = kupiec_pof_test(
        observations=n_tested,
        exceptions=n_exc,
        confidence_level=confidence_level,
        significance_level=kupiec_significance_level,
    )
    zone = classify_basel_zone(observations=n_tested, exceptions=n_exc)

    return BacktestSummary(
        confidence_level=confidence_level,
        rolling_window_days=rolling_window_days,
        observations_tested=n_tested,
        exception_count=n_exc,
        expected_exceptions=round(expected, 4),
        exception_rate=rate,
        kupiec_lr_stat=round(lr_stat, 6),
        kupiec_p_value=round(p_val, 6),
        kupiec_rejected=rejected,
        basel_zone=zone,
        consecutive_exceptions_max=max_streak,
        exception_dates=tuple(exception_dates),
    )
