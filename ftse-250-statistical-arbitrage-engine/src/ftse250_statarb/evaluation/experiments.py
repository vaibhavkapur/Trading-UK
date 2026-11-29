"""Walk-forward validation, multiple-testing sensitivity, regime-break stress, and experiment publishing."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal
import json
import platform
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from ..backtest.engine import BacktestResult, PairsBacktestEngine
from ..config import EngineConfig
from ..data.store import MarketDataStore
from ..models import BacktestMetrics, ExperimentRecord, PairCandidate, q_cash
from ..research.selection import select_pairs_on_training_window


@dataclass(frozen=True)
class WalkForwardFoldResult:
    fold_index: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    candidates_evaluated: int
    selected_pairs: Tuple[str, ...]
    rejected_pairs: Tuple[str, ...]
    metrics: BacktestMetrics
    leg_risk_events: int


@dataclass(frozen=True)
class MultipleTestingRow:
    method: str
    tested_pairs: int
    selected_pairs: Tuple[str, ...]
    rejected_pairs: Tuple[str, ...]
    selected_count: int


@dataclass(frozen=True)
class RegimeBreakComparison:
    pair_id: str
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    regime_break_date: str
    uncontrolled: BacktestMetrics
    risk_controlled: BacktestMetrics
    net_pnl_improvement_gbp: Decimal
    max_drawdown_reduction_pct: float
    peak_gross_reduction_gbp: Decimal
    uncontrolled_avg_gross_post_break_gbp: Decimal
    risk_controlled_avg_gross_post_break_gbp: Decimal
    post_break_exposure_reduction_pct: float
    pair_halted_events: int


@dataclass(frozen=True)
class FullEvaluationReport:
    config_version: str
    config_fingerprint: str
    sql_backend: str
    dataset_id: str
    runtime_seconds: float
    environment: Dict[str, str]
    initial_candidates: Tuple[PairCandidate, ...]
    multiple_testing: Tuple[MultipleTestingRow, ...]
    walk_forward_folds: Tuple[WalkForwardFoldResult, ...]
    aggregate_wf_net_pnl_gbp: Decimal
    aggregate_wf_gross_pnl_gbp: Decimal
    aggregate_wf_tx_costs_gbp: Decimal
    aggregate_wf_borrow_costs_gbp: Decimal
    aggregate_wf_trades: int
    aggregate_wf_leg_risk_alerts: int
    aggregate_wf_leg_risk_recoveries: int
    aggregate_wf_blocked_entries: int
    stable_pair_replay: BacktestMetrics
    regime_break_stress: RegimeBreakComparison
    experiments: Tuple[ExperimentRecord, ...]

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def run_multiple_testing_sensitivity(
    store: MarketDataStore,
    config: EngineConfig,
    train_start: date,
    train_end: date,
) -> Tuple[MultipleTestingRow, ...]:
    """Compare pair selection under unadjusted, Benjamini-Hochberg, and Bonferroni thresholds."""
    rows: List[MultipleTestingRow] = []
    for method in ("none", "benjamini_hochberg", "bonferroni"):
        cands = select_pairs_on_training_window(
            store=store,
            config=config,
            train_start=train_start,
            train_end=train_end,
            multiple_testing_override=method,
        )
        sel = tuple(f"{c.leg_a}/{c.leg_b}" for c in cands if c.selected)
        rej = tuple(f"{c.leg_a}/{c.leg_b}" for c in cands if not c.selected)
        rows.append(
            MultipleTestingRow(
                method=method,
                tested_pairs=len(cands),
                selected_pairs=sel,
                rejected_pairs=rej,
                selected_count=len(sel),
            )
        )
    return tuple(rows)


def run_walk_forward(
    store: MarketDataStore,
    config: EngineConfig,
) -> Tuple[WalkForwardFoldResult, ...]:
    """Execute rolling out-of-sample walk-forward folds with strict temporal isolation."""
    dates = store.trading_dates
    wf = config.walk_forward
    folds: List[WalkForwardFoldResult] = []
    engine = PairsBacktestEngine(store, config)

    fold_idx = 0
    cursor = 0
    while cursor + wf.train_days + wf.test_days <= len(dates):
        train_start = dates[cursor]
        train_end = dates[cursor + wf.train_days - 1]
        test_start = dates[cursor + wf.train_days]
        test_end = dates[cursor + wf.train_days + wf.test_days - 1]

        cands = select_pairs_on_training_window(
            store=store,
            config=config,
            train_start=train_start,
            train_end=train_end,
        )
        selected = [c for c in cands if c.selected]
        rejected = [c for c in cands if not c.selected]

        res = engine.run(
            selected_pairs=selected,
            test_start=test_start,
            test_end=test_end,
            scenario_name=f"walk_forward_fold_{fold_idx + 1}",
        )
        folds.append(
            WalkForwardFoldResult(
                fold_index=fold_idx + 1,
                train_start=train_start,
                train_end=train_end,
                test_start=test_start,
                test_end=test_end,
                candidates_evaluated=len(cands),
                selected_pairs=tuple(f"{c.leg_a}/{c.leg_b}" for c in selected),
                rejected_pairs=tuple(f"{c.leg_a}/{c.leg_b}" for c in rejected),
                metrics=res.metrics,
                leg_risk_events=res.metrics.leg_risk_alerts,
            )
        )
        fold_idx += 1
        cursor += wf.step_days

    return tuple(folds)


def run_regime_break_stress(
    store: MarketDataStore,
    config: EngineConfig,
    pair_legs: Tuple[str, str] = ("CRFT", "DRVN"),
) -> RegimeBreakComparison:
    """Replay the regime-break pair under uncontrolled vs risk-controlled execution."""
    dates = store.trading_dates
    train_start = dates[0]
    train_end = dates[config.walk_forward.train_days - 1]
    test_start = dates[config.walk_forward.train_days]
    test_end = dates[-1]

    cands = select_pairs_on_training_window(
        store=store,
        config=config,
        train_start=train_start,
        train_end=train_end,
    )
    target = [c for c in cands if (c.leg_a, c.leg_b) == pair_legs]
    if not target:
        raise ValueError(f"Pair {pair_legs} not found in training candidates")

    engine = PairsBacktestEngine(store, config)
    uncontrolled_res = engine.run(
        selected_pairs=target,
        test_start=test_start,
        test_end=test_end,
        scenario_name="regime_break_uncontrolled",
        disable_risk_controls=True,
    )
    controlled_res = engine.run(
        selected_pairs=target,
        test_start=test_start,
        test_end=test_end,
        scenario_name="regime_break_risk_controlled",
        disable_risk_controls=False,
    )

    pnl_diff = q_cash(
        controlled_res.metrics.net_pnl_gbp - uncontrolled_res.metrics.net_pnl_gbp
    )
    dd_diff = round(
        uncontrolled_res.metrics.max_drawdown_pct - controlled_res.metrics.max_drawdown_pct,
        4,
    )
    gross_diff = q_cash(
        uncontrolled_res.metrics.peak_gross_exposure_gbp
        - controlled_res.metrics.peak_gross_exposure_gbp
    )
    rb_date_str = store.scenario_markers.get("regime_break_date", test_start.isoformat())
    rb_date = date.fromisoformat(rb_date_str)

    def _avg_gross_after(res: BacktestResult) -> Decimal:
        post = [s.gross_exposure_gbp for s in res.daily_snapshots if s.trade_date >= rb_date]
        if not post:
            return Decimal("0.00")
        return q_cash(sum(post, Decimal("0.00")) / Decimal(len(post)))

    unc_post_avg = _avg_gross_after(uncontrolled_res)
    ctl_post_avg = _avg_gross_after(controlled_res)
    exp_red_pct = (
        round(float((unc_post_avg - ctl_post_avg) / unc_post_avg) * 100.0, 2)
        if unc_post_avg > Decimal("0.00")
        else 0.0
    )
    halted_cnt = sum(
        1 for e in controlled_res.audit_events if e.event_type == "REGIME_BREAK_PAIR_HALTED"
    )

    return RegimeBreakComparison(
        pair_id=f"{pair_legs[0]}/{pair_legs[1]}",
        train_start=train_start,
        train_end=train_end,
        test_start=test_start,
        test_end=test_end,
        regime_break_date=rb_date_str,
        uncontrolled=uncontrolled_res.metrics,
        risk_controlled=controlled_res.metrics,
        net_pnl_improvement_gbp=pnl_diff,
        max_drawdown_reduction_pct=dd_diff,
        peak_gross_reduction_gbp=gross_diff,
        uncontrolled_avg_gross_post_break_gbp=unc_post_avg,
        risk_controlled_avg_gross_post_break_gbp=ctl_post_avg,
        post_break_exposure_reduction_pct=exp_red_pct,
        pair_halted_events=halted_cnt,
    )


def run_full_evaluation(
    store: MarketDataStore,
    config: EngineConfig,
) -> FullEvaluationReport:
    """Run the complete end-to-end research, walk-forward, and stress evaluation."""
    t0 = time.perf_counter()
    dates = store.trading_dates
    train_start = dates[0]
    train_end = dates[config.walk_forward.train_days - 1]
    oos_start = dates[config.walk_forward.train_days]
    oos_end = dates[-1]

    initial_candidates = select_pairs_on_training_window(
        store=store,
        config=config,
        train_start=train_start,
        train_end=train_end,
    )
    mt_rows = run_multiple_testing_sensitivity(store, config, train_start, train_end)
    wf_folds = run_walk_forward(store, config)

    # Stable cointegrated pair replay (ALBN/BRMR + FNHV/GRNT) over full out-of-sample window
    stable_cands = [
        c for c in initial_candidates if (c.leg_a, c.leg_b) in {("ALBN", "BRMR"), ("FNHV", "GRNT")}
    ]
    engine = PairsBacktestEngine(store, config)
    stable_res = engine.run(
        selected_pairs=stable_cands,
        test_start=oos_start,
        test_end=oos_end,
        scenario_name="stable_cointegrated_pairs_oos",
    )

    # Regime-break stress comparison on CRFT/DRVN
    rb_comp = run_regime_break_stress(store, config, pair_legs=("CRFT", "DRVN"))

    # Aggregate walk-forward totals
    agg_net = q_cash(sum((f.metrics.net_pnl_gbp for f in wf_folds), Decimal("0.00")))
    agg_gross = q_cash(sum((f.metrics.gross_pnl_gbp for f in wf_folds), Decimal("0.00")))
    agg_tx = q_cash(sum((f.metrics.transaction_costs_gbp for f in wf_folds), Decimal("0.00")))
    agg_borrow = q_cash(sum((f.metrics.borrow_costs_gbp for f in wf_folds), Decimal("0.00")))
    agg_trades = sum(f.metrics.total_trades for f in wf_folds)
    agg_alerts = sum(f.metrics.leg_risk_alerts for f in wf_folds)
    agg_recov = sum(f.metrics.leg_risk_recoveries for f in wf_folds)
    agg_blocked = sum(f.metrics.blocked_entries for f in wf_folds)

    # Publish BOTH successful AND failed/rejected experiments transparently
    experiments: List[ExperimentRecord] = []

    experiments.append(
        ExperimentRecord(
            experiment_id="EXP-001",
            name="Stable Cointegrated Pairs OOS Replay (ALBN/BRMR, FNHV/GRNT)",
            category="out_of_sample_replay",
            status=(
                "PASSED"
                if stable_res.metrics.net_pnl_gbp > stable_res.metrics.baseline_no_trade_net_pnl_gbp
                else "FAILED"
            ),
            summary=(
                f"Net PnL £{stable_res.metrics.net_pnl_gbp} vs no-trade baseline £0.00 "
                f"across {stable_res.metrics.total_trades} trades; "
                f"{stable_res.metrics.leg_risk_alerts} leg-risk alert(s), "
                f"{stable_res.metrics.leg_risk_recoveries} deterministic recovery(ies)."
            ),
            metrics={
                "net_pnl_gbp": str(stable_res.metrics.net_pnl_gbp),
                "gross_pnl_gbp": str(stable_res.metrics.gross_pnl_gbp),
                "transaction_costs_gbp": str(stable_res.metrics.transaction_costs_gbp),
                "borrow_costs_gbp": str(stable_res.metrics.borrow_costs_gbp),
                "max_drawdown_pct": stable_res.metrics.max_drawdown_pct,
                "trades": stable_res.metrics.total_trades,
            },
            failure_reasons=(
                ()
                if stable_res.metrics.net_pnl_gbp > Decimal("0.00")
                else ("net_pnl_below_no_trade_baseline_after_uk_sdrt_and_costs",)
            ),
        )
    )

    experiments.append(
        ExperimentRecord(
            experiment_id="EXP-002",
            name="Regime-Break Stress — Uncontrolled Execution (CRFT/DRVN)",
            category="stress_failure",
            status="FAILED",
            summary=(
                f"Uncontrolled replay during structural break suffered net PnL "
                f"£{rb_comp.uncontrolled.net_pnl_gbp} and max drawdown "
                f"{rb_comp.uncontrolled.max_drawdown_pct:.2f}%."
            ),
            metrics={
                "net_pnl_gbp": str(rb_comp.uncontrolled.net_pnl_gbp),
                "max_drawdown_pct": rb_comp.uncontrolled.max_drawdown_pct,
                "peak_gross_exposure_gbp": str(rb_comp.uncontrolled.peak_gross_exposure_gbp),
            },
            failure_reasons=(
                "structural_cointegration_breakdown_post_2024_11_19",
                "no_stop_loss_or_drawdown_halt",
            ),
        )
    )

    experiments.append(
        ExperimentRecord(
            experiment_id="EXP-003",
            name="Regime-Break Stress — Risk-Controlled Execution (CRFT/DRVN)",
            category="stress_mitigation",
            status="STRESS_CONTAINED",
            summary=(
                f"Risk controls (z-stop={config.strategy.z_stop}, cooldown, caps) "
                f"limited net PnL to £{rb_comp.risk_controlled.net_pnl_gbp} "
                f"(improvement of £{rb_comp.net_pnl_improvement_gbp} vs uncontrolled; "
                f"{rb_comp.risk_controlled.stop_loss_exits} stop-loss exit(s))."
            ),
            metrics={
                "net_pnl_gbp": str(rb_comp.risk_controlled.net_pnl_gbp),
                "net_pnl_improvement_gbp": str(rb_comp.net_pnl_improvement_gbp),
                "max_drawdown_pct": rb_comp.risk_controlled.max_drawdown_pct,
                "max_drawdown_reduction_pct": rb_comp.max_drawdown_reduction_pct,
                "stop_loss_exits": rb_comp.risk_controlled.stop_loss_exits,
            },
        )
    )

    # Explicitly publish rejected pairs from initial training selection
    for cand in initial_candidates:
        if not cand.selected:
            experiments.append(
                ExperimentRecord(
                    experiment_id=f"REJ-{cand.leg_a}-{cand.leg_b}",
                    name=f"Rejected Candidate Pair ({cand.leg_a}/{cand.leg_b}, {cand.sector})",
                    category="pair_selection_rejection",
                    status="REJECTED",
                    summary=(
                        f"ADF p={cand.adf_pvalue:.4f}, adj_p={cand.adjusted_pvalue:.4f}, "
                        f"half-life={cand.half_life_days:.1f}d; blocked by training filters."
                    ),
                    metrics={
                        "adf_pvalue": round(cand.adf_pvalue, 4),
                        "adjusted_pvalue": round(cand.adjusted_pvalue, 4),
                        "half_life_days": (
                            round(cand.half_life_days, 2)
                            if cand.half_life_days != float("inf")
                            else "inf"
                        ),
                    },
                    failure_reasons=cand.rejection_reasons,
                )
            )

    # Walk-forward aggregate experiment record
    experiments.append(
        ExperimentRecord(
            experiment_id="EXP-004",
            name=f"Walk-Forward Multi-Fold Evaluation ({len(wf_folds)} folds)",
            category="walk_forward",
            status="PASSED" if agg_net > Decimal("0.00") else "FAILED",
            summary=(
                f"Aggregate net PnL £{agg_net} (gross £{agg_gross}, tx costs £{agg_tx}, "
                f"borrow £{agg_borrow}) across {agg_trades} trades vs £0.00 no-trade baseline."
            ),
            metrics={
                "folds": len(wf_folds),
                "aggregate_net_pnl_gbp": str(agg_net),
                "aggregate_gross_pnl_gbp": str(agg_gross),
                "aggregate_tx_costs_gbp": str(agg_tx),
                "aggregate_borrow_costs_gbp": str(agg_borrow),
                "aggregate_trades": agg_trades,
                "leg_risk_recoveries": agg_recov,
            },
            failure_reasons=(
                ()
                if agg_net > Decimal("0.00")
                else ("aggregate_walk_forward_net_pnl_negative_including_regime_break_fold",)
            ),
        )
    )

    elapsed = round(time.perf_counter() - t0, 4)
    env_info = {
        "python_version": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "sql_backend": store.sql_backend,
    }

    return FullEvaluationReport(
        config_version=config.config_version,
        config_fingerprint=config.fingerprint(),
        sql_backend=store.sql_backend,
        dataset_id=store.provenance.dataset_id,
        runtime_seconds=elapsed,
        environment=env_info,
        initial_candidates=tuple(initial_candidates),
        multiple_testing=mt_rows,
        walk_forward_folds=wf_folds,
        aggregate_wf_net_pnl_gbp=agg_net,
        aggregate_wf_gross_pnl_gbp=agg_gross,
        aggregate_wf_tx_costs_gbp=agg_tx,
        aggregate_wf_borrow_costs_gbp=agg_borrow,
        aggregate_wf_trades=agg_trades,
        aggregate_wf_leg_risk_alerts=agg_alerts,
        aggregate_wf_leg_risk_recoveries=agg_recov,
        aggregate_wf_blocked_entries=agg_blocked,
        stable_pair_replay=stable_res.metrics,
        regime_break_stress=rb_comp,
        experiments=tuple(experiments),
    )


def render_markdown_report(report: FullEvaluationReport) -> str:
    """Render a clean human-readable Markdown summary of measured results."""
    lines: List[str] = []
    lines.append("# FTSE 250 Statistical Arbitrage Engine — Offline Evaluation Report")
    lines.append("")
    lines.append(
        "> **Disclaimer:** Synthetic offline simulation output only. "
        "Backtests are engineering diagnostics and are NOT expected returns."
    )
    lines.append("")
    lines.append(f"- **Dataset:** `{report.dataset_id}` (synthetic, MIT)")
    lines.append(
        f"- **Config:** `{report.config_version}` (fingerprint `{report.config_fingerprint}`)"
    )
    lines.append(
        f"- **Environment:** Python {report.environment['python_version']} on "
        f"{report.environment['platform']} (`{report.environment['machine']}`), "
        f"SQL store: `{report.sql_backend}`, wall time: `{report.runtime_seconds}s`"
    )
    lines.append("")

    lines.append("## 1. Initial Training-Window Pair Selection & Multiple-Testing Sensitivity")
    lines.append("")
    lines.append("| Method | Tested | Selected | Selected Pairs |")
    lines.append("|---|---:|---:|---|")
    for row in report.multiple_testing:
        sel_str = ", ".join(row.selected_pairs) if row.selected_pairs else "(none)"
        lines.append(
            f"| `{row.method}` | {row.tested_pairs} | {row.selected_count} | {sel_str} |"
        )
    lines.append("")

    lines.append("## 2. Stable Cointegrated Pairs Replay (Out-of-Sample vs No-Trade Baseline)")
    lines.append("")
    sm = report.stable_pair_replay
    lines.append(
        f"- Window: `{sm.start_date}` to `{sm.end_date}` | Trades: `{sm.total_trades}` | "
        f"Win rate: `{sm.win_rate_pct:.1f}%`"
    )
    lines.append(
        f"- Gross PnL: `£{sm.gross_pnl_gbp}` | Tx costs (incl. UK SDRT): `£{sm.transaction_costs_gbp}` | "
        f"Borrow costs: `£{sm.borrow_costs_gbp}`"
    )
    lines.append(
        f"- **Net PnL:** `£{sm.net_pnl_gbp}` vs No-Trade Baseline `£{sm.baseline_no_trade_net_pnl_gbp}` "
        f"(Excess: `£{sm.excess_vs_no_trade_gbp}`)"
    )
    lines.append(
        f"- Max Drawdown: `{sm.max_drawdown_pct:.2f}%` | Peak Gross Exposure: `£{sm.peak_gross_exposure_gbp}` | "
        f"Leg-Risk Alerts / Recoveries: `{sm.leg_risk_alerts}/{sm.leg_risk_recoveries}`"
    )
    lines.append("")

    lines.append("## 3. Regime-Break Stress Test (`CRFT/DRVN`, Break Date: "
                 f"`{report.regime_break_stress.regime_break_date}`)")
    lines.append("")
    rb = report.regime_break_stress
    lines.append("| Metric | Uncontrolled | Risk-Controlled | Control Impact |")
    lines.append("|---|---:|---:|---:|")
    lines.append(
        f"| Net PnL (GBP) | £{rb.uncontrolled.net_pnl_gbp} | "
        f"£{rb.risk_controlled.net_pnl_gbp} | £{rb.net_pnl_improvement_gbp:+} |"
    )
    lines.append(
        f"| Max Drawdown (%) | {rb.uncontrolled.max_drawdown_pct:.2f}% | "
        f"{rb.risk_controlled.max_drawdown_pct:.2f}% | "
        f"-{rb.max_drawdown_reduction_pct:.2f} pp |"
    )
    lines.append(
        f"| Peak Gross Exposure (GBP) | £{rb.uncontrolled.peak_gross_exposure_gbp} | "
        f"£{rb.risk_controlled.peak_gross_exposure_gbp} | £{rb.peak_gross_reduction_gbp} |"
    )
    lines.append(
        f"| Avg Post-Break Gross Exposure (GBP) | £{rb.uncontrolled_avg_gross_post_break_gbp} | "
        f"£{rb.risk_controlled_avg_gross_post_break_gbp} | "
        f"-{rb.post_break_exposure_reduction_pct:.2f}% |"
    )
    lines.append(
        f"| Stop-Loss Exits / Regime-Break Halts | {rb.uncontrolled.stop_loss_exits} / 0 | "
        f"{rb.risk_controlled.stop_loss_exits} / {rb.pair_halted_events} | — |"
    )
    lines.append("")

    lines.append("## 4. Walk-Forward Evaluation (Rolling Out-of-Sample Folds)")
    lines.append("")
    lines.append(
        "| Fold | Train Window | Test Window | Selected Pairs | Trades | Gross PnL | Costs+Borrow | Net PnL | Max DD | Leg-Risk |"
    )
    lines.append("|---:|---|---|---|---:|---:|---:|---:|---:|---:|")
    for f in report.walk_forward_folds:
        m = f.metrics
        tot_cost = q_cash(m.transaction_costs_gbp + m.borrow_costs_gbp)
        sel = ", ".join(f.selected_pairs) if f.selected_pairs else "(none)"
        lines.append(
            f"| {f.fold_index} | {f.train_start}..{f.train_end} | {f.test_start}..{f.test_end} | "
            f"{sel} | {m.total_trades} | £{m.gross_pnl_gbp} | £{tot_cost} | "
            f"£{m.net_pnl_gbp} | {m.max_drawdown_pct:.2f}% | {f.leg_risk_events} |"
        )
    lines.append("")
    lines.append(
        f"**Walk-Forward Aggregate:** Net PnL `£{report.aggregate_wf_net_pnl_gbp}` "
        f"(Gross `£{report.aggregate_wf_gross_pnl_gbp}`, Tx `£{report.aggregate_wf_tx_costs_gbp}`, "
        f"Borrow `£{report.aggregate_wf_borrow_costs_gbp}`) vs No-Trade Baseline `£0.00`."
    )
    lines.append("")

    lines.append("## 5. Published Experiment Registry (Successful, Contained, Failed & Rejected)")
    lines.append("")
    lines.append("| ID | Status | Experiment | Summary / Rejection Reasons |")
    lines.append("|---|---|---|---|")
    for exp in report.experiments:
        extra = f" Reasons: `{', '.join(exp.failure_reasons)}`" if exp.failure_reasons else ""
        lines.append(f"| `{exp.experiment_id}` | **{exp.status}** | {exp.name} | {exp.summary}{extra} |")
    lines.append("")
    return "\n".join(lines)
