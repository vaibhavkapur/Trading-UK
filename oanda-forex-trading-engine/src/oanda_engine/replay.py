"""Reproducible offline portfolio demonstration and disconnect/recovery replay."""

from __future__ import annotations

import json
import platform
import time
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from oanda_engine.config import EngineConfig
from oanda_engine.engine import OandaTradingEngine
from oanda_engine.models import OrderIntent
from oanda_engine.transport import FixtureTransport
from oanda_engine.types import format_rfc3339, parse_rfc3339


async def run_portfolio_demo(
    *,
    config_path: Optional[Path] = None,
    base_dir: Optional[Path] = None,
    write_report_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Execute the end-to-end offline portfolio demo and disconnect/recovery replay.

    Demonstrates:
      1. Practice-only fixture bootstrap & instrument precision discovery (GBP_USD, EUR_GBP, USD_JPY, etc.)
      2. Pricing & transaction HTTP NDJSON stream ingestion with duplicate transaction-ID deduplication
      3. Initial GBP_USD +25,000 long fill and GBP-base exposure reporting
      4. Mid-session stream disconnect blocking new order attempts
      5. Outage window: missed Wednesday 3x DAILY_FINANCING + -10,000 partial close
      6. lastTransactionID catch-up and account snapshot reconciliation
      7. Stale quote rejection vs fresh post-recovery quote validation
      8. Closing GBP_USD -15,000 market order and full GBP-base P&L attribution
    """
    t0 = time.perf_counter()
    resolved_base = (base_dir or Path(__file__).resolve().parents[2]).resolve()
    cfg_path = config_path or (resolved_base / "configs" / "default_practice.json")
    config = EngineConfig.load(cfg_path, base_dir=resolved_base)

    replay_path = config.fixtures_dir / "disconnect_recovery_replay.json"
    with replay_path.open("r", encoding="utf-8") as fh:
        scenario = json.load(fh)

    transport = FixtureTransport(config)
    engine = OandaTradingEngine(config, transport=transport)

    t_init = parse_rfc3339(scenario["initial_time"])
    t_disc = parse_rfc3339(scenario["disconnect_time"])
    t_rec = parse_rfc3339(scenario["recovery_time"])
    t_post = parse_rfc3339(scenario["post_recovery_trade_time"])

    # Step 1: Bootstrap account snapshot & discover instruments
    snapshot = await engine.bootstrap(now=t_init, correlation_id="demo-boot-001")
    gbpusd = engine.catalog.get("GBP_USD")
    usdjpy = engine.catalog.get("USD_JPY")

    # Step 2: Ingest initial pricing and transaction streams (includes duplicate tx #102)
    px_stats = await engine.consume_pricing_stream(
        ["GBP_USD", "EUR_GBP", "EUR_USD", "USD_JPY", "GBP_JPY"],
        max_events=6,
        now=t_init,
        correlation_id="demo-px-001",
    )
    tx_stats = await engine.consume_transaction_stream(
        now=t_init,
        correlation_id="demo-tx-001",
    )

    # Check initial exposure & estimated Wednesday rollover financing on +25,000 GBP_USD
    initial_exposure = engine.exposure_report(now=t_init)
    estimated_wed_financing = engine.estimate_daily_financing(now=t_disc)

    # Step 3: Simulate stream disconnect and verify new orders are blocked
    engine.simulate_disconnect(
        stream_name="all",
        reason="Simulated TCP reset on OANDA v20 HTTP stream",
        now=t_disc,
        correlation_id="demo-disc-001",
    )
    blocked_during_outage = await engine.submit_order(
        OrderIntent(
            instrument="GBP_USD",
            units=Decimal("-5000"),
            correlation_id="demo-ord-blocked-outage",
            client_order_id="demo-blocked-outage-001",
        ),
        now=t_disc,
        reconcile_before_retry=False,
    )

    # Step 4: Broker processes missed financing (tx 103) and partial close (tx 104/105) during outage
    for missed_tx in scenario["missed_transactions_during_outage"]:
        transport.sync_broker_book_from_transaction(missed_tx)

    # Step 5: Reconcile via lastTransactionID catch-up + account snapshot
    reconciliation = await engine.reconcile_and_recover(now=t_rec, correlation_id="demo-rec-001")

    # Step 6: Verify stale pre-recovery quote still blocks order execution
    engine.ingest_quote(scenario["stale_quote_before_fresh_tick"])
    blocked_stale_quote = await engine.submit_order(
        OrderIntent(
            instrument="GBP_USD",
            units=Decimal("-15000"),
            correlation_id="demo-ord-blocked-stale",
            client_order_id="demo-gbpusd-final-close-003",
        ),
        now=t_rec,
        reconcile_before_retry=False,
    )

    # Step 7: Ingest fresh post-recovery quotes and capture mid-session exposure (15,000 GBP_USD open)
    for fresh_q in scenario["fresh_quotes_after_recovery"]:
        transport.publish_quote(fresh_q)
        engine.ingest_quote(fresh_q)

    post_recovery_exposure = engine.exposure_report(now=t_post)

    # Step 8: Submit closing market order (-15,000 GBP_USD) + verify retry deduplication
    close_result = await engine.submit_order(
        OrderIntent(
            instrument="GBP_USD",
            units=Decimal("-15000"),
            correlation_id="demo-ord-close-003",
            client_order_id="demo-gbpusd-final-close-003",
            comment="Close remaining GBP/USD long after recovery",
        ),
        now=t_post,
    )
    retry_dedup_result = await engine.submit_order(
        OrderIntent(
            instrument="GBP_USD",
            units=Decimal("-15000"),
            correlation_id="demo-ord-close-003-retry",
            client_order_id="demo-gbpusd-final-close-003",
        ),
        now=t_post,
    )

    final_exposure = engine.exposure_report(now=t_post)
    final_pnl = engine.pnl_attribution(now=t_post)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    report: dict[str, Any] = {
        "scenario": scenario["scenario"],
        "config": config.safe_summary(),
        "environment_measured": {
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "elapsed_ms": elapsed_ms,
        },
        "instrument_metadata": {
            "GBP_USD": {
                "pip_location": gbpusd.pip_location,
                "pip_size": str(gbpusd.pip_size),
                "display_precision": gbpusd.display_precision,
                "margin_rate": str(gbpusd.margin_rate),
                "spread_pips_initial": str(engine.catalog.spread_in_pips(engine.streams.get_quote("GBP_USD"))),
            },
            "USD_JPY": {
                "pip_location": usdjpy.pip_location,
                "pip_size": str(usdjpy.pip_size),
                "display_precision": usdjpy.display_precision,
                "margin_rate": str(usdjpy.margin_rate),
            },
        },
        "bootstrap": {
            "initial_balance_gbp": str(snapshot.balance),
            "initial_last_transaction_id": snapshot.last_transaction_id,
            "discovered_instruments": [i.name for i in engine.catalog.list_instruments()],
        },
        "initial_streams": {
            "pricing": px_stats,
            "transactions": tx_stats,
        },
        "initial_gbpusd_exposure": {
            "as_of": format_rfc3339(initial_exposure.as_of),
            "gbpusd_net_units": str(initial_exposure.by_instrument["GBP_USD"].net_units),
            "gbpusd_gross_notional_gbp": str(initial_exposure.by_instrument["GBP_USD"].gross_notional_home),
            "margin_used_gbp": str(initial_exposure.margin_used),
            "margin_utilization_pct": str(initial_exposure.margin_utilization_pct),
            "currency_exposures": {k: str(v) for k, v in initial_exposure.currency_exposures.items()},
            "currency_exposures_gbp": {
                k: str(v) for k, v in initial_exposure.currency_exposures_home.items()
            },
            "estimated_wednesday_3x_financing_gbp": {
                k: str(v) for k, v in estimated_wed_financing.items()
            },
        },
        "disconnect_and_recovery": {
            "blocked_during_outage": {
                "status": blocked_during_outage.status.value,
                "rejection_code": blocked_during_outage.rejection_code,
                "rejection_reason": blocked_during_outage.rejection_reason,
            },
            "reconciliation": {
                "in_sync": reconciliation.in_sync,
                "previous_transaction_id": reconciliation.previous_transaction_id,
                "new_transaction_id": reconciliation.new_transaction_id,
                "fetched_count": reconciliation.fetched_count,
                "applied_count": reconciliation.applied_count,
                "duplicate_count": reconciliation.duplicate_count,
                "snapshot_balance_gbp": str(reconciliation.snapshot_balance),
                "ledger_balance_gbp": str(reconciliation.ledger_balance),
                "balance_diff_gbp": str(reconciliation.balance_diff),
            },
            "blocked_stale_quote": {
                "status": blocked_stale_quote.status.value,
                "rejection_code": blocked_stale_quote.rejection_code,
                "rejection_reason": blocked_stale_quote.rejection_reason,
            },
            "post_recovery_open_exposure": {
                "gbpusd_net_units": str(post_recovery_exposure.by_instrument["GBP_USD"].net_units),
                "gbpusd_gross_notional_gbp": str(
                    post_recovery_exposure.by_instrument["GBP_USD"].gross_notional_home
                ),
                "unrealised_pnl_gbp": str(
                    post_recovery_exposure.by_instrument["GBP_USD"].unrealised_pl_home
                ),
                "margin_used_gbp": str(post_recovery_exposure.margin_used),
            },
        },
        "final_execution": {
            "close_order": {
                "status": close_result.status.value,
                "transaction_id": close_result.transaction_id,
                "filled_units": str(close_result.filled_units),
                "fill_price": str(close_result.fill_price),
                "realised_pl_gbp": str(close_result.realised_pl_home),
            },
            "ambiguous_retry_check": {
                "status": retry_dedup_result.status.value,
                "reconciled_existing": retry_dedup_result.reconciled_existing,
                "transaction_id": retry_dedup_result.transaction_id,
            },
        },
        "final_portfolio": {
            "balance_gbp": str(final_exposure.balance),
            "nav_gbp": str(final_exposure.nav),
            "open_gbpusd_units": str(final_exposure.by_instrument["GBP_USD"].net_units),
            "margin_used_gbp": str(final_exposure.margin_used),
            "pnl_attribution_gbp": {
                "realised_trade_pnl": str(final_pnl.realised_trade_pnl),
                "unrealised_pnl": str(final_pnl.unrealised_pnl),
                "financing_pnl": str(final_pnl.financing_pnl),
                "commission": str(final_pnl.commission),
                "net_total_pnl": str(final_pnl.net_total_pnl),
            },
            "audit_event_count": len(engine.audit.list_records()),
        },
    }

    if write_report_path is not None:
        write_report_path.parent.mkdir(parents=True, exist_ok=True)
        with write_report_path.open("w", encoding="utf-8") as fh:
            json.dump(report, fh, indent=2)

    return report


def format_demo_summary(report: dict[str, Any]) -> str:
    """Render a concise terminal summary of the offline portfolio demonstration."""
    lines = [
        "=== OANDA Forex Trading Engine (Practice / Offline Fixture Demo) ===",
        f"Account: {report['config']['account_id']} | Mode: {report['config']['account_mode']} | Home: {report['config']['home_currency']} | Transport: {report['config']['transport']}",
        f"Discovered Instruments ({len(report['bootstrap']['discovered_instruments'])}): {', '.join(report['bootstrap']['discovered_instruments'])}",
        (
            f"Pip Metadata: GBP_USD pipLocation={report['instrument_metadata']['GBP_USD']['pip_location']} "
            f"(pip={report['instrument_metadata']['GBP_USD']['pip_size']}), "
            f"USD_JPY pipLocation={report['instrument_metadata']['USD_JPY']['pip_location']} "
            f"(pip={report['instrument_metadata']['USD_JPY']['pip_size']})"
        ),
        "",
        "[1] Initial Stream & Duplicate Protection",
        (
            f"    Pricing stream: {report['initial_streams']['pricing']['prices']} quotes, "
            f"{report['initial_streams']['pricing']['heartbeats']} heartbeat(s)"
        ),
        (
            f"    Transaction stream: {report['initial_streams']['transactions']['applied']} applied, "
            f"{report['initial_streams']['transactions']['duplicates']} duplicate(s) ignored"
        ),
        (
            f"    GBP/USD position: +{report['initial_gbpusd_exposure']['gbpusd_net_units']} units | "
            f"Exposure: £{report['initial_gbpusd_exposure']['gbpusd_gross_notional_gbp']} | "
            f"Margin used: £{report['initial_gbpusd_exposure']['margin_used_gbp']} "
            f"({report['initial_gbpusd_exposure']['margin_utilization_pct']}%)"
        ),
        (
            f"    Currency legs: {report['initial_gbpusd_exposure']['currency_exposures']} | "
            f"Est. Wed 3x financing: £{report['initial_gbpusd_exposure']['estimated_wednesday_3x_financing_gbp'].get('GBP_USD', '0.0000')}"
        ),
        "",
        "[2] Stream Disconnect & Recovery Replay",
        (
            f"    Order during outage: {report['disconnect_and_recovery']['blocked_during_outage']['status']} "
            f"[{report['disconnect_and_recovery']['blocked_during_outage']['rejection_code']}]"
        ),
        (
            f"    lastTransactionID catch-up: {report['disconnect_and_recovery']['reconciliation']['previous_transaction_id']} -> "
            f"{report['disconnect_and_recovery']['reconciliation']['new_transaction_id']} "
            f"(applied={report['disconnect_and_recovery']['reconciliation']['applied_count']}, "
            f"in_sync={report['disconnect_and_recovery']['reconciliation']['in_sync']}, "
            f"balance=£{report['disconnect_and_recovery']['reconciliation']['ledger_balance_gbp']})"
        ),
        (
            f"    Order with stale pre-recovery quote: {report['disconnect_and_recovery']['blocked_stale_quote']['status']} "
            f"[{report['disconnect_and_recovery']['blocked_stale_quote']['rejection_code']}]"
        ),
        (
            f"    Post-recovery open exposure: +{report['disconnect_and_recovery']['post_recovery_open_exposure']['gbpusd_net_units']} GBP_USD "
            f"(£{report['disconnect_and_recovery']['post_recovery_open_exposure']['gbpusd_gross_notional_gbp']}), "
            f"Unrealised P&L: £{report['disconnect_and_recovery']['post_recovery_open_exposure']['unrealised_pnl_gbp']}"
        ),
        "",
        "[3] Post-Recovery Closing Fill & Final GBP P&L Attribution",
        (
            f"    Close fill: tx #{report['final_execution']['close_order']['transaction_id']} | "
            f"units={report['final_execution']['close_order']['filled_units']} @ {report['final_execution']['close_order']['fill_price']} | "
            f"realised=£{report['final_execution']['close_order']['realised_pl_gbp']}"
        ),
        (
            f"    Retry deduplication: {report['final_execution']['ambiguous_retry_check']['status']} "
            f"(reconciled_existing={report['final_execution']['ambiguous_retry_check']['reconciled_existing']}, "
            f"tx #{report['final_execution']['ambiguous_retry_check']['transaction_id']})"
        ),
        (
            f"    Final Balance/NAV: £{report['final_portfolio']['balance_gbp']} / £{report['final_portfolio']['nav_gbp']} | "
            f"Open GBP_USD: {report['final_portfolio']['open_gbpusd_units']} units"
        ),
        (
            f"    P&L Attribution (GBP): Realised Trade=£{report['final_portfolio']['pnl_attribution_gbp']['realised_trade_pnl']} | "
            f"Financing=£{report['final_portfolio']['pnl_attribution_gbp']['financing_pnl']} | "
            f"Unrealised=£{report['final_portfolio']['pnl_attribution_gbp']['unrealised_pnl']} | "
            f"Net Total=£{report['final_portfolio']['pnl_attribution_gbp']['net_total_pnl']}"
        ),
        (
            f"    Audit records: {report['final_portfolio']['audit_event_count']} | "
            f"Measured runtime: {report['environment_measured']['elapsed_ms']} ms "
            f"(Python {report['environment_measured']['python_version']})"
        ),
    ]
    return "\n".join(lines)
