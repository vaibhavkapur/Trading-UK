from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
import math
from typing import Dict, List, Sequence, Tuple

from gbp_fx.analytics.metrics import PerformanceMetrics, compute_performance_metrics
from gbp_fx.config import CostAssumptions, EngineConfig
from gbp_fx.data.store import FXQuoteStore
from gbp_fx.execution.simulator import FXBacktestSimulator
from gbp_fx.models import format_utc


@dataclass(frozen=True)
class WalkForwardFold:
    fold_index: int
    train_start_utc: datetime
    train_end_utc: datetime
    oos_start_utc: datetime
    oos_end_utc: datetime
    oos_return: float
    oos_sharpe: float
    oos_max_dd: float
    oos_trades: int
    oos_spread_gbp: Decimal
    oos_rollover_gbp: Decimal


@dataclass(frozen=True)
class WalkForwardSummary:
    strategy: str
    folds: Tuple[WalkForwardFold, ...]
    stitched_oos_return: float
    stitched_oos_sharpe: float
    stitched_oos_max_dd: float
    total_oos_trades: int
    total_oos_spread_gbp: Decimal
    total_oos_rollover_gbp: Decimal

    def to_dict(self) -> Dict[str, object]:
        return {
            "strategy": self.strategy,
            "num_folds": len(self.folds),
            "stitched_oos_return": round(self.stitched_oos_return, 6),
            "stitched_oos_sharpe": round(self.stitched_oos_sharpe, 4),
            "stitched_oos_max_dd": round(self.stitched_oos_max_dd, 6),
            "total_oos_trades": self.total_oos_trades,
            "total_oos_spread_gbp": str(self.total_oos_spread_gbp),
            "total_oos_rollover_gbp": str(self.total_oos_rollover_gbp),
            "folds": [
                {
                    "fold_index": f.fold_index,
                    "train_start_utc": format_utc(f.train_start_utc),
                    "train_end_utc": format_utc(f.train_end_utc),
                    "oos_start_utc": format_utc(f.oos_start_utc),
                    "oos_end_utc": format_utc(f.oos_end_utc),
                    "oos_return": round(f.oos_return, 6),
                    "oos_sharpe": round(f.oos_sharpe, 4),
                    "oos_max_dd": round(f.oos_max_dd, 6),
                    "oos_trades": f.oos_trades,
                    "oos_spread_gbp": str(f.oos_spread_gbp),
                    "oos_rollover_gbp": str(f.oos_rollover_gbp),
                }
                for f in self.folds
            ],
        }


@dataclass(frozen=True)
class CostSensitivityRow:
    regime_name: str
    spread_multiplier: Decimal
    slippage_pips: Decimal
    financing_markup_bps: Decimal
    enable_rollover: bool
    metrics: PerformanceMetrics


def run_walk_forward(
    config: EngineConfig,
    store: FXQuoteStore,
    strategy: str,
    num_folds: int = 4,
    train_fraction: float = 0.35,
) -> WalkForwardSummary:
    """Execute chronological expanding-window out-of-sample walk-forward evaluation.

    Each OOS fold begins immediately after the preceding training horizon with
    zero temporal overlap; warmup bars precede OOS scoring, and only OOS bar
    returns are stitched into the aggregate out-of-sample curve.
    """
    timestamps = store.list_timestamps(config.pairs)
    total_bars = len(timestamps)
    warmup = max(config.strategy.trend_slow_window, config.strategy.mr_window, config.strategy.vol_lookback_bars) + 5
    initial_train = max(warmup + 20, int(total_bars * train_fraction))
    remaining = total_bars - initial_train
    if remaining < num_folds * 30:
        raise ValueError(
            f"Insufficient bars ({total_bars}) for {num_folds} walk-forward folds"
        )

    fold_len = remaining // num_folds
    folds: List[WalkForwardFold] = []
    stitched_rets: List[float] = []
    stitched_eq = 1.0
    stitched_peak = 1.0
    stitched_max_dd = 0.0

    simulator = FXBacktestSimulator(config)

    for k in range(num_folds):
        train_start = timestamps[0]
        oos_start_idx = initial_train + k * fold_len
        oos_end_idx = (
            min(total_bars - 1, oos_start_idx + fold_len - 1)
            if k < num_folds - 1
            else total_bars - 1
        )
        train_end = timestamps[oos_start_idx - 1]
        oos_start = timestamps[oos_start_idx]
        oos_end = timestamps[oos_end_idx]

        # Run from warmup anchor before oos_start so lagged indicators are warm at oos_start,
        # but measure performance strictly inside [oos_start, oos_end].
        sim_start_idx = max(0, oos_start_idx - warmup)
        res = simulator.run(
            store=store,
            strategy=strategy,
            start_utc=timestamps[sim_start_idx],
            end_utc=oos_end,
            correlation_id=f"wf-{strategy}-f{k+1}",
        )

        oos_snaps = [s for s in res.snapshots if s.timestamp_utc >= oos_start]
        if len(oos_snaps) < 2:
            continue
        start_eq = float(oos_snaps[0].equity_gbp)
        end_eq = float(oos_snaps[-1].equity_gbp)
        fold_ret = (end_eq / start_eq) - 1.0 if start_eq > 0 else 0.0

        fold_bar_rets: List[float] = []
        f_peak = start_eq
        f_dd = 0.0
        for i in range(1, len(oos_snaps)):
            prev_e = float(oos_snaps[i - 1].equity_gbp)
            curr_e = float(oos_snaps[i].equity_gbp)
            if prev_e > 0:
                r = (curr_e / prev_e) - 1.0
                fold_bar_rets.append(r)
                stitched_rets.append(r)
                stitched_eq *= 1.0 + r
                if stitched_eq > stitched_peak:
                    stitched_peak = stitched_eq
                dd_now = (stitched_eq - stitched_peak) / stitched_peak
                if dd_now < stitched_max_dd:
                    stitched_max_dd = dd_now
            if curr_e > f_peak:
                f_peak = curr_e
            dd_local = (curr_e - f_peak) / f_peak if f_peak > 0 else 0.0
            if dd_local < f_dd:
                f_dd = dd_local

        if len(fold_bar_rets) >= 2:
            m = sum(fold_bar_rets) / len(fold_bar_rets)
            v = sum((x - m) ** 2 for x in fold_bar_rets) / (len(fold_bar_rets) - 1)
            sd = math.sqrt(max(v, 0.0))
            f_sharpe = (m / sd) * math.sqrt(float(config.strategy.bars_per_year)) if sd > 1e-12 else 0.0
        else:
            f_sharpe = 0.0

        oos_fills = [f for f in res.fills if f.timestamp_utc >= oos_start]
        oos_rolls = [r for r in res.rollover_events if r.timestamp_utc >= oos_start]
        oos_spread = sum((f.spread_cost_gbp for f in oos_fills), Decimal("0.00"))
        oos_roll_gbp = sum((r.rollover_pnl_gbp for r in oos_rolls), Decimal("0.00"))

        folds.append(
            WalkForwardFold(
                fold_index=k + 1,
                train_start_utc=train_start,
                train_end_utc=train_end,
                oos_start_utc=oos_start,
                oos_end_utc=oos_end,
                oos_return=fold_ret,
                oos_sharpe=f_sharpe,
                oos_max_dd=f_dd,
                oos_trades=len(oos_fills),
                oos_spread_gbp=oos_spread,
                oos_rollover_gbp=oos_roll_gbp,
            )
        )

    if len(stitched_rets) >= 2:
        sm = sum(stitched_rets) / len(stitched_rets)
        sv = sum((x - sm) ** 2 for x in stitched_rets) / (len(stitched_rets) - 1)
        ssd = math.sqrt(max(sv, 0.0))
        stitched_sharpe = (
            (sm / ssd) * math.sqrt(float(config.strategy.bars_per_year)) if ssd > 1e-12 else 0.0
        )
    else:
        stitched_sharpe = 0.0

    return WalkForwardSummary(
        strategy=strategy,
        folds=tuple(folds),
        stitched_oos_return=stitched_eq - 1.0,
        stitched_oos_sharpe=stitched_sharpe,
        stitched_oos_max_dd=stitched_max_dd,
        total_oos_trades=sum(f.oos_trades for f in folds),
        total_oos_spread_gbp=sum((f.oos_spread_gbp for f in folds), Decimal("0.00")),
        total_oos_rollover_gbp=sum((f.oos_rollover_gbp for f in folds), Decimal("0.00")),
    )


def default_cost_regimes(base_costs: CostAssumptions) -> Sequence[CostAssumptions]:
    """Four standard FX cost regimes for monotonic spread & rollover sensitivity sweeps."""
    return (
        replace(
            base_costs,
            regime_name="zero_cost",
            spread_multiplier=Decimal("0.0"),
            rollover_spread_multiplier=Decimal("0.0"),
            off_hours_spread_multiplier=Decimal("0.0"),
            slippage_pips=Decimal("0.0"),
            enable_rollover=False,
            broker_financing_markup_bps=Decimal("0"),
        ),
        replace(
            base_costs,
            regime_name="institutional_tight",
            spread_multiplier=Decimal("0.5"),
            rollover_spread_multiplier=Decimal("1.4"),
            off_hours_spread_multiplier=Decimal("1.1"),
            slippage_pips=Decimal("0.05"),
            enable_rollover=True,
            broker_financing_markup_bps=Decimal("15"),
        ),
        replace(
            base_costs,
            regime_name="retail_base",
            spread_multiplier=Decimal("1.0"),
            rollover_spread_multiplier=Decimal("2.2"),
            off_hours_spread_multiplier=Decimal("1.4"),
            slippage_pips=Decimal("0.20"),
            enable_rollover=True,
            broker_financing_markup_bps=Decimal("50"),
        ),
        replace(
            base_costs,
            regime_name="stressed_wide",
            spread_multiplier=Decimal("2.5"),
            rollover_spread_multiplier=Decimal("4.0"),
            off_hours_spread_multiplier=Decimal("3.0"),
            slippage_pips=Decimal("0.80"),
            enable_rollover=True,
            broker_financing_markup_bps=Decimal("150"),
        ),
    )


def run_cost_sensitivity(
    config: EngineConfig,
    store: FXQuoteStore,
    strategy: str,
    regimes: Sequence[CostAssumptions] | None = None,
) -> List[CostSensitivityRow]:
    """Evaluate a strategy across multiple spread, slippage, and rollover regimes."""
    active_regimes = regimes if regimes is not None else default_cost_regimes(config.costs)
    rows: List[CostSensitivityRow] = []
    for regime in active_regimes:
        cfg_regime = replace(config, costs=regime)
        sim = FXBacktestSimulator(cfg_regime)
        res = sim.run(store=store, strategy=strategy, correlation_id=f"sens-{strategy}-{regime.regime_name}")
        metrics = compute_performance_metrics(res, bars_per_year=config.strategy.bars_per_year)
        rows.append(
            CostSensitivityRow(
                regime_name=regime.regime_name,
                spread_multiplier=regime.spread_multiplier,
                slippage_pips=regime.slippage_pips,
                financing_markup_bps=regime.broker_financing_markup_bps,
                enable_rollover=regime.enable_rollover,
                metrics=metrics,
            )
        )
    return rows
