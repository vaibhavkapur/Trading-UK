"""Portfolio valuation, key-rate risk aggregation, and curve scenario analysis."""

from gilt_analytics.portfolio.analytics import evaluate_portfolio
from gilt_analytics.portfolio.scenarios import (
    ScenarioSpec,
    default_uk_gilt_scenarios,
    run_curve_scenarios,
)

__all__ = [
    "ScenarioSpec",
    "default_uk_gilt_scenarios",
    "evaluate_portfolio",
    "run_curve_scenarios",
]
