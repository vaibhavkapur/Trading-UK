"""Command-line interface for UK Equity Market Scanner."""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from pathlib import Path
from typing import List, Optional

from uk_equity_scanner.adapters.api import run_stdlib_http_server
from uk_equity_scanner.adapters.fixture_loader import (
    LocalFixtureRepository,
    load_alert_rules,
    load_config,
)
from uk_equity_scanner.adapters.sqlite_store import JsonlAuditLogger, SQLiteScannerStore
from uk_equity_scanner.application.scanner_service import EquityScannerService
from uk_equity_scanner.domain.models import format_utc_timestamp, parse_utc_timestamp
from uk_equity_scanner.fixtures_generator import (
    DEFAULT_CURRENT_AS_OF,
    DEFAULT_HISTORICAL_AS_OF,
    generate_all_fixtures,
)


def _resolve_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _build_service(
    project_root: Path,
    *,
    config_path: Optional[Path] = None,
    fixtures_dir: Optional[Path] = None,
    output_dir: Path,
) -> tuple:
    cfg_path = config_path or (project_root / "configs" / "scanner_config_v1.json")
    config = load_config(cfg_path)
    fx_dir = fixtures_dir or (project_root / config.fixtures_dir)
    rules = load_alert_rules(project_root / "configs" / "alert_rules.json")
    output_dir.mkdir(parents=True, exist_ok=True)
    repo = LocalFixtureRepository(fx_dir)
    store = SQLiteScannerStore(output_dir / "scanner_store.sqlite3")
    audit = JsonlAuditLogger(output_dir / "audit_trail.jsonl")
    service = EquityScannerService(repo, store, config, audit)
    return service, rules, fx_dir, config


def _format_money_m(val_str: Optional[str]) -> str:
    if not val_str:
        return "—"
    return f"£{float(val_str) / 1e6:7.2f}M"


def _format_pct(val: Optional[float]) -> str:
    if val is None:
        return "    —  "
    return f"{val * 100:+6.2f}%"


def cmd_demo(args: argparse.Namespace) -> int:
    start = time.perf_counter()
    project_root = _resolve_project_root()
    output_dir = Path(args.output_dir)
    for stale_file in ("scanner_store.sqlite3", "scanner_store.sqlite3-wal", "scanner_store.sqlite3-shm", "audit_trail.jsonl", "drill_store.sqlite3"):
        p = output_dir / stale_file
        if p.exists():
            p.unlink()
    service, rules, fx_dir, config = _build_service(
        project_root,
        config_path=Path(args.config) if args.config else None,
        fixtures_dir=Path(args.fixtures_dir) if args.fixtures_dir else None,
        output_dir=output_dir,
    )

    as_of = parse_utc_timestamp(args.as_of)
    hist_as_of = parse_utc_timestamp(DEFAULT_HISTORICAL_AS_OF)

    # 1. Portfolio Demo Screen: Filter synthetic UK equity universe by liquidity and momentum
    demo_dsl = "adv_value_gbp_20d >= 5000000 AND momentum_20d >= 0.04"
    result = service.screen(
        as_of=as_of,
        dsl=demo_dsl,
        sort_by="momentum_20d",
        sort_dir="desc",
        persist_snapshot=True,
        correlation_id="DEMO-CURRENT-SCREEN-01",
    )

    # Full fresh universe screen for dashboard & GBP vs GBX visibility
    full_result = service.screen(
        as_of=as_of,
        dsl="",
        sort_by="adv_value_gbp_20d",
        sort_dir="desc",
        persist_snapshot=True,
        correlation_id="DEMO-FULL-UNIVERSE-02",
    )

    # 2. Alert scan + immediate replay to demonstrate duplicate suppression
    alert_first = service.run_alert_scan(rules, as_of=as_of, correlation_id="DEMO-ALERTS-01")
    alert_second = service.run_alert_scan(rules, as_of=as_of, correlation_id="DEMO-ALERTS-REPLAY-02")

    # 3. Reproducible historical screen (2026-01-10) — verifies FY2025 filings published Feb 18 are invisible
    hist_a = service.screen(
        as_of=hist_as_of,
        dsl="adv_value_gbp_20d >= 5000000",
        sort_by="market_cap_gbp",
        sort_dir="desc",
        persist_snapshot=True,
        correlation_id="DEMO-HIST-REPLAY-A",
    )
    hist_b = service.screen(
        as_of=hist_as_of,
        dsl="adv_value_gbp_20d >= 5000000",
        sort_by="market_cap_gbp",
        sort_dir="desc",
        persist_snapshot=False,
        correlation_id="DEMO-HIST-REPLAY-B",
    )

    # 4. Failure / recovery drill (degraded feed -> safe exclusion -> recovery) on isolated drill store
    drill_service = EquityScannerService(
        repository=service.repository,
        store=SQLiteScannerStore(output_dir / "drill_store.sqlite3"),
        config=config,
        audit_logger=service.audit_logger,
    )
    drill = drill_service.run_failure_recovery_drill(
        fixtures_dir=fx_dir,
        rules=rules,
        as_of=as_of,
        dsl=demo_dsl,
    )

    # 5. Export CSV, JSON, and interactive HTML dashboard
    exported = service.export_snapshot_artifacts(result, output_dir, stem="liquidity_momentum_screen")
    full_exported = service.export_snapshot_artifacts(full_result, output_dir, stem="full_universe")
    (output_dir / "failure_recovery_report.json").write_text(
        json.dumps(drill, indent=2) + "\n", encoding="utf-8"
    )

    elapsed_ms = (time.perf_counter() - start) * 1000.0

    print("=" * 84)
    print("UK EQUITY MARKET SCANNER — OFFLINE PORTFOLIO DEMO")
    print("=" * 84)
    print(f"Mode           : {config.mode} (zero network, zero secrets)")
    print(f"Config Version : {config.config_version} | Data Licence: {config.default_licence}")
    print(
        f"Environment    : Python {platform.python_version()} ({platform.system()} {platform.machine()}) "
        f"| Elapsed: {elapsed_ms:.2f} ms"
    )
    print(f"As-Of (UTC)    : {format_utc_timestamp(as_of)}")
    print("-" * 84)
    print(f"[1] Liquidity & Momentum Screen: `{demo_dsl}`")
    print(
        f"    Active: {result.universe_active_count} | Fresh Eligible: {result.fresh_eligible_count} | "
        f"Matched: {result.matched_count} | Stale Excluded: {result.excluded_stale_count} | "
        f"Future Filings Blocked: {result.future_filings_blocked_count}"
    )
    print(
        f"    {'Ticker':<8} {'MIC':<5} {'Ccy':<4} {'Native Px':>10} {'GBP Px':>10} "
        f"{'20d ADV':>10} {'20d Mom':>8} {'Age(s)':>7} {'Source / PIT Filing'}"
    )
    for item in result.results:
        i, m, l = item.instrument, item.metrics, item.lineage
        print(
            f"    {i.ticker:<8} {i.mic:<5} {i.exchange_currency:<4} "
            f"{str(m.price_native):>10} £{str(m.price_gbp):>9} "
            f"{_format_money_m(str(m.adv_value_gbp_20d) if m.adv_value_gbp_20d else None):>10} "
            f"{_format_pct(m.momentum_20d):>8} {int(l.quote_age_seconds or 0):>6}s "
            f"{l.price_source} | {l.fundamental_filing_id or l.fundamental_status}"
        )

    print("-" * 84)
    print("[2] GBX vs GBP Normalization Check (Selected Instruments)")
    for ticker in ("AZN.L", "SHEL.L", "ISF.L", "SMIT.L"):
        match = next((r for r in full_result.results if r.instrument.ticker == ticker), None)
        if match:
            mcap_b = float(match.metrics.market_cap_gbp) / 1e9 if match.metrics.market_cap_gbp else 0.0
            print(
                f"    {match.instrument.ticker:<8} quoted={match.instrument.exchange_currency:<3} "
                f"native={str(match.metrics.price_native):>9} -> GBP=£{str(match.metrics.price_gbp):<9} "
                f"| shares={match.metrics.shares_outstanding:>13,} | mkt_cap=£{mcap_b:>6.2f}B"
            )

    print("-" * 84)
    print("[3] Stale / Inactive Exclusions & PIT Future Filing Guard")
    for exc in result.excluded:
        print(f"    EXCLUDED {exc.ticker:<8} ({exc.isin}) | {exc.reason}")
    print(
        f"    Historical Replay ({DEFAULT_HISTORICAL_AS_OF}): matched={hist_a.matched_count} | "
        f"future_filings_blocked={hist_a.future_filings_blocked_count} | "
        f"deterministic_digest_match={hist_a.result_digest == hist_b.result_digest}"
    )

    print("-" * 84)
    print("[4] Duplicate-Resistant Alert Engine")
    print(
        f"    First scan : emitted={len(alert_first.emitted_alerts)} | "
        f"suppressed={alert_first.suppressed_duplicates}"
    )
    print(
        f"    Replay scan: emitted={len(alert_second.emitted_alerts)} | "
        f"suppressed={alert_second.suppressed_duplicates}"
    )

    print("-" * 84)
    print("[5] Failure / Recovery Drill (Degraded Vendor Feed -> Safe Exclusion -> Recovery)")
    dp = drill["degraded_phase"]
    rp = drill["recovered_phase"]
    print(
        f"    Degraded feed : fresh={dp['fresh_eligible']} | stale_excluded={dp['excluded_stale']} | "
        f"invalid_excluded={dp['excluded_invalid']} | matched={dp['matched']}"
    )
    print(
        f"    Recovered feed: fresh={rp['fresh_eligible']} | stale_excluded={rp['excluded_stale']} | "
        f"invalid_excluded={rp['excluded_invalid']} | restored_delta=+{rp['restored_eligible_delta']}"
    )

    print("-" * 84)
    print("[6] Generated Artifacts")
    print(f"    Screen CSV       : {exported['csv']}")
    print(f"    Screen Dashboard : {exported['dashboard_html']}")
    print(f"    Full Dashboard   : {full_exported['dashboard_html']}")
    print(f"    SQLite Store     : {output_dir / 'scanner_store.sqlite3'}")
    print(f"    Audit Trail      : {output_dir / 'audit_trail.jsonl'}")
    print("=" * 84)
    return 0


def cmd_screen(args: argparse.Namespace) -> int:
    project_root = _resolve_project_root()
    output_dir = Path(args.output_dir)
    service, _, _, _ = _build_service(project_root, output_dir=output_dir)
    as_of = parse_utc_timestamp(args.as_of)
    result = service.screen(
        as_of=as_of,
        dsl=args.dsl,
        sort_by=args.sort_by,
        sort_dir=args.sort_dir,
        limit=args.limit,
        persist_snapshot=True,
    )
    if args.csv_out:
        from uk_equity_scanner.adapters.csv_export import export_screening_csv

        export_screening_csv(result, Path(args.csv_out))
    print(json.dumps(result.to_dict(), indent=2))
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    project_root = _resolve_project_root()
    output_dir = Path(args.output_dir)
    service, rules, _, _ = _build_service(project_root, output_dir=output_dir)
    run_stdlib_http_server(service, rules, host=args.host, port=args.port)
    return 0


def cmd_generate_fixtures(args: argparse.Namespace) -> int:
    summary = generate_all_fixtures(Path(args.output_dir), seed=args.seed)
    print(json.dumps(summary, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uk-equity-scanner",
        description="Offline-first UK equity screening and alert platform.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Run the full offline portfolio demonstration.")
    p_demo.add_argument("--as-of", default=DEFAULT_CURRENT_AS_OF, help="UTC ISO-8601 as-of timestamp.")
    p_demo.add_argument("--config", default=None, help="Optional config JSON path.")
    p_demo.add_argument("--fixtures-dir", default=None, help="Optional fixtures directory.")
    p_demo.add_argument("--output-dir", default="artifacts/demo", help="Output artifacts directory.")
    p_demo.set_defaults(func=cmd_demo)

    p_screen = sub.add_parser("screen", help="Run a custom DSL screen against local fixtures.")
    p_screen.add_argument("--dsl", default="", help="Screening DSL expression.")
    p_screen.add_argument("--as-of", default=DEFAULT_CURRENT_AS_OF, help="UTC ISO-8601 as-of timestamp.")
    p_screen.add_argument("--sort-by", default="adv_value_gbp_20d", help="Sort field.")
    p_screen.add_argument("--sort-dir", default="desc", choices=["asc", "desc"])
    p_screen.add_argument("--limit", type=int, default=None)
    p_screen.add_argument("--csv-out", default=None, help="Optional path to write CSV export.")
    p_screen.add_argument("--output-dir", default="artifacts/cli", help="Store/audit directory.")
    p_screen.set_defaults(func=cmd_screen)

    p_serve = sub.add_parser("serve", help="Run local zero-dependency dashboard & API server.")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument("--output-dir", default="artifacts/server")
    p_serve.set_defaults(func=cmd_serve)

    p_gen = sub.add_parser("generate-fixtures", help="Regenerate synthetic LSE fixtures.")
    p_gen.add_argument("--output-dir", default="fixtures")
    p_gen.add_argument("--seed", type=int, default=20260310)
    p_gen.set_defaults(func=cmd_generate_fixtures)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
