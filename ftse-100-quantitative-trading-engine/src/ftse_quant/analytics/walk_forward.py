"""Chronological train/validation/test split, walk-forward validation, and cost sensitivity."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
import math
from typing import Dict, List, Optional, Sequence, Tuple

from ftse_quant.analytics.metrics import (
    PerformanceMetrics,
    TRADING_DAYS_PER_YEAR,
    compute_performance_metrics,
)
from ftse_quant.config import BacktestConfig, CostConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.engine import BacktestResult, QuantitativeEngine
from ftse_quant.models import DailyPortfolioState, STAT_TOLERANCE, quantize_money


@dataclass(frozen=True)
class ChronologicalSplitReport:
    """Strict chronological Train / Validation / Test evaluation report."""

    train_range: Tuple[date, date]
    validation_range: Tuple[date, date]
    test_range: Tuple[date, date]
    selected_lookback_days: int
    selected_top_n: int
    validation_sharpe: float
    test_result: BacktestResult
    benchmark_test_result: BacktestResult

    def to_dict(self) -> Dict[str, object]:
        return {
            "train_range": [self.train_range[0].isoformat(), self.train_range[1].isoformat()],
            "validation_range": [
                self.validation_range[0].isoformat(),
                self.validation_range[1].isoformat(),
            ],
            "test_range": [self.test_range[0].isoformat(), self.test_range[1].isoformat()],
            "selected_lookback_days": self.selected_lookback_days,
            "selected_top_n": self.selected_top_n,
            "validation_sharpe": round(self.validation_sharpe, 4),
            "test_metrics": self.test_result.metrics.to_dict(),
            "benchmark_test_metrics": self.benchmark_test_result.metrics.to_dict(),
        }


@dataclass(frozen=True)
class WalkForwardFoldResult:
    """Single chronological walk-forward fold with strictly out-of-sample test metrics."""

    fold_index: int
    train_start: date
    train_end: date
    validation_start: date
    validation_end: date
    test_start: date
    test_end: date
    selected_lookback_days: int
    selected_top_n: int
    validation_sharpe: float
    oos_total_return: float
    oos_sharpe: float
    oos_max_drawdown: float
    benchmark_oos_total_return: float
    benchmark_oos_sharpe: float
    oos_daily_returns: Tuple[Tuple[date, float], ...]
    benchmark_daily_returns: Tuple[Tuple[date, float], ...]

    def to_dict(self) -> Dict[str, object]:
        return {
            "fold_index": self.fold_index,
            "train_start": self.train_start.isoformat(),
            "train_end": self.train_end.isoformat(),
            "validation_start": self.validation_start.isoformat(),
            "validation_end": self.validation_end.isoformat(),
            "test_start": self.test_start.isoformat(),
            "test_end": self.test_end.isoformat(),
            "selected_lookback_days": self.selected_lookback_days,
            "selected_top_n": self.selected_top_n,
            "validation_sharpe": round(self.validation_sharpe, 4),
            "oos_total_return": round(self.oos_total_return, 6),
            "oos_sharpe": round(self.oos_sharpe, 4),
            "oos_max_drawdown": round(self.oos_max_drawdown, 6),
            "benchmark_oos_total_return": round(self.benchmark_oos_total_return, 6),
            "benchmark_oos_sharpe": round(self.benchmark_oos_sharpe, 4),
        }


@dataclass(frozen=True)
class WalkForwardReport:
    """Aggregated walk-forward out-of-sample report across all chronological folds."""

    folds: Tuple[WalkForwardFoldResult, ...]
    stitched_oos_total_return: float
    stitched_oos_cagr: float
    stitched_oos_sharpe: float
    stitched_oos_max_drawdown: float
    stitched_benchmark_total_return: float
    stitched_benchmark_cagr: float
    stitched_benchmark_sharpe: float

    def to_dict(self) -> Dict[str, object]:
        return {
            "num_folds": len(self.folds),
            "stitched_oos_total_return": round(self.stitched_oos_total_return, 6),
            "stitched_oos_cagr": round(self.stitched_oos_cagr, 6),
            "stitched_oos_sharpe": round(self.stitched_oos_sharpe, 4),
            "stitched_oos_max_drawdown": round(self.stitched_oos_max_drawdown, 6),
            "stitched_benchmark_total_return": round(self.stitched_benchmark_total_return, 6),
            "stitched_benchmark_cagr": round(self.stitched_benchmark_cagr, 6),
            "stitched_benchmark_sharpe": round(self.stitched_benchmark_sharpe, 4),
            "folds": [f.to_dict() for f in self.folds],
        }


@dataclass(frozen=True)
class CostSensitivityRow:
    """Backtest outcome under a specific transaction-cost assumption regime."""

    regime_name: str
    half_spread_bps: Decimal
    commission_bps: Decimal
    sdrt_bps: Decimal
    total_return: float
    cagr: float
    sharpe_ratio: float
    max_drawdown: float
    annualized_turnover_two_way: float
    total_explicit_costs_gbp: Decimal
    total_spread_costs_gbp: Decimal
    total_all_in_costs_gbp: Decimal
    reconciled: bool
    discrepancy_gbp: Decimal

    def to_dict(self) -> Dict[str, object]:
        return {
            "regime_name": self.regime_name,
            "half_spread_bps": str(self.half_spread_bps),
            "commission_bps": str(self.commission_bps),
            "sdrt_bps": str(self.sdrt_bps),
            "total_return": round(self.total_return, 6),
            "cagr": round(self.cagr, 6),
            "sharpe_ratio": round(self.sharpe_ratio, 4),
            "max_drawdown": round(self.max_drawdown, 6),
            "annualized_turnover_two_way": round(self.annualized_turnover_two_way, 4),
            "total_explicit_costs_gbp": str(self.total_explicit_costs_gbp),
            "total_spread_costs_gbp": str(self.total_spread_costs_gbp),
            "total_all_in_costs_gbp": str(self.total_all_in_costs_gbp),
            "reconciled": self.reconciled,
            "discrepancy_gbp": str(self.discrepancy_gbp),
        }


def _make_benchmark_config(base: BacktestConfig, start: date, end: date) -> BacktestConfig:
    return replace(
        base,
        start_date=start,
        end_date=end,
        signal=replace(base.signal, strategy="equal_weight"),
        portfolio=replace(base.portfolio, cash_buffer=Decimal("0.005")),
    )


def _select_best_params(
    engine: QuantitativeEngine,
    base_config: BacktestConfig,
    val_start: date,
    val_end: date,
) -> Tuple[int, int, float]:
    """Select (lookback_days, top_n) strictly using the validation period.

    Note: ``PointInTimeStore`` supplies historical bars prior to ``val_start``
    (from the train window) when computing lagged signals on ``val_start``, while
    zero data after ``val_end`` is ever accessed.
    """
    wf = base_config.walk_forward
    best_lb = base_config.signal.lookback_days
    best_top_n = base_config.portfolio.top_n
    best_score = -1e9

    for lb in wf.candidate_lookbacks:
        for top_n in wf.candidate_top_n:
            cand_cfg = replace(
                base_config,
                start_date=val_start,
                end_date=val_end,
                signal=replace(
                    base_config.signal,
                    lookback_days=lb,
                    min_history_days=max(lb + 1, base_config.signal.slow_ma_days),
                ),
                portfolio=replace(base_config.portfolio, top_n=top_n),
            )
            res = engine.run_backtest(cand_cfg)
            score = res.metrics.sharpe_ratio
            if score > best_score:
                best_score = score
                best_lb = lb
                best_top_n = top_n

    return best_lb, best_top_n, best_score


def run_chronological_split(
    store: PointInTimeStore,
    base_config: BacktestConfig,
    train_frac: float = 0.50,
    validation_frac: float = 0.25,
) -> ChronologicalSplitReport:
    """Run a strict non-overlapping chronological Train / Validation / Test split."""
    if train_frac <= 0 or validation_frac <= 0 or (train_frac + validation_frac) >= 1.0:
        raise ValueError("train_frac and validation_frac must be positive and sum to < 1.0.")

    dates = store.get_trading_dates(base_config.start_date, base_config.end_date)
    n = len(dates)
    if n < 300:
        raise ValueError(f"Chronological split requires >= 300 trading days; found {n}.")

    train_end_idx = int(n * train_frac)
    val_end_idx = int(n * (train_frac + validation_frac))

    train_start, train_end = dates[0], dates[train_end_idx - 1]
    val_start, val_end = dates[train_end_idx], dates[val_end_idx - 1]
    test_start, test_end = dates[val_end_idx], dates[-1]

    engine = QuantitativeEngine(store)
    best_lb, best_top_n, val_sharpe = _select_best_params(engine, base_config, val_start, val_end)

    bench_cfg = _make_benchmark_config(base_config, test_start, test_end)
    bench_test = engine.run_backtest(bench_cfg)

    test_cfg = replace(
        base_config,
        start_date=test_start,
        end_date=test_end,
        signal=replace(
            base_config.signal,
            lookback_days=best_lb,
            min_history_days=max(best_lb + 1, base_config.signal.slow_ma_days),
        ),
        portfolio=replace(base_config.portfolio, top_n=best_top_n),
    )
    strat_test = engine.run_backtest(test_cfg, benchmark_result=bench_test)

    return ChronologicalSplitReport(
        train_range=(train_start, train_end),
        validation_range=(val_start, val_end),
        test_range=(test_start, test_end),
        selected_lookback_days=best_lb,
        selected_top_n=best_top_n,
        validation_sharpe=val_sharpe,
        test_result=strat_test,
        benchmark_test_result=bench_test,
    )


def _summarize_return_stream(daily_returns: Sequence[Tuple[date, float]]) -> Tuple[float, float, float, float]:
    """Return (total_return, cagr, sharpe, max_drawdown) for a stitched daily return series."""
    if not daily_returns:
        return 0.0, 0.0, 0.0, 0.0
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    rets: List[float] = []
    for _d, r in daily_returns:
        rets.append(r)
        equity *= 1.0 + r
        if equity > peak:
            peak = equity
        dd = (equity - peak) / peak if peak > STAT_TOLERANCE else 0.0
        if dd < max_dd:
            max_dd = dd

    total_ret = equity - 1.0
    n = len(rets)
    years = n / TRADING_DAYS_PER_YEAR
    cagr = (equity ** (1.0 / years) - 1.0) if years > STAT_TOLERANCE and equity > STAT_TOLERANCE else 0.0
    mean_r = sum(rets) / float(n)
    var_r = sum((r - mean_r) ** 2 for r in rets) / float(n - 1) if n > 1 else 0.0
    ann_vol = math.sqrt(max(0.0, var_r)) * math.sqrt(TRADING_DAYS_PER_YEAR)
    sharpe = (mean_r * TRADING_DAYS_PER_YEAR) / ann_vol if ann_vol > STAT_TOLERANCE else 0.0
    return total_ret, cagr, sharpe, max_dd


def run_walk_forward(
    store: PointInTimeStore,
    base_config: BacktestConfig,
) -> WalkForwardReport:
    """Execute chronological expanding/rolling walk-forward validation."""
    wf = base_config.walk_forward
    dates = store.get_trading_dates(base_config.start_date, base_config.end_date)
    n = len(dates)
    min_required = wf.train_days + wf.validation_days + wf.test_days
    if n < min_required:
        raise ValueError(
            f"Walk-forward requires at least {min_required} trading days; found {n}."
        )

    engine = QuantitativeEngine(store)
    folds: List[WalkForwardFoldResult] = []
    stitched_strat: List[Tuple[date, float]] = []
    stitched_bench: List[Tuple[date, float]] = []

    fold_idx = 0
    cursor = 0
    while True:
        train_start_idx = 0 if wf.expanding_train else cursor
        train_end_idx = cursor + wf.train_days
        val_end_idx = train_end_idx + wf.validation_days
        test_end_idx = val_end_idx + wf.test_days
        if test_end_idx > n:
            break

        fold_idx += 1
        train_start = dates[train_start_idx]
        train_end = dates[train_end_idx - 1]
        val_start = dates[train_end_idx]
        val_end = dates[val_end_idx - 1]
        test_start = dates[val_end_idx]
        test_end = dates[test_end_idx - 1]

        best_lb, best_top_n, val_sharpe = _select_best_params(
            engine, base_config, val_start, val_end
        )

        bench_cfg = _make_benchmark_config(base_config, test_start, test_end)
        bench_res = engine.run_backtest(bench_cfg)

        test_cfg = replace(
            base_config,
            start_date=test_start,
            end_date=test_end,
            signal=replace(
                base_config.signal,
                lookback_days=best_lb,
                min_history_days=max(best_lb + 1, base_config.signal.slow_ma_days),
            ),
            portfolio=replace(base_config.portfolio, top_n=best_top_n),
        )
        test_res = engine.run_backtest(test_cfg, benchmark_result=bench_res)

        strat_rets = tuple(
            (s.trading_date, s.daily_return) for s in test_res.simulation.daily_states
        )
        bench_rets = tuple(
            (s.trading_date, s.daily_return) for s in bench_res.simulation.daily_states
        )
        stitched_strat.extend(strat_rets)
        stitched_bench.extend(bench_rets)

        folds.append(
            WalkForwardFoldResult(
                fold_index=fold_idx,
                train_start=train_start,
                train_end=train_end,
                validation_start=val_start,
                validation_end=val_end,
                test_start=test_start,
                test_end=test_end,
                selected_lookback_days=best_lb,
                selected_top_n=best_top_n,
                validation_sharpe=val_sharpe,
                oos_total_return=test_res.metrics.total_return,
                oos_sharpe=test_res.metrics.sharpe_ratio,
                oos_max_drawdown=test_res.metrics.max_drawdown,
                benchmark_oos_total_return=bench_res.metrics.total_return,
                benchmark_oos_sharpe=bench_res.metrics.sharpe_ratio,
                oos_daily_returns=strat_rets,
                benchmark_daily_returns=bench_rets,
            )
        )
        cursor += wf.step_days

    s_tot, s_cagr, s_sharpe, s_dd = _summarize_return_stream(stitched_strat)
    b_tot, b_cagr, b_sharpe, _b_dd = _summarize_return_stream(stitched_bench)

    return WalkForwardReport(
        folds=tuple(folds),
        stitched_oos_total_return=s_tot,
        stitched_oos_cagr=s_cagr,
        stitched_oos_sharpe=s_sharpe,
        stitched_oos_max_drawdown=s_dd,
        stitched_benchmark_total_return=b_tot,
        stitched_benchmark_cagr=b_cagr,
        stitched_benchmark_sharpe=b_sharpe,
    )


def run_cost_sensitivity(
    store: PointInTimeStore,
    base_config: BacktestConfig,
    regimes: Optional[Sequence[CostConfig]] = None,
) -> List[CostSensitivityRow]:
    """Evaluate a strategy across multiple cost assumptions and verify reconciliation."""
    if regimes is None:
        regimes = (
            CostConfig.zero_cost(),
            CostConfig(
                name="uk_institutional",
                half_spread_bps=Decimal("2.5"),
                commission_bps=Decimal("2.0"),
                min_commission_gbp=Decimal("2.00"),
                sdrt_bps=Decimal("50.0"),
                ptm_levy_gbp=Decimal("1.00"),
                ptm_threshold_gbp=Decimal("10000.00"),
            ),
            base_config.costs,
            CostConfig.high_cost(),
        )

    engine = QuantitativeEngine(store)
    rows: List[CostSensitivityRow] = []
    for cost_cfg in regimes:
        cfg = replace(base_config, costs=cost_cfg)
        res = engine.run_backtest(cfg)
        recon = res.simulation.reconciliation
        m = res.metrics
        rows.append(
            CostSensitivityRow(
                regime_name=cost_cfg.name,
                half_spread_bps=cost_cfg.half_spread_bps,
                commission_bps=cost_cfg.commission_bps,
                sdrt_bps=cost_cfg.sdrt_bps,
                total_return=m.total_return,
                cagr=m.cagr,
                sharpe_ratio=m.sharpe_ratio,
                max_drawdown=m.max_drawdown,
                annualized_turnover_two_way=m.annualized_turnover_two_way,
                total_explicit_costs_gbp=m.total_explicit_costs_gbp,
                total_spread_costs_gbp=m.total_spread_costs_gbp,
                total_all_in_costs_gbp=m.total_all_in_costs_gbp,
                reconciled=recon.reconciled,
                discrepancy_gbp=recon.discrepancy_gbp,
            )
        )
    return rows
