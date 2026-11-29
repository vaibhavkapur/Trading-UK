"""Hedge Fund Portfolio Risk Management System.

Offline-first daily portfolio risk platform for a hypothetical UK multi-asset
long/short fund: GBP valuation, exposure reconciliation, historical and
parametric VaR/ES, stress testing, liquidity proxies, VaR backtesting, limit
monitoring, breach escalation, and auditable daily reporting.
"""

from .engine import RiskEngine, run_daily_risk
from .models import (
    BreachAcknowledgement,
    BreachRecord,
    BreachStatus,
    DailyRiskReport,
    DataIssueSeverity,
    LimitSeverity,
    ReportStatus,
)

__all__ = [
    "BreachAcknowledgement",
    "BreachRecord",
    "BreachStatus",
    "DailyRiskReport",
    "DataIssueSeverity",
    "LimitSeverity",
    "ReportStatus",
    "RiskEngine",
    "run_daily_risk",
]

__version__ = "0.1.0"
