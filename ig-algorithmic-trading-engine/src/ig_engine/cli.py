"""Command-line interface for the IG Algorithmic Trading Engine."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from .config import DemoCredentials, load_config
from .replay import run_portfolio_demo


def _cmd_demo(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    out_dir = Path(args.output_dir).resolve() if args.output_dir else (root / "artifacts")
    cfg_path = Path(args.config).resolve() if args.config else None

    summary = run_portfolio_demo(
        project_root=root,
        output_dir=out_dir,
        config_path=cfg_path,
    )
    print("=== IG Algorithmic Trading Engine — Offline Portfolio Demo ===")
    print(f"Elapsed: {summary.elapsed_ms} ms")
    print(f"Trace:   {summary.trace_path}")
    print(f"Report:  {summary.report_path}")
    print(json.dumps(summary.scenario_results, indent=2))
    return 0


def _cmd_smoke_demo(args: argparse.Namespace) -> int:
    """Safely check optional external IG demo eligibility without touching live endpoints."""
    root = Path(args.root).resolve()
    cfg_path = Path(args.config).resolve() if args.config else (root / "configs" / "engine.example.json")
    cfg = load_config(cfg_path)
    cfg.validate_endpoints()
    creds = DemoCredentials.from_env()
    if creds is None:
        print(
            "External IG demo credentials (IG_DEMO_API_KEY, IG_DEMO_IDENTIFIER, IG_DEMO_PASSWORD) "
            "are not configured. Skipping external demo smoke check; offline simulation remains default."
        )
        return 0
    print(
        f"Demo credentials detected ({creds!r}) and demo allowlist verified for {cfg.base_url}. "
        "External network smoke requests are disabled unless explicitly integrated with an authorised demo transport."
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ig-trading-engine",
        description="IG Algorithmic Trading Engine (Demo-Only Offline Prototype)",
    )
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parents[2]),
        help="Project root directory containing configs/ and fixtures/",
    )
    parser.add_argument(
        "--config",
        default=None,
        help="Path to engine configuration JSON file",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    demo_p = subparsers.add_parser(
        "demo",
        help="Run the full offline portfolio demo and publish the deal lifecycle trace",
    )
    demo_p.add_argument(
        "--output-dir",
        default=None,
        help="Directory for generated trace JSON, SQLite store, and demo report",
    )
    demo_p.set_defaults(func=_cmd_demo)

    smoke_p = subparsers.add_parser(
        "smoke-demo",
        help="Validate demo URL allowlist and optional external demo environment eligibility",
    )
    smoke_p.set_defaults(func=_cmd_smoke_demo)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
