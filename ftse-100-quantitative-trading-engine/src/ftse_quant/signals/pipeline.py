"""Strictly causal point-in-time momentum and trend signal pipeline.

All features are computed exclusively from backward-adjusted total-return
closes with ``trading_date <= signal_date`` and corporate actions with
``ex_date <= signal_date``. Future data perturbation cannot affect any
earlier signal.
"""

from __future__ import annotations

from datetime import date
import math
from typing import List, Sequence

from ftse_quant.config import SignalConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.models import STAT_TOLERANCE, SignalSnapshot


SUPPORTED_STRATEGIES = ("momentum", "trend", "momentum_trend", "equal_weight")


class SignalPipeline:
    """Computes lagged cross-sectional momentum and trend signals."""

    def __init__(self, config: SignalConfig) -> None:
        if config.strategy not in SUPPORTED_STRATEGIES:
            raise ValueError(
                f"Unsupported strategy '{config.strategy}'. Expected one of {SUPPORTED_STRATEGIES}."
            )
        if config.lookback_days <= config.skip_days:
            raise ValueError("lookback_days must be strictly greater than skip_days.")
        if config.fast_ma_days >= config.slow_ma_days:
            raise ValueError("fast_ma_days must be strictly less than slow_ma_days.")
        self._config = config

    @property
    def config(self) -> SignalConfig:
        return self._config

    def generate_signals(
        self,
        store: PointInTimeStore,
        index_name: str,
        signal_date: date,
    ) -> List[SignalSnapshot]:
        """Evaluate signals at close of ``signal_date`` for active index constituents."""
        universe = store.get_universe(index_name, signal_date)
        required_bars = max(
            self._config.min_history_days,
            self._config.lookback_days + 1,
            self._config.slow_ma_days,
            self._config.vol_lookback_days + 1,
        )

        snapshots: List[SignalSnapshot] = []
        for ticker in universe:
            if self._config.strategy == "equal_weight":
                bar = store.get_latest_bar_on_or_before(ticker, signal_date)
                if bar is None:
                    snapshots.append(
                        SignalSnapshot(
                            signal_date=signal_date,
                            ticker=ticker,
                            strategy=self._config.strategy,
                            score=0.0,
                            trend_pass=False,
                            realized_vol=0.0,
                            momentum_raw=0.0,
                            eligible=False,
                            reason="NO_PRICE_HISTORY",
                        )
                    )
                else:
                    snapshots.append(
                        SignalSnapshot(
                            signal_date=signal_date,
                            ticker=ticker,
                            strategy=self._config.strategy,
                            score=1.0,
                            trend_pass=True,
                            realized_vol=0.20,
                            momentum_raw=0.0,
                            eligible=True,
                            reason="ACTIVE_CONSTITUENT",
                        )
                    )
                continue

            series = store.get_adjusted_close_series(
                ticker=ticker,
                as_of_date=signal_date,
                lookback_bars=required_bars,
                include_dividends=True,
            )
            if len(series) < required_bars:
                snapshots.append(
                    SignalSnapshot(
                        signal_date=signal_date,
                        ticker=ticker,
                        strategy=self._config.strategy,
                        score=0.0,
                        trend_pass=False,
                        realized_vol=0.0,
                        momentum_raw=0.0,
                        eligible=False,
                        reason=f"INSUFFICIENT_HISTORY({len(series)}<{required_bars})",
                    )
                )
                continue

            closes = [px for _d, px in series]
            momentum_raw = self._compute_lagged_momentum(closes)
            fast_ma = self._sma(closes, self._config.fast_ma_days)
            slow_ma = self._sma(closes, self._config.slow_ma_days)
            trend_pass = (closes[-1] > slow_ma + STAT_TOLERANCE) and (
                fast_ma > slow_ma + STAT_TOLERANCE
            )
            realized_vol = self._annualized_vol(closes, self._config.vol_lookback_days)

            if self._config.strategy == "momentum":
                score = momentum_raw
                eligible = math.isfinite(score)
                reason = "MOMENTUM_RANKED" if eligible else "NON_FINITE_SCORE"
            elif self._config.strategy == "trend":
                score = (fast_ma / slow_ma) - 1.0 if slow_ma > STAT_TOLERANCE else 0.0
                eligible = trend_pass and math.isfinite(score)
                reason = "TREND_UP" if eligible else "TREND_FILTER_OFF"
            else:  # momentum_trend
                score = momentum_raw
                eligible = trend_pass and (momentum_raw > 0.0) and math.isfinite(score)
                if eligible:
                    reason = "MOMENTUM_AND_TREND_PASS"
                elif not trend_pass:
                    reason = "TREND_FILTER_OFF"
                else:
                    reason = "NEGATIVE_MOMENTUM"

            snapshots.append(
                SignalSnapshot(
                    signal_date=signal_date,
                    ticker=ticker,
                    strategy=self._config.strategy,
                    score=score,
                    trend_pass=trend_pass,
                    realized_vol=realized_vol,
                    momentum_raw=momentum_raw,
                    eligible=eligible,
                    reason=reason,
                )
            )

        return snapshots

    def _compute_lagged_momentum(self, closes: Sequence[float]) -> float:
        end_idx = len(closes) - 1 - self._config.skip_days
        start_idx = len(closes) - 1 - self._config.lookback_days
        start_px = closes[start_idx]
        end_px = closes[end_idx]
        if start_px <= STAT_TOLERANCE:
            return 0.0
        return (end_px / start_px) - 1.0

    @staticmethod
    def _sma(closes: Sequence[float], window: int) -> float:
        subset = closes[-window:]
        return sum(subset) / float(len(subset))

    @staticmethod
    def _annualized_vol(closes: Sequence[float], window: int) -> float:
        subset = closes[-(window + 1) :]
        returns: List[float] = []
        for i in range(1, len(subset)):
            prev = subset[i - 1]
            if prev > STAT_TOLERANCE:
                returns.append((subset[i] / prev) - 1.0)
        if len(returns) < 2:
            return 0.20
        mean_r = sum(returns) / float(len(returns))
        var = sum((r - mean_r) ** 2 for r in returns) / float(len(returns) - 1)
        vol = math.sqrt(max(0.0, var)) * math.sqrt(252.0)
        return max(0.05, vol)
