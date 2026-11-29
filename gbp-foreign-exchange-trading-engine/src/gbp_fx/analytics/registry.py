from __future__ import annotations

import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import sys
from typing import Dict, List, Optional, Sequence

from gbp_fx.analytics.metrics import PerformanceMetrics
from gbp_fx.analytics.walk_forward import CostSensitivityRow, WalkForwardSummary
from gbp_fx.config import EngineConfig, redact_secrets
from gbp_fx.execution.simulator import SimulationResult
from gbp_fx.models import format_utc


class ExperimentRegistry:
    """Persists reproducible FX research manifests, CSVs, and Markdown reports."""

    def __init__(self, base_dir: Path) -> None:
        self._base_dir = base_dir
        self._base_dir.mkdir(parents=True, exist_ok=True)

    def publish_run(
        self,
        config: EngineConfig,
        dataset_metadata: Dict[str, object],
        primary_result: SimulationResult,
        primary_metrics: PerformanceMetrics,
        strategy_comparison: Sequence[PerformanceMetrics] = (),
        walk_forward_summaries: Sequence[WalkForwardSummary] = (),
        cost_sensitivity: Sequence[CostSensitivityRow] = (),
    ) -> Path:
        run_dir = self._base_dir / primary_result.run_id
        run_dir.mkdir(parents=True, exist_ok=True)

        # 1. equity_curve.csv
        with (run_dir / "equity_curve.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "timestamp_utc",
                    "cash_gbp",
                    "unrealized_pnl_gbp",
                    "equity_gbp",
                    "used_margin_gbp",
                    "free_margin_gbp",
                    "gross_exposure_gbp",
                    "net_gbp_exposure",
                    "drawdown_pct",
                    "circuit_breaker_active",
                ]
            )
            for s in primary_result.snapshots:
                writer.writerow(
                    [
                        format_utc(s.timestamp_utc),
                        str(s.cash_gbp),
                        str(s.unrealized_pnl_gbp),
                        str(s.equity_gbp),
                        str(s.used_margin_gbp),
                        str(s.free_margin_gbp),
                        str(s.gross_exposure_gbp),
                        str(s.net_gbp_exposure),
                        f"{s.drawdown_pct:.6f}",
                        str(s.circuit_breaker_active).lower(),
                    ]
                )

        # 2. trades.csv
        with (run_dir / "trades.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(
                [
                    "fill_id",
                    "client_order_id",
                    "correlation_id",
                    "timestamp_utc",
                    "pair",
                    "side",
                    "units",
                    "execution_price",
                    "mid_price",
                    "spread_cost_gbp",
                    "slippage_cost_gbp",
                    "realized_pnl_gbp",
                    "session",
                    "quote_source",
                ]
            )
            for f in primary_result.fills:
                writer.writerow(
                    [
                        f.fill_id,
                        f.client_order_id,
                        f.correlation_id,
                        format_utc(f.timestamp_utc),
                        f.pair,
                        f.side.value,
                        str(f.units),
                        str(f.execution_price),
                        str(f.mid_price),
                        str(f.spread_cost_gbp),
                        str(f.slippage_cost_gbp),
                        str(f.realized_pnl_gbp),
                        f.session.value,
                        f.quote_source,
                    ]
                )

        # 3. currency_exposure.csv (final snapshot + per-bar currency decomposition)
        with (run_dir / "currency_exposure.csv").open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["timestamp_utc", "currency", "native_amount", "gbp_equivalent"])
            for s in primary_result.snapshots:
                for exp in s.currency_exposures:
                    writer.writerow(
                        [
                            format_utc(s.timestamp_utc),
                            exp.currency,
                            str(exp.native_amount),
                            str(exp.gbp_equivalent),
                        ]
                    )

        # 4. manifest.json
        manifest = redact_secrets(
            {
                "run_id": primary_result.run_id,
                "correlation_id": primary_result.correlation_id,
                "generated_at_utc": format_utc(datetime.now(timezone.utc)),
                "config_version": config.config_version,
                "config_hash": config.config_hash(),
                "dataset_hash": dataset_metadata.get("dataset_hash", "unknown"),
                "dataset_licence": dataset_metadata.get("licence", "unknown"),
                "dataset_is_synthetic": dataset_metadata.get("is_synthetic", True),
                "environment": {
                    "python": sys.version.split()[0],
                    "platform": platform.platform(),
                },
                "disclaimer": (
                    "Offline synthetic FX research simulation only. Do not interpret "
                    "backtest results as expected live trading returns."
                ),
                "config": config.to_dict(),
                "primary_metrics": primary_metrics.to_dict(),
                "strategy_comparison": [m.to_dict() for m in strategy_comparison],
                "walk_forward": [wf.to_dict() for wf in walk_forward_summaries],
                "cost_sensitivity": [
                    {
                        "regime_name": c.regime_name,
                        "spread_multiplier": str(c.spread_multiplier),
                        "slippage_pips": str(c.slippage_pips),
                        "financing_markup_bps": str(c.financing_markup_bps),
                        "enable_rollover": c.enable_rollover,
                        "metrics": c.metrics.to_dict(),
                    }
                    for c in cost_sensitivity
                ],
            }
        )
        (run_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        # 5. report.md
        lines: List[str] = [
            f"# GBP FX Research Report — `{primary_result.run_id}`",
            "",
            "> **Simulation Disclaimer:** Generated from synthetic offline fixtures "
            f"(`licence: {dataset_metadata.get('licence', 'SYNTHETIC-CC0-1.0')}`). "
            "Not live returns, not investment advice.",
            "",
            f"- **Correlation ID:** `{primary_result.correlation_id}`",
            f"- **Dataset Hash:** `{dataset_metadata.get('dataset_hash', 'unknown')}`",
            f"- **Config Hash:** `{config.config_hash()}`",
            f"- **Pairs:** `{', '.join(primary_result.pairs)}`",
            f"- **Period (UTC):** `{format_utc(primary_result.start_utc)}` -> `{format_utc(primary_result.end_utc)}`",
            f"- **Cash Reconciliation Discrepancy:** `£{primary_result.cash_discrepancy_gbp}` "
            f"(`{'OK' if primary_result.reconciliation_ok else 'MISMATCH'}`)",
            "",
        ]

        if strategy_comparison:
            lines.extend(
                [
                    "## Strategy Comparison",
                    "",
                    "| Strategy | TotRet | CAGR | Vol | Sharpe | MaxDD | Trades | Spread GBP | Rollover GBP |",
                    "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
                ]
            )
            for m in strategy_comparison:
                lines.append(
                    f"| `{m.strategy}` | {m.total_return:.2%} | {m.cagr:.2%} | {m.annualized_vol:.2%} | "
                    f"{m.sharpe_ratio:.2f} | {m.max_drawdown:.2%} | {m.trade_count} | "
                    f"£{m.total_spread_cost_gbp} | £{m.total_rollover_pnl_gbp} |"
                )
            lines.append("")

        if walk_forward_summaries:
            lines.extend(
                [
                    "## Walk-Forward Out-of-Sample Summary",
                    "",
                    "| Strategy | Folds | Stitched OOS Ret | OOS Sharpe | OOS MaxDD | OOS Trades |",
                    "|---|---:|---:|---:|---:|---:|",
                ]
            )
            for wf in walk_forward_summaries:
                lines.append(
                    f"| `{wf.strategy}` | {len(wf.folds)} | {wf.stitched_oos_return:.2%} | "
                    f"{wf.stitched_oos_sharpe:.2f} | {wf.stitched_oos_max_dd:.2%} | {wf.total_oos_trades} |"
                )
            lines.append("")

        if cost_sensitivity:
            lines.extend(
                [
                    "## Cost Sensitivity",
                    "",
                    "| Regime | Spread Mult | Slippage (pips) | Markup (bps) | TotRet | Sharpe | Spread GBP | Rollover GBP |",
                    "|---|---:|---:|---:|---:|---:|---:|---:|",
                ]
            )
            for c in cost_sensitivity:
                lines.append(
                    f"| `{c.regime_name}` | {c.spread_multiplier} | {c.slippage_pips} | "
                    f"{c.financing_markup_bps} | {c.metrics.total_return:.2%} | {c.metrics.sharpe_ratio:.2f} | "
                    f"£{c.metrics.total_spread_cost_gbp} | £{c.metrics.total_rollover_pnl_gbp} |"
                )
            lines.append("")

        (run_dir / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

        # 6. Append index record
        index_entry = {
            "run_id": primary_result.run_id,
            "correlation_id": primary_result.correlation_id,
            "strategy": primary_result.strategy,
            "regime": primary_result.regime_name,
            "dataset_hash": dataset_metadata.get("dataset_hash", "unknown"),
            "config_hash": config.config_hash(),
            "final_equity_gbp": str(primary_result.final_equity_gbp),
            "reconciliation_ok": primary_result.reconciliation_ok,
        }
        with (self._base_dir / "registry_index.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(index_entry, sort_keys=True) + "\n")

        return run_dir
