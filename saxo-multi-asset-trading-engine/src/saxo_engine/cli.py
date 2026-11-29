"""Command-line interface for the Saxo Multi-Asset Trading Engine."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional

from saxo_engine.config import EngineConfig
from saxo_engine.engine import run_portfolio_demo


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="saxo-engine",
        description="Saxo Multi-Asset Trading Engine (SIM-only offline-first prototype)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo_cmd = sub.add_parser("demo", help="Run the deterministic offline equity/FX/ETF demo")
    demo_cmd.add_argument(
        "--config",
        type=Path,
        default=Path("configs/sim_config.json"),
        help="Path to SIM configuration JSON file",
    )
    demo_cmd.add_argument(
        "--output-dir",
        type=Path,
        default=Path("artifacts/demo"),
        help="Directory for generated portfolio reports, trace, and audit artifacts",
    )

    val_cmd = sub.add_parser("validate-config", help="Validate SIM-only configuration file")
    val_cmd.add_argument(
        "--config",
        type=Path,
        default=Path("configs/sim_config.json"),
        help="Path to SIM configuration JSON file",
    )

    serve_cmd = sub.add_parser("serve", help="Run optional FastAPI inspection service (requires .[api])")
    serve_cmd.add_argument("--config", type=str, default="configs/sim_config.json")
    serve_cmd.add_argument("--host", type=str, default="127.0.0.1")
    serve_cmd.add_argument("--port", type=int, default=8000)

    return parser


def _print_demo_summary(report: dict) -> None:
    meta = report["metadata"]
    stream = report["streaming_summary"]
    print("=" * 78)
    print("SAXO MULTI-ASSET TRADING ENGINE — OFFLINE SIM PORTFOLIO DEMO")
    print("=" * 78)
    print(
        f"Environment : {meta['environment']} ({meta['transport_mode']}) | "
        f"Config v{meta['config_version']} | Base CCY: {meta['base_currency']}"
    )
    print(
        f"Correlation : {meta['correlation_id']} | "
        f"OAuth Refreshes: {report['auth_lifecycle']['refresh_count']} | "
        f"Elapsed: {meta['runtime']['measured_elapsed_ms']} ms"
    )
    print("-" * 78)
    print("ACCOUNT BALANCES (GBP Base):")
    for acc in report["accounts"]:
        bal = acc["balances"]
        print(
            f"  {acc['account_key']:<20} ({acc['account_type']:<8} active={str(acc['active']):<5}) "
            f"Cash=£{bal['total_cash_base_ccy']:>10}  PosMV=£{bal['positions_market_value_base_ccy']:>9}  "
            f"Equity=£{bal['total_equity_base_ccy']:>10}  MarginAvail=£{bal['margin_available_base_ccy']:>10}"
        )
    print("-" * 78)
    print("MARKET BOOKS & STREAM RECOVERY:")
    print(
        f"  Active ContextId={stream['active_context_id']} | Resets={stream['reset_count']} | "
        f"Reconnects={stream['reconnect_count']} | Backoffs={stream['backoff_schedule_seconds']}s"
    )
    for b in report["market_books"]:
        tag = f"SYNTHETIC:{b['fixture_label']}" if b["is_synthetic"] else b["source"]
        print(
            f"  {b['instrument']:<14} [{tag:<36}] seq={b['last_sequence']:<3} "
            f"bid={b['best_bid']:<8} ask={b['best_ask']:<8} resets={b['reset_count']} deltas={b['delta_count']}"
        )
    print("-" * 78)
    print("RECONCILIATION & GUARDRAILS:")
    for rec in report["reconciliations"]:
        status = "CLEAN" if rec["is_clean"] else "DRIFT_DETECTED"
        print(
            f"  Reconcile {rec['account_key']:<20}: {status} "
            f"(orders={rec['orders_checked']}, positions={rec['positions_checked']}, "
            f"ambiguous_resolved={rec['ambiguous_orders_resolved']})"
        )
    for chk in report["guardrail_checks"]:
        print(f"  [{chk['outcome']}] {chk['scenario']}")
    print("-" * 78)
    print("ARTIFACTS WRITTEN:")
    for label, path in sorted(report["artifact_paths"].items()):
        print(f"  {label:<20}: {path}")
    print("=" * 78)


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "validate-config":
        cfg = EngineConfig.from_file(args.config)
        print(
            f"Config valid: env={cfg.environment}, mode={cfg.transport_mode}, "
            f"version={cfg.config_version}, enabled_assets={[a.value for a in cfg.sim_capabilities.enabled_asset_types]}"
        )
        return 0

    if args.command == "demo":
        report = run_portfolio_demo(args.config, args.output_dir)
        _print_demo_summary(report)
        return 0

    if args.command == "serve":
        try:
            import uvicorn  # type: ignore
        except ImportError as exc:
            print(
                "Error: uvicorn/fastapi not installed. Install with: pip install -e '.[api]'",
                file=sys.stderr,
            )
            raise SystemExit(1) from exc
        from saxo_engine.api import create_app

        app = create_app(args.config)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
