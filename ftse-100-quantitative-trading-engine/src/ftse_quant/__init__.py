"""FTSE 100 Quantitative Trading Engine.

Offline-first research and backtesting prototype for long-only systematic
UK large-cap equity strategies with point-in-time membership, corporate
actions, configurable UK transaction costs, and walk-forward analytics.
"""

from __future__ import annotations

__version__ = "0.1.0"

from ftse_quant.config import (
    BacktestConfig,
    CostConfig,
    PortfolioConfig,
    RiskControlConfig,
    SignalConfig,
    WalkForwardConfig,
)
from ftse_quant.engine import BacktestResult, QuantitativeEngine

__all__ = [
    "__version__",
    "BacktestConfig",
    "BacktestResult",
    "CostConfig",
    "PortfolioConfig",
    "QuantitativeEngine",
    "RiskControlConfig",
    "SignalConfig",
    "WalkForwardConfig",
]
