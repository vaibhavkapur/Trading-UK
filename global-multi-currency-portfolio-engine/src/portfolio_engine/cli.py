"""Command-line entry point for the offline multi-currency portfolio demo and audit export."""

from __future__ import annotations

import argparse
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import List, Optional, Sequence

from portfolio_engine.config import EngineConfig
from portfolio_engine.engine import AttributionReport, NavSnapshot, PortfolioEngine
from portfolio_engine.errors import MissingFxRateError
from portfolio_engine.fixtures_loader import build_engine_from_fixtures
from portfolio_engine.fx import FxRateGraph, FxRateQuote
from portfolio_engine.models import DepositEvent
from portfolio_engine.money import format_utc, parse_utc_timestamp
from portfolio_engine.reconciliation import run_daily_reconciliation
from portfolio_engine.reporting import export_audit_bundle
from portfolio_engine.storage import SQLiteLedgerStore

DEMO_VALUATION_DATES: Sequence[str] = (
    "2026-01-05T17:00:00Z",
    "2026-01-06T17:00:00Z",
    "2026-01-07T17:00:00Z",
    "2026-01-08T17:00:00Z",
    "2026-01-09T17:00:00Z",
)


def _default_project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def run_demo(
    fixtures_dir: Path,
    config_path: Optional[Path],
    output_dir: Path,
    cost_basis_method: Optional[str] = None,
) -> int:
    """Replay multi-currency fixtures, run daily EOD valuation/reconciliation, and export audit pack."""
    t0 = time.perf_counter()

    cfg = EngineConfig.from_json_file(config_path) if config_path and config_path.exists() else EngineConfig()
    if cost_basis_method:
        cfg_dict = cfg.to_dict()
        cfg_dict["cost_basis_method"] = cost_basis_method
        cfg = EngineConfig.from_dict(cfg_dict)

    engine, loaded = build_engine_from_fixtures(fixtures_dir, config=cfg)

    # Persist into a local SQLite audit database inside output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    db_path = output_dir / "portfolio_audit.sqlite"
    if db_path.exists():
        db_path.unlink()
    store = SQLiteLedgerStore(db_path)

    for evt in engine.events:
        evt_entries = [e for e in engine.ledger.entries if e.event_id == evt.event_id]
        store.save_event_and_entries(evt, evt_entries)

    snapshots: List[NavSnapshot] = []
    daily_attributions: List[AttributionReport] = []
    prev_dt = None

    for iso_ts in DEMO_VALUATION_DATES:
        dt = parse_utc_timestamp(iso_ts)
        snap = engine.value_portfolio(dt)
        store.save_nav_snapshot(snap)
        snapshots.append(snap)
        daily_attributions.append(engine.attribute_pnl(prev_dt, dt))
        prev_dt = dt

    final_dt = parse_utc_timestamp(DEMO_VALUATION_DATES[-1])
    cumulative_attr = engine.attribute_pnl(None, final_dt)
    recon, final_snap, _ = run_daily_reconciliation(
        engine=engine,
        as_of=final_dt,
        previous_as_of=parse_utc_timestamp(DEMO_VALUATION_DATES[-2]),
        custodian=loaded.custodian,
    )

    # Demonstrate FIFO vs AVERAGE_COST comparison on the same event log
    alt_method = "AVERAGE_COST" if cfg.cost_basis_method == "FIFO" else "FIFO"
    alt_cfg_dict = cfg.to_dict()
    alt_cfg_dict["cost_basis_method"] = alt_method
    alt_engine, _ = build_engine_from_fixtures(fixtures_dir, config=EngineConfig.from_dict(alt_cfg_dict))
    alt_snap = alt_engine.value_portfolio(final_dt)

    # Demonstrate fail-closed missing FX rate block + recovery
    fail_engine = PortfolioEngine(
        config=cfg,
        fx_graph=FxRateGraph(max_staleness_hours=cfg.max_fx_staleness_hours),
    )
    fail_engine.apply_event(
        DepositEvent(
            event_id="FAIL-DEMO-JPY-001",
            timestamp=parse_utc_timestamp("2026-01-09T10:00:00Z"),
            currency="JPY",
            amount=Decimal("1000000"),
            description="JPY deposit without FX quote",
        )
    )
    blocked_message = ""
    try:
        fail_engine.value_portfolio(final_dt)
    except MissingFxRateError as exc:
        blocked_message = str(exc)

    fail_engine.fx_graph.add_quote(
        FxRateQuote(
            base_ccy="GBP",
            quote_ccy="JPY",
            rate=Decimal("195.00"),
            as_of=parse_utc_timestamp("2026-01-09T17:00:00Z"),
            source="BOE_SYNTHETIC_FX",
        )
    )
    recovered_snap = fail_engine.value_portfolio(final_dt)

    db_counts = store.count_records()
    store.close()

    exported = export_audit_bundle(
        output_dir=output_dir,
        engine=engine,
        snapshots=snapshots,
        daily_attributions=daily_attributions,
        cumulative_attribution=cumulative_attr,
        reconciliation=recon,
        extra_metadata={
            "fixture_metadata": loaded.metadata,
            "sqlite_counts": db_counts,
        },
    )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # Print structured human-readable terminal report
    print("=" * 78)
    print(f"GLOBAL MULTI-CURRENCY PORTFOLIO ENGINE — OFFLINE DEMO ({cfg.base_currency} BASE)")
    print("=" * 78)
    print(
        f"Portfolio: {cfg.portfolio_id} | Config: v{cfg.config_version} | "
        f"Method: {cfg.cost_basis_method} | Events: {len(engine.events)} | "
        f"Entries: {len(engine.ledger.entries)}"
    )
    print("-" * 78)
    print("DAILY EOD NAV & ATTRIBUTION BRIDGE (GBP)")
    print(f"{'Date (UTC)':<12} {'NAV (GBP)':>12} {'Delta NAV':>11} {'Flows':>11} {'Local Ret':>11} {'FX Effect':>11} {'Resid':>8}")
    for snap, attr in zip(snapshots, daily_attributions):
        print(
            f"{format_utc(snap.as_of)[:10]:<12} "
            f"{snap.nav_base:>12,.2f} "
            f"{attr.nav_change_base:>+11,.2f} "
            f"{attr.external_flows_base:>+11,.2f} "
            f"{attr.total_local_return_base:>+11,.2f} "
            f"{attr.total_fx_effect_base:>+11,.2f} "
            f"{attr.residual_base:>+8,.2f}"
        )

    print("-" * 78)
    print(f"FINAL EOD CURRENCY BREAKDOWN ({format_utc(final_snap.as_of)})")
    print(f"{'CCY':<5} {'Settled Cash':>14} {'Pending':>12} {'Pos MV (Loc)':>14} {'FX->GBP':>11} {'Net GBP':>13}")
    for ccy, cv in sorted(final_snap.currencies.items()):
        print(
            f"{ccy:<5} "
            f"{cv.settled_cash_local:>14,.2f} "
            f"{cv.pending_settlement_local:>12,.2f} "
            f"{cv.positions_market_value_local:>14,.2f} "
            f"{cv.fx_rate_to_base:>11.6f} "
            f"{cv.net_assets_base:>13,.2f}"
        )

    print("-" * 78)
    print("OPEN POSITIONS (MARK-TO-MARKET)")
    print(f"{'Instrument':<10} {'CCY':<4} {'Qty':>7} {'Avg Cost':>10} {'Price':>9} {'Unreal (Loc)':>14} {'MV (GBP)':>13}")
    for p in final_snap.positions:
        print(
            f"{p.instrument_id:<10} {p.currency:<4} {str(p.quantity):>7} "
            f"{p.average_unit_cost:>10.4f} {p.market_price:>9.2f} "
            f"{p.unrealised_pnl_local:>+14,.2f} {p.market_value_base:>13,.2f}"
        )

    print("-" * 78)
    print("CUMULATIVE INCEPTION-TO-DATE P&L ATTRIBUTION (GBP)")
    print(f"  External Net Flows:             {cumulative_attr.external_flows_base:>+12,.2f}")
    print(f"  Local Realised Trading P&L:     {cumulative_attr.local_realised_pnl_base:>+12,.2f}")
    print(f"  Local Unrealised P&L:           {cumulative_attr.local_unrealised_pnl_base:>+12,.2f}")
    print(f"  Local Dividend Income (Gross):  {cumulative_attr.local_dividend_income_base:>+12,.2f}")
    print(f"  Local Fees & Stamp Duty:        {cumulative_attr.local_fees_base:>+12,.2f}")
    print(f"  Local Withholding Tax:          {cumulative_attr.local_withholding_tax_base:>+12,.2f}")
    print(f"  FX Opening/Flow Translation:    {cumulative_attr.fx_opening_position_translation_base + cumulative_attr.fx_opening_cash_translation_base + cumulative_attr.fx_flow_translation_base:>+12,.2f}")
    print(f"  FX Conversion Execution Spread: {cumulative_attr.fx_conversion_spread_base:>+12,.2f}")
    print(f"  FX x Local Return Interaction:  {cumulative_attr.fx_return_interaction_base:>+12,.2f}")
    print(f"  ---------------------------------------------")
    print(f"  Explained Closing NAV:          {cumulative_attr.explained_change_base:>12,.2f}")
    print(f"  Reported Closing NAV:           {cumulative_attr.closing_nav_base:>12,.2f}")
    print(f"  Residual (within tol):          {cumulative_attr.residual_base:>+12,.2f} ({cumulative_attr.within_tolerance})")

    print("-" * 78)
    print(f"COST BASIS COMPARISON ({cfg.cost_basis_method} vs {alt_method})")
    usd_main = final_snap.currencies["USD"]
    usd_alt = alt_snap.currencies["USD"]
    print(
        f"  {cfg.cost_basis_method:<13}: USD Realised={usd_main.realised_pnl_local:+,.2f} | "
        f"USD Unrealised={usd_main.unrealised_pnl_local:+,.2f} | Total NAV={final_snap.nav_base:,.2f} GBP"
    )
    print(
        f"  {alt_method:<13}: USD Realised={usd_alt.realised_pnl_local:+,.2f} | "
        f"USD Unrealised={usd_alt.unrealised_pnl_local:+,.2f} | Total NAV={alt_snap.nav_base:,.2f} GBP"
    )

    print("-" * 78)
    print("DAILY RECONCILIATION CONTROLS")
    for chk in recon.checks:
        tag = "PASS" if chk.passed else "FAIL"
        print(f"  [{tag}] {chk.check_name}: {chk.details}")

    print("-" * 78)
    print("FAILURE / RECOVERY DRILL (MISSING AS-OF FX RATE)")
    print(f"  1) Blocked:   {blocked_message}")
    print(f"  2) Recovered: JPY 1,000,000 @ GBP/JPY 195.00 -> NAV = {recovered_snap.nav_base:,.2f} GBP")

    print("-" * 78)
    print(f"AUDIT ARTIFACTS WRITTEN TO: {output_dir}")
    print(f"  SQLite DB: {db_path} ({db_counts})")
    for name, path in sorted(exported.items()):
        print(f"  - {name}: {path.name}")
    print(f"Elapsed: {elapsed_ms:.2f} ms | Overall Reconciliation: {'PASSED' if recon.passed else 'FAILED'}")
    print("=" * 78)

    return 0 if recon.passed else 1


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="portfolio-engine",
        description="Global Multi-Currency Portfolio Engine (offline simulation prototype)",
    )
    sub = parser.add_subparsers(dest="command")

    demo_cmd = sub.add_parser("demo", help="Run the 5-day multi-currency replay and reconciliation demo")
    root = _default_project_root()
    demo_cmd.add_argument("--fixtures-dir", type=Path, default=root / "fixtures")
    demo_cmd.add_argument("--config", type=Path, default=root / "configs" / "default.json")
    demo_cmd.add_argument("--output-dir", type=Path, default=root / "artifacts" / "demo")
    demo_cmd.add_argument("--cost-basis", choices=["FIFO", "AVERAGE_COST"], default=None)

    args = parser.parse_args(argv)
    if args.command == "demo" or args.command is None:
        fixtures_dir = getattr(args, "fixtures_dir", root / "fixtures")
        config = getattr(args, "config", root / "configs" / "default.json")
        output_dir = getattr(args, "output_dir", root / "artifacts" / "demo")
        cost_basis = getattr(args, "cost_basis", None)
        return run_demo(fixtures_dir, config, output_dir, cost_basis)

    parser.print_help()
    return 1


if __name__ == "__main__":
    sys.exit(main())
