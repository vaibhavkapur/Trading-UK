"""Event-driven pairs backtesting engine with state machine and risk controls."""

from __future__ import annotations

from .engine import BacktestResult, DailySnapshot, PairsBacktestEngine

__all__ = ["BacktestResult", "DailySnapshot", "PairsBacktestEngine"]
