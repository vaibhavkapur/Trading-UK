"""Statistical research: cointegration, hedge-ratio estimation, rolling z-scores, and pair selection."""

from __future__ import annotations

from .selection import compute_causal_rolling_estimates, select_pairs_on_training_window
from .stats import (
    CointegrationResult,
    adjust_pvalues,
    engle_granger_coint,
    estimate_half_life,
    ols_simple,
    pearson_correlation,
)

__all__ = [
    "CointegrationResult",
    "adjust_pvalues",
    "compute_causal_rolling_estimates",
    "engle_granger_coint",
    "estimate_half_life",
    "ols_simple",
    "pearson_correlation",
    "select_pairs_on_training_window",
]
