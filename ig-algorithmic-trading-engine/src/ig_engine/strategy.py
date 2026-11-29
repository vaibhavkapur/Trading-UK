"""Deterministic moving-average crossover signal generator using exact Decimals."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Deque, Optional

from .config import StrategyConfig
from .types import PriceTick, quantize_price


SMA_NUMERICAL_TOLERANCE = Decimal("0.00000001")  # 1e-8 documented tolerance


class SignalType(str, Enum):
    HOLD = "HOLD"
    OPEN_LONG = "OPEN_LONG"
    CLOSE_LONG = "CLOSE_LONG"


@dataclass(frozen=True)
class StrategySignal:
    signal: SignalType
    epic: str
    mid_price: Decimal
    fast_sma: Optional[Decimal]
    slow_sma: Optional[Decimal]
    reason: str


class SMACrossoverStrategy:
    """Simple Moving Average (fast/slow) crossover strategy over streaming mid prices."""

    def __init__(self, config: StrategyConfig) -> None:
        if config.fast_window <= 0 or config.slow_window <= 0:
            raise ValueError("SMA windows must be positive integers")
        if config.fast_window >= config.slow_window:
            raise ValueError("fast_window must be strictly less than slow_window")
        self.config = config
        self._prices: Deque[Decimal] = deque(maxlen=config.slow_window)
        self._prev_diff: Optional[Decimal] = None

    def reset(self) -> None:
        self._prices.clear()
        self._prev_diff = None

    def on_tick(self, tick: PriceTick, has_open_position: bool) -> StrategySignal:
        mid = quantize_price((tick.bid + tick.offer) / Decimal("2"))
        self._prices.append(mid)

        if len(self._prices) < self.config.slow_window:
            return StrategySignal(
                signal=SignalType.HOLD,
                epic=tick.epic,
                mid_price=mid,
                fast_sma=None,
                slow_sma=None,
                reason=f"WARMUP:{len(self._prices)}/{self.config.slow_window}",
            )

        prices_list = list(self._prices)
        fast_slice = prices_list[-self.config.fast_window :]
        fast_sma = sum(fast_slice, Decimal("0")) / Decimal(self.config.fast_window)
        slow_sma = sum(prices_list, Decimal("0")) / Decimal(self.config.slow_window)
        diff = fast_sma - slow_sma

        prev_diff = self._prev_diff
        self._prev_diff = diff

        # Bullish crossover: fast crosses above slow (prev <= tol and curr > tol)
        if (
            prev_diff is not None
            and prev_diff <= SMA_NUMERICAL_TOLERANCE
            and diff > SMA_NUMERICAL_TOLERANCE
            and not has_open_position
        ):
            return StrategySignal(
                signal=SignalType.OPEN_LONG,
                epic=tick.epic,
                mid_price=mid,
                fast_sma=quantize_price(fast_sma),
                slow_sma=quantize_price(slow_sma),
                reason="BULLISH_SMA_CROSSOVER",
            )

        # Bearish crossover: fast crosses below slow (prev >= -tol and curr < -tol)
        if (
            prev_diff is not None
            and prev_diff >= -SMA_NUMERICAL_TOLERANCE
            and diff < -SMA_NUMERICAL_TOLERANCE
            and has_open_position
        ):
            return StrategySignal(
                signal=SignalType.CLOSE_LONG,
                epic=tick.epic,
                mid_price=mid,
                fast_sma=quantize_price(fast_sma),
                slow_sma=quantize_price(slow_sma),
                reason="BEARISH_SMA_CROSSOVER",
            )

        return StrategySignal(
            signal=SignalType.HOLD,
            epic=tick.epic,
            mid_price=mid,
            fast_sma=quantize_price(fast_sma),
            slow_sma=quantize_price(slow_sma),
            reason="NO_CROSSOVER",
        )
