"""Reproducible experiment registry and Markdown/CSV/JSON report publisher."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import sys
from typing import Any, Dict, List, Optional, Sequence

from ftse_quant.analytics.walk_forward import (
    ChronologicalSplitReport,
    CostSensitivityRow,
    WalkForwardReport,
)
from ftse_quant.config import redact_mapping
from ftse_quant.engine import BacktestResult


RESEARCH_DISCLAIMER = (
    "SIMULATION DISCLAIMER: Results are generated offline on synthetic FTSE-like "
    "fixtures for engineering verification and research methodology illustration only. "
    "Backtested outcomes are NOT live returns, NOT investment advice, and make NO claim "
    "of future profitability."
)


@dataclass(frozen=True)
class PublishedArtifacts:
    """Paths to all files published for an experiment run."""

    run_id: str
    run_dir: Path
    manifest_path: Path
    report_path: Path
    equity_curve_path: Path
    trades_path: Path
    registry_index_path: Path


class ExperimentRegistry:
    """Persists reproducible manifests, CSV series, and Markdown reports."""

    def __init__(self, root_dir: Path) -> None:
        self._root_dir = Path(root_dir)
        self._root_dir.mkdir(parents=True, exist_ok=True)

    def publish_experiment(
        self,
        primary_result: BacktestResult,
        benchmark_result: Optional[BacktestResult] = None,
        additional_results: Optional[Dict[str, BacktestResult]] = None,
        walk_forward: Optional[WalkForwardReport] = None,
        chrono_split: Optional[ChronologicalSplitReport] = None,
        cost_sensitivity: Optional[Sequence[CostSensitivityRow]] = None,
        run_label: str = "experiment",
    ) -> PublishedArtifacts:
        ts_utc = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        run_id = f"{ts_utc}_{run_label}_{primary_result.correlation_id}"
        run_dir = self._root_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        manifest_path = run_dir / "manifest.json"
        report_path = run_dir / "report.md"
        equity_curve_path = run_dir / "equity_curve.csv"
        trades_path = run_dir / "trades.csv"
        registry_index_path = self._root_dir / "registry_index.jsonl"

        # 1. Write equity_curve.csv
        with equity_curve_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "trading_date",
                    "timestamp_utc",
                    "cash_gbp",
                    "equity_value_gbp",
                    "nav_gbp",
                    "daily_return",
                    "cumulative_return",
                    "drawdown",
                    "gross_exposure",
                    "turnover",
                    "explicit_costs_gbp",
                    "spread_costs_gbp",
                    "dividends_gbp",
                    "num_positions",
                ]
            )
            for s in primary_result.simulation.daily_states:
                writer.writerow(
                    [
                        s.trading_date.isoformat(),
                        s.timestamp_utc,
                        str(s.cash),
                        str(s.equity_value),
                        str(s.nav),
                        f"{s.daily_return:.8f}",
                        f"{s.cumulative_return:.8f}",
                        f"{s.drawdown:.8f}",
                        f"{s.gross_exposure:.6f}",
                        f"{s.turnover:.6f}",
                        str(s.explicit_costs_today),
                        str(s.spread_costs_today),
                        str(s.dividends_today),
                        s.num_positions,
                    ]
                )

        # 2. Write trades.csv
        with trades_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "fill_id",
                    "client_order_id",
                    "correlation_id",
                    "execution_date",
                    "execution_timestamp_utc",
                    "ticker",
                    "side",
                    "quantity",
                    "reference_open_gbp",
                    "fill_price_gbp",
                    "gross_notional_gbp",
                    "spread_cost_gbp",
                    "commission_gbp",
                    "sdrt_tax_gbp",
                    "ptm_levy_gbp",
                    "net_cash_flow_gbp",
                    "reason",
                ]
            )
            for f in primary_result.simulation.fills:
                writer.writerow(
                    [
                        f.fill_id,
                        f.client_order_id,
                        f.correlation_id,
                        f.execution_date.isoformat(),
                        f.execution_timestamp_utc,
                        f.ticker,
                        f.side.value,
                        f.quantity,
                        str(f.reference_open_price),
                        str(f.fill_price),
                        str(f.gross_notional),
                        str(f.costs.spread_cost),
                        str(f.costs.commission),
                        str(f.costs.sdrt_tax),
                        str(f.costs.ptm_levy),
                        str(f.net_cash_flow),
                        f.reason.value,
                    ]
                )

        # 3. Build and write manifest.json
        recon = primary_result.simulation.reconciliation
        manifest: Dict[str, Any] = {
            "run_id": run_id,
            "correlation_id": primary_result.correlation_id,
            "created_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "disclaimer": RESEARCH_DISCLAIMER,
            "environment": {
                "python_version": sys.version.split()[0],
                "platform": platform.platform(),
                "machine": platform.machine(),
            },
            "config_version": primary_result.config.config_version,
            "config_hash": primary_result.config_hash,
            "dataset_hash": primary_result.dataset_hash,
            "provenance": primary_result.provenance.to_dict(),
            "config": redact_mapping(primary_result.config.to_serializable_dict()),
            "reconciliation": {
                "initial_capital_gbp": str(recon.initial_capital),
                "ending_nav_gbp": str(recon.ending_nav),
                "total_nav_change_gbp": str(recon.total_nav_change),
                "realized_pnl_gbp": str(recon.realized_pnl),
                "unrealized_pnl_gbp": str(recon.unrealized_pnl),
                "total_dividends_gbp": str(recon.total_dividends),
                "total_explicit_costs_gbp": str(recon.total_explicit_costs),
                "total_spread_costs_gbp": str(recon.total_spread_costs),
                "total_traded_notional_gbp": str(recon.total_traded_notional),
                "discrepancy_gbp": str(recon.discrepancy_gbp),
                "reconciled": recon.reconciled,
            },
            "metrics": primary_result.metrics.to_dict(),
            "drawdown_episodes": [ep.to_dict() for ep in primary_result.drawdown_episodes],
            "benchmark_comparison": (
                primary_result.benchmark_comparison.to_dict()
                if primary_result.benchmark_comparison
                else None
            ),
            "benchmark_metrics": benchmark_result.metrics.to_dict() if benchmark_result else None,
            "additional_strategies": (
                {k: v.metrics.to_dict() for k, v in additional_results.items()}
                if additional_results
                else {}
            ),
            "chronological_split": chrono_split.to_dict() if chrono_split else None,
            "walk_forward": walk_forward.to_dict() if walk_forward else None,
            "cost_sensitivity": (
                [row.to_dict() for row in cost_sensitivity] if cost_sensitivity else []
            ),
        }

        with manifest_path.open("w", encoding="utf-8") as fh:
            json.dump(manifest, fh, indent=2, sort_keys=True)

        # 4. Write human-readable report.md
        report_md = self._render_markdown_report(
            run_id=run_id,
            primary_result=primary_result,
            benchmark_result=benchmark_result,
            additional_results=additional_results,
            walk_forward=walk_forward,
            chrono_split=chrono_split,
            cost_sensitivity=cost_sensitivity,
        )
        with report_path.open("w", encoding="utf-8") as fh:
            fh.write(report_md)

        # 5. Append to registry_index.jsonl
        index_record = {
            "run_id": run_id,
            "correlation_id": primary_result.correlation_id,
            "strategy": primary_result.config.signal.strategy,
            "config_hash": primary_result.config_hash,
            "dataset_hash": primary_result.dataset_hash,
            "total_return": round(primary_result.metrics.total_return, 6),
            "cagr": round(primary_result.metrics.cagr, 6),
            "sharpe_ratio": round(primary_result.metrics.sharpe_ratio, 4),
            "max_drawdown": round(primary_result.metrics.max_drawdown, 6),
            "reconciled": recon.reconciled,
            "report_path": str(report_path),
        }
        with registry_index_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(index_record, sort_keys=True) + "\n")

        return PublishedArtifacts(
            run_id=run_id,
            run_dir=run_dir,
            manifest_path=manifest_path,
            report_path=report_path,
            equity_curve_path=equity_curve_path,
            trades_path=trades_path,
            registry_index_path=registry_index_path,
        )

    def _render_markdown_report(
        self,
        run_id: str,
        primary_result: BacktestResult,
        benchmark_result: Optional[BacktestResult],
        additional_results: Optional[Dict[str, BacktestResult]],
        walk_forward: Optional[WalkForwardReport],
        chrono_split: Optional[ChronologicalSplitReport],
        cost_sensitivity: Optional[Sequence[CostSensitivityRow]],
    ) -> str:
        lines: List[str] = []
        lines.append(f"# FTSE 100 Quantitative Backtest Report — `{run_id}`")
        lines.append("")
        lines.append(f"> **Notice:** {RESEARCH_DISCLAIMER}")
        lines.append("")
        lines.append("## Run Metadata & Provenance")
        lines.append("")
        lines.append(f"- **Correlation ID:** `{primary_result.correlation_id}`")
        lines.append(f"- **Strategy:** `{primary_result.config.signal.strategy}`")
        lines.append(f"- **Config Version / Hash:** `{primary_result.config.config_version}` / `{primary_result.config_hash}`")
        lines.append(f"- **Dataset Hash:** `{primary_result.dataset_hash}`")
        lines.append(f"- **Data Source:** `{primary_result.provenance.source}` (Licence: `{primary_result.provenance.licence}`, Synthetic: `{primary_result.provenance.is_synthetic}`)")
        lines.append(f"- **Currency / Market Timezone:** `{primary_result.provenance.currency}` / `{primary_result.provenance.timezone_name}`")
        lines.append(f"- **Execution Assumption:** Next-session open (`08:00 Europe/London`) after prior close signal (`16:30 Europe/London`)")
        lines.append("")

        # Strategy comparison table
        lines.append("## Strategy Performance Comparison (Synthetic Offline Simulation)")
        lines.append("")
        lines.append("| Strategy | Total Return | CAGR | Ann. Vol | Sharpe | Max DD | 2-Way Turnover/yr | All-In Costs (GBP) | Reconciled |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |")

        rows_to_show: List[tuple] = [(primary_result.config.signal.strategy, primary_result)]
        if additional_results:
            for name, res in additional_results.items():
                rows_to_show.append((name, res))
        if benchmark_result is not None:
            rows_to_show.append(("equal_weight_benchmark", benchmark_result))

        for label, res in rows_to_show:
            m = res.metrics
            rec = "YES" if res.simulation.reconciliation.reconciled else "NO"
            lines.append(
                f"| `{label}` | {m.total_return*100:.2f}% | {m.cagr*100:.2f}% | "
                f"{m.annualized_volatility*100:.2f}% | {m.sharpe_ratio:.2f} | "
                f"{m.max_drawdown*100:.2f}% | {m.annualized_turnover_two_way*100:.1f}% | "
                f"£{m.total_all_in_costs_gbp:,.2f} | {rec} |"
            )
        lines.append("")

        if primary_result.benchmark_comparison is not None:
            bc = primary_result.benchmark_comparison
            lines.append("### Relative Benchmark Diagnostics")
            lines.append("")
            lines.append(f"- **Excess Total Return vs `{bc.benchmark_name}`:** {bc.excess_total_return*100:+.2f}%")
            lines.append(f"- **Excess CAGR:** {bc.excess_cagr*100:+.2f}%")
            lines.append(f"- **Tracking Error (Ann.):** {bc.tracking_error*100:.2f}%")
            lines.append(f"- **Information Ratio:** {bc.information_ratio:.2f}")
            lines.append(f"- **Beta / Annualized Alpha:** {bc.beta:.2f} / {bc.alpha_annualized*100:+.2f}%")
            lines.append("")

        # Accounting reconciliation
        recon = primary_result.simulation.reconciliation
        lines.append("## Accounting & P&L Reconciliation")
        lines.append("")
        lines.append(f"- **Initial Capital:** £{recon.initial_capital:,.2f}")
        lines.append(f"- **Ending NAV:** £{recon.ending_nav:,.2f} (Cash: £{recon.ending_cash:,.2f}, Equity: £{recon.ending_equity_value:,.2f})")
        lines.append(f"- **Realized P&L:** £{recon.realized_pnl:,.2f}")
        lines.append(f"- **Unrealized P&L:** £{recon.unrealized_pnl:,.2f}")
        lines.append(f"- **Dividends Credited:** £{recon.total_dividends:,.2f}")
        lines.append(f"- **Explicit Fees (Commission + SDRT + PTM):** £{recon.total_explicit_costs:,.2f}")
        lines.append(f"- **Implicit Half-Spread Slippage (embedded in fills):** £{recon.total_spread_costs:,.2f}")
        lines.append(f"- **Reconciliation Discrepancy:** £{recon.discrepancy_gbp:,.2f} (`reconciled={recon.reconciled}`)")
        lines.append("")

        # Drawdown episodes
        if primary_result.drawdown_episodes:
            lines.append("## Top Drawdown Episodes")
            lines.append("")
            lines.append("| Peak Date | Trough Date | Recovery Date | Depth | Duration (Trading Days) |")
            lines.append("| --- | --- | --- | ---: | ---: |")
            for ep in primary_result.drawdown_episodes:
                rec_str = ep.recovery_date.isoformat() if ep.recovery_date else "Unrecovered"
                lines.append(
                    f"| {ep.peak_date.isoformat()} | {ep.trough_date.isoformat()} | "
                    f"{rec_str} | {ep.depth*100:.2f}% | {ep.duration_days} |"
                )
            lines.append("")

        # Cost sensitivity
        if cost_sensitivity:
            lines.append("## Transaction Cost Sensitivity Analysis")
            lines.append("")
            lines.append("| Regime | Half-Spread (bps) | Comm (bps) | SDRT (bps) | Total Return | CAGR | Sharpe | Explicit Costs | Spread Costs | Reconciled |")
            lines.append("| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |")
            for row in cost_sensitivity:
                lines.append(
                    f"| `{row.regime_name}` | {row.half_spread_bps} | {row.commission_bps} | "
                    f"{row.sdrt_bps} | {row.total_return*100:.2f}% | {row.cagr*100:.2f}% | "
                    f"{row.sharpe_ratio:.2f} | £{row.total_explicit_costs_gbp:,.2f} | "
                    f"£{row.total_spread_costs_gbp:,.2f} | {'YES' if row.reconciled else 'NO'} |"
                )
            lines.append("")

        # Chronological split
        if chrono_split is not None:
            lines.append("## Chronological Train / Validation / Test Split")
            lines.append("")
            lines.append(f"- **Train:** {chrono_split.train_range[0]} to {chrono_split.train_range[1]}")
            lines.append(f"- **Validation:** {chrono_split.validation_range[0]} to {chrono_split.validation_range[1]} (Selected `lookback={chrono_split.selected_lookback_days}`, `top_n={chrono_split.selected_top_n}`, Val Sharpe={chrono_split.validation_sharpe:.2f})")
            lines.append(f"- **Out-of-Sample Test:** {chrono_split.test_range[0]} to {chrono_split.test_range[1]} — Strategy Return: {chrono_split.test_result.metrics.total_return*100:.2f}% (Sharpe {chrono_split.test_result.metrics.sharpe_ratio:.2f}) vs Benchmark: {chrono_split.benchmark_test_result.metrics.total_return*100:.2f}% (Sharpe {chrono_split.benchmark_test_result.metrics.sharpe_ratio:.2f})")
            lines.append("")

        # Walk-forward table
        if walk_forward is not None and walk_forward.folds:
            lines.append("## Walk-Forward Out-of-Sample Analysis")
            lines.append("")
            lines.append(
                f"- **Stitched OOS Strategy:** Total Return {walk_forward.stitched_oos_total_return*100:.2f}%, "
                f"CAGR {walk_forward.stitched_oos_cagr*100:.2f}%, Sharpe {walk_forward.stitched_oos_sharpe:.2f}, "
                f"Max DD {walk_forward.stitched_oos_max_drawdown*100:.2f}%"
            )
            lines.append(
                f"- **Stitched OOS Equal-Weight Benchmark:** Total Return {walk_forward.stitched_benchmark_total_return*100:.2f}%, "
                f"CAGR {walk_forward.stitched_benchmark_cagr*100:.2f}%, Sharpe {walk_forward.stitched_benchmark_sharpe:.2f}"
            )
            lines.append("")
            lines.append("| Fold | Validation Window | OOS Test Window | Selected (LB, TopN) | Val Sharpe | OOS Return | OOS Sharpe | Bench OOS Return |")
            lines.append("| ---: | --- | --- | --- | ---: | ---: | ---: | ---: |")
            for f in walk_forward.folds:
                lines.append(
                    f"| {f.fold_index} | {f.validation_start}..{f.validation_end} | "
                    f"{f.test_start}..{f.test_end} | ({f.selected_lookback_days}, {f.selected_top_n}) | "
                    f"{f.validation_sharpe:.2f} | {f.oos_total_return*100:.2f}% | "
                    f"{f.oos_sharpe:.2f} | {f.benchmark_oos_total_return*100:.2f}% |"
                )
            lines.append("")

        return "\n".join(lines)
