"""Command-line interface for OANDA Forex Trading Engine (practice/offline mode)."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
from typing import Optional, Sequence

from oanda_engine.config import EngineConfig
from oanda_engine.engine import OandaTradingEngine
from oanda_engine.replay import format_demo_summary, run_portfolio_demo


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="oanda-fx-engine",
        description="Practice-only OANDA v20 FX order and portfolio engine.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo_cmd = sub.add_parser("demo", help="Run the offline GBP/USD portfolio & disconnect/recovery demo.")
    demo_cmd.add_argument("--config", type=Path, default=None, help="Path to JSON configuration file.")
    demo_cmd.add_argument("--json", action="store_true", help="Emit raw JSON report instead of formatted summary.")
    demo_cmd.add_argument("--out", type=Path, default=None, help="Optional path to save JSON report.")

    inst_cmd = sub.add_parser("instruments", help="Discover and print instrument pip/precision metadata.")
    inst_cmd.add_argument("--config", type=Path, default=None, help="Path to JSON configuration file.")

    return parser


async def _run_instruments(config_path: Optional[Path]) -> None:
    base_dir = Path(__file__).resolve().parents[2]
    cfg = EngineConfig.load(config_path or (base_dir / "configs" / "default_practice.json"), base_dir=base_dir)
    engine = OandaTradingEngine(cfg)
    await engine.bootstrap()
    for inst in engine.catalog.list_instruments():
        print(
            f"{inst.name:8s} | display={inst.display_name:7s} | pipLocation={inst.pip_location:3d} "
            f"| pipSize={str(inst.pip_size):8s} | precision={inst.display_precision} "
            f"| marginRate={inst.margin_rate} | longFin={inst.financing.long_rate} | shortFin={inst.financing.short_rate}"
        )


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "demo":
        report = asyncio.run(run_portfolio_demo(config_path=args.config, write_report_path=args.out))
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(format_demo_summary(report))
        return 0
    if args.command == "instruments":
        asyncio.run(_run_instruments(args.config))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
