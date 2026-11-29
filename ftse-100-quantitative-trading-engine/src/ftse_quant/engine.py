"""Core backtesting orchestration engine connecting PIT data, signals, portfolio, and simulator."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Dict, List, Optional, Sequence, Tuple

from ftse_quant.analytics.metrics import (
    BenchmarkComparison,
    DrawdownEpisode,
    PerformanceMetrics,
    compare_to_benchmark,
    compute_drawdown_episodes,
    compute_performance_metrics,
)
from ftse_quant.config import BacktestConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.execution.simulator import EventFillSimulator, SimulationOutput
from ftse_quant.models import (
    DataProvenance,
    Order,
    SignalSnapshot,
    TargetAllocation,
    new_correlation_id,
)
from ftse_quant.portfolio.constructor import PortfolioConstructor, is_rebalance_day
from ftse_quant.signals.pipeline import SignalPipeline


@dataclass(frozen=True)
class BacktestResult:
    """Immutable result bundle from a single reproducible backtest execution."""

    correlation_id: str
    config: BacktestConfig
    config_hash: str
    dataset_hash: str
    provenance: DataProvenance
    simulation: SimulationOutput
    metrics: PerformanceMetrics
    drawdown_episodes: Tuple[DrawdownEpisode, ...]
    signals_by_date: Dict[date, Tuple[SignalSnapshot, ...]] = field(default_factory=dict)
    targets: Tuple[TargetAllocation, ...] = ()
    benchmark_comparison: Optional[BenchmarkComparison] = None


class QuantitativeEngine:
    """Offline systematic backtesting engine with strict next-session execution."""

    def __init__(self, store: PointInTimeStore) -> None:
        self._store = store

    @property
    def store(self) -> PointInTimeStore:
        return self._store

    def run_backtest(
        self,
        config: BacktestConfig,
        correlation_id: Optional[str] = None,
        benchmark_result: Optional[BacktestResult] = None,
        record_signals: bool = False,
    ) -> BacktestResult:
        """Execute a complete chronological backtest with next-session open fills."""
        corr_id = correlation_id or new_correlation_id(prefix=config.signal.strategy[:8])
        trading_dates = self._store.get_trading_dates(
            start_date=config.start_date,
            end_date=config.end_date,
        )
        if len(trading_dates) < 2:
            raise ValueError(
                f"Backtest requires at least 2 trading dates; found {len(trading_dates)}."
            )

        pipeline = SignalPipeline(config.signal)
        constructor = PortfolioConstructor(config.portfolio)
        simulator = EventFillSimulator(self._store, config)

        queued_orders: List[Order] = []
        signals_by_date: Dict[date, Tuple[SignalSnapshot, ...]] = {}
        targets: List[TargetAllocation] = []
        prev_date: Optional[date] = None

        for idx, current_date in enumerate(trading_dates):
            # 1. Execute orders queued from previous close & mark-to-market current day
            simulator.process_trading_day(current_date, queued_orders)
            queued_orders = []

            # 2. Evaluate signals at close of current_date for execution on next session (idx + 1)
            if idx + 1 >= len(trading_dates):
                prev_date = current_date
                continue

            next_date = trading_dates[idx + 1]
            rebal_due = is_rebalance_day(
                current_date=current_date,
                previous_date=prev_date,
                frequency=config.portfolio.rebalance_frequency,
            )

            active_universe = self._store.get_universe(config.index_name, current_date)
            active_set = set(active_universe)
            held_removed = (
                config.portfolio.exit_on_index_removal
                and any(t not in active_set for t in simulator.positions)
            )

            if rebal_due or held_removed:
                signals = pipeline.generate_signals(
                    store=self._store,
                    index_name=config.index_name,
                    signal_date=current_date,
                )
                if record_signals:
                    signals_by_date[current_date] = tuple(signals)

                target = constructor.construct_target(
                    store=self._store,
                    signals=signals,
                    signal_date=current_date,
                    execution_date=next_date,
                    correlation_id=corr_id,
                )
                targets.append(target)

                signal_bars = self._store.get_bars_on_date(current_date)
                queued_orders = simulator.build_rebalance_orders(
                    target=target,
                    signal_bars=signal_bars,
                    active_universe=active_universe,
                )

            prev_date = current_date

        sim_output = simulator.finalize()
        metrics = compute_performance_metrics(
            daily_states=sim_output.daily_states,
            fills=sim_output.fills,
            initial_capital=config.initial_capital_gbp,
        )
        dd_episodes = tuple(compute_drawdown_episodes(sim_output.daily_states, top_k=5))

        comparison: Optional[BenchmarkComparison] = None
        if benchmark_result is not None:
            comparison = compare_to_benchmark(
                strategy_states=sim_output.daily_states,
                benchmark_states=benchmark_result.simulation.daily_states,
                strategy_metrics=metrics,
                benchmark_metrics=benchmark_result.metrics,
                benchmark_name=benchmark_result.config.signal.strategy,
            )

        return BacktestResult(
            correlation_id=corr_id,
            config=config,
            config_hash=config.config_hash(),
            dataset_hash=self._store.dataset_hash(),
            provenance=self._store.provenance,
            simulation=sim_output,
            metrics=metrics,
            drawdown_episodes=dd_episodes,
            signals_by_date=signals_by_date,
            targets=tuple(targets),
            benchmark_comparison=comparison,
        )
