"""Command-line interface for the FTSE 250 Statistical Arbitrage Engine."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import List, Optional

from .config import load_config
from .data.store import MarketDataStore
from .evaluation.experiments import (
    render_markdown_report,
    run_full_evaluation,
    run_regime_break_stress,
)


def _resolve_fixture_dir(config_path: Path, fixtures_dir_value: str) -> Path:
    candidate = Path(fixtures_dir_value)
    if candidate.is_absolute():
        return candidate
    # Try relative to repo root (parent of configs/) then CWD
    repo_root = config_path.resolve().parent.parent
    rel_to_root = repo_root / candidate
    if rel_to_root.exists():
        return rel_to_root
    return candidate.resolve()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ftse250-statarb",
        description="Offline FTSE 250 statistical arbitrage research and simulation engine.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=Path("configs/default.json"),
        help="Path to JSON configuration file (default: configs/default.json)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run full offline demo (selection, replay, stress, walk-forward).")
    p_demo.add_argument("--json-out", type=Path, default=None, help="Optional JSON report output path.")
    p_demo.add_argument("--md-out", type=Path, default=None, help="Optional Markdown report output path.")

    p_stress = sub.add_parser("stress", help="Run regime-break uncontrolled vs risk-controlled stress test.")
    p_stress.add_argument("--pair", default="CRFT/DRVN", help="Pair to stress test (default: CRFT/DRVN).")

    args = parser.parse_args(argv)
    cfg = load_config(args.config)
    fixture_dir = _resolve_fixture_dir(args.config, cfg.fixtures_dir)
    store = MarketDataStore.from_fixture_dir(fixture_dir)

    try:
        if args.command == "demo":
            report = run_full_evaluation(store, cfg)
            md = render_markdown_report(report)
            print(md)
            if args.json_out is not None:
                args.json_out.parent.mkdir(parents=True, exist_ok=True)
                args.json_out.write_text(
                    json.dumps(report.to_dict(), indent=2, default=str, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
            if args.md_out is not None:
                args.md_out.parent.mkdir(parents=True, exist_ok=True)
                args.md_out.write_text(md + "\n", encoding="utf-8")
            return 0

        if args.command == "stress":
            leg_a, leg_b = args.pair.split("/", 1)
            comp = run_regime_break_stress(store, cfg, pair_legs=(leg_a, leg_b))
            print(
                json.dumps(
                    {
                        "pair_id": comp.pair_id,
                        "regime_break_date": comp.regime_break_date,
                        "uncontrolled_net_pnl_gbp": str(comp.uncontrolled.net_pnl_gbp),
                        "risk_controlled_net_pnl_gbp": str(comp.risk_controlled.net_pnl_gbp),
                        "net_pnl_improvement_gbp": str(comp.net_pnl_improvement_gbp),
                        "uncontrolled_max_dd_pct": comp.uncontrolled.max_drawdown_pct,
                        "risk_controlled_max_dd_pct": comp.risk_controlled.max_drawdown_pct,
                        "stop_loss_exits": comp.risk_controlled.stop_loss_exits,
                    },
                    indent=2,
                )
            )
            return 0
    finally:
        store.close()

    return 1


if __name__ == "__main__":
    sys.exit(main())
