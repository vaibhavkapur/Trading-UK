"""Command-line interface for offline demo, deterministic replay, config checks, and audit dashboard."""

from __future__ import annotations

import argparse
from decimal import Decimal
import json
from pathlib import Path
import sys
from typing import Dict, List, Optional, Tuple

from ib_engine.clock import FakeClock, parse_utc
from ib_engine.config import ConfigurationError, EngineConfig, load_config
from ib_engine.dashboard import create_audit_server
from ib_engine.engine import TradingEngine
from ib_engine.models import (
    ContractQuery,
    OrderIntent,
    OrderSide,
    OrderType,
    RawQuote,
    TimeInForce,
)
from ib_engine.oms import UncertainSubmissionError
from ib_engine.replay import ReplayRunner
from ib_engine.simulator import LocalExchangeSimulator


DEFAULT_CONFIG = Path(__file__).resolve().parents[2] / "configs" / "offline_sim.json"


def run_portfolio_demo(config: EngineConfig) -> Tuple[TradingEngine, Dict[str, object]]:
    """Run the end-to-end offline UK equities demonstration and failure/recovery scenario."""
    clock = FakeClock("2026-10-15T09:00:00Z")
    engine = TradingEngine(config, clock=clock, auto_fill=False, sleep_on_reconnect=False)
    engine.connect(correlation_id="demo-connect")

    assert isinstance(engine.transport, LocalExchangeSimulator)
    sim = engine.transport

    # 1. Resolve UK-listed instruments & subscribe to market data
    shel = engine.resolve_contract(ContractQuery(symbol="SHEL", primary_exchange="LSE", currency="GBX"))
    azn = engine.resolve_contract(ContractQuery(symbol="AZN", primary_exchange="LSE", currency="GBX"))
    hsba = engine.resolve_contract(ContractQuery(symbol="HSBA", primary_exchange="LSE", currency="GBX"))
    engine.subscribe_market_data(shel)
    engine.subscribe_market_data(azn)
    engine.subscribe_market_data(hsba)

    # 2. Demonstrate safety gates blocking unsafe intents
    blocked_checks: Dict[str, List[str]] = {}

    # 2a. Contract ambiguity (RIO listed on both LSE/GBX and NYSE/USD)
    _, ambig_decision = engine.submit_order(
        OrderIntent(
            intent_id="demo-blocked-ambig-rio",
            correlation_id="corr-demo-ambig",
            contract_query=ContractQuery(symbol="RIO"),
            side=OrderSide.BUY,
            order_type=OrderType.LMT,
            quantity=Decimal("100"),
            limit_price=Decimal("5122.00"),
        )
    )
    blocked_checks["ambiguous_contract"] = list(ambig_decision.reasons)

    # 2b. Missing market-data entitlement (VOD fixture has market_data_entitled=False)
    _, vod_decision = engine.submit_order(
        OrderIntent(
            intent_id="demo-blocked-unentitled-vod",
            correlation_id="corr-demo-vod",
            contract_query=ContractQuery(symbol="VOD", primary_exchange="LSE", currency="GBX"),
            side=OrderSide.BUY,
            order_type=OrderType.LMT,
            quantity=Decimal("500"),
            limit_price=Decimal("75.00"),
        )
    )
    blocked_checks["missing_entitlement"] = list(vod_decision.reasons)

    # 2c. Stale quote gate (HSBA fixture timestamp is 30s old > max 5s)
    _, stale_decision = engine.submit_order(
        OrderIntent(
            intent_id="demo-blocked-stale-hsba",
            correlation_id="corr-demo-hsba",
            contract_query=ContractQuery(con_id=hsba.con_id),
            side=OrderSide.BUY,
            order_type=OrderType.LMT,
            quantity=Decimal("200"),
            limit_price=Decimal("678.50"),
        )
    )
    blocked_checks["stale_quote"] = list(stale_decision.reasons)

    # 3. Failure & Recovery: Disconnect mid-submission after broker accepts (SUBMIT_UNCERTAIN)
    sim.set_next_submission_fault("DROP_AFTER_ACCEPT")
    shel_intent = OrderIntent(
        intent_id="demo-shel-lmt-001",
        correlation_id="corr-demo-shel-001",
        contract_query=ContractQuery(con_id=shel.con_id),
        side=OrderSide.BUY,
        order_type=OrderType.LMT,
        quantity=Decimal("300"),
        limit_price=Decimal("2650.00"),
        tif=TimeInForce.DAY,
        created_at=clock.now(),
    )
    shel_order, shel_decision = engine.submit_order(shel_intent)

    # Verify blind retry before reconciliation is strictly blocked
    blind_retry_blocked = False
    try:
        engine.submit_order(shel_intent)
    except UncertainSubmissionError:
        blind_retry_blocked = True

    # Reconnect and reconcile: broker confirms orderId=1000 is open (zero duplicate submission!)
    clock.advance(2.0)
    reconnect_result = engine.reconnect(correlation_id="corr-demo-reconnect")

    # Refresh SHEL quote after reconnect
    sim.publish_quote(
        RawQuote(
            con_id=shel.con_id,
            bid=Decimal("2649.00"),
            ask=Decimal("2650.00"),
            last=Decimal("2649.50"),
            bid_size=Decimal("1000"),
            ask_size=Decimal("900"),
            timestamp=clock.now(),
            currency="GBX",
            source="LSE_SIM_LIVE",
        )
    )

    # 4. Partial fill (120 of 300), duplicate execution redelivery, then cancel remaining 180
    assert shel_order.order_id is not None
    exec1 = sim.simulate_fill(
        shel_order.order_id,
        Decimal("120"),
        Decimal("2649.50"),
        exec_id="EX-DEMO-SHEL-001",
    )
    # Redeliver identical exec_id to prove deduplication
    sim.redeliver_execution(exec1.exec_id)

    # Cancel remaining 180 shares
    engine.cancel_order(shel_order.order_id)

    # 5. Final reconciliation: local paper portfolio vs broker positions and cash
    recon = engine.reconcile_portfolio(correlation_id="corr-demo-final-reconcile")

    summary: Dict[str, object] = {
        "resolved_instrument": shel.to_dict(),
        "blocked_safety_checks": blocked_checks,
        "blind_retry_blocked_during_uncertain": blind_retry_blocked,
        "reconnect_recovery": reconnect_result,
        "shel_order_final": shel_order.to_dict(),
        "portfolio": engine.portfolio_snapshot(),
        "reconciliation": recon.to_dict(),
        "health": engine.health_snapshot(),
    }
    return engine, summary


def _print_demo_summary(summary: Dict[str, object]) -> None:
    inst = summary["resolved_instrument"]
    order = summary["shel_order_final"]
    portfolio = summary["portfolio"]
    recon = summary["reconciliation"]
    health = summary["health"]

    print("=" * 76)
    print("Interactive Brokers Trading Engine — Offline UK Equities Demo")
    print("=" * 76)
    print(
        f"Instrument Resolved : {inst['symbol']} (conId={inst['con_id']}, "
        f"{inst['primary_exchange']}, quote={inst['currency']} -> settle={inst['settlement_currency']}, "
        f"min_tick={inst['min_tick']})"
    )
    print(f"Config Version      : {health['config']['config_version']} (mode={health['config']['mode']})")
    print()
    print("[1] Pre-Trade Safety Gates (Failure Cases Blocked)")
    for name, reasons in summary["blocked_safety_checks"].items():
        print(f"  - {name:<22}: BLOCKED ({reasons[0]})")
    print(
        f"  - {'uncertain_blind_retry':<22}: "
        f"{'BLOCKED (reconciliation required)' if summary['blind_retry_blocked_during_uncertain'] else 'ERROR'}"
    )
    print()
    print("[2] Limit Order Lifecycle + Disconnect/Reconnect + Partial Fill + Cancel")
    print(
        f"  - Order ID          : {order['order_id']} (permId={order['perm_id']}, "
        f"attempts={order['submission_attempts']}, status={order['status']})"
    )
    print(
        f"  - Quantities        : total={order['quantity']} | filled={order['filled_qty']} | "
        f"cancelled={order['cancelled_qty']} | remaining={order['remaining_qty']}"
    )
    print(
        f"  - Avg Fill Price    : {order['avg_fill_price_quote']} GBX "
        f"({order['avg_fill_price_settlement']} GBP)"
    )
    print(
        f"  - Fees (GBP)        : commission={order['total_commission']} | "
        f"UK stamp duty={order['total_tax']}"
    )
    print(
        f"  - Dedup & Recovery  : reconnects={health['reconnect_count']} | "
        f"duplicate execs suppressed={health['oms']['duplicate_executions_suppressed']} | "
        f"duplicate submits blocked={health['oms']['duplicate_submissions_blocked']}"
    )
    print()
    print("[3] Paper Portfolio & Local-vs-Broker Reconciliation")
    print(f"  - Cash Balances     : {portfolio['cash']}")
    for pos in portfolio["positions"]:
        print(
            f"  - Position          : {pos['symbol']} qty={pos['quantity']} "
            f"avg_cost={pos['avg_cost_settlement']} {pos['settlement_currency']} "
            f"mark={pos['mark_price_settlement']} unrealized_pnl={pos['unrealized_pnl']}"
        )
    print(
        f"  - Reconciliation    : {'MATCHED' if recon['matched'] else 'MISMATCH'} "
        f"(positions_checked={recon['positions_checked']}, currencies_checked={recon['currencies_checked']}, "
        f"discrepancies={recon['discrepancy_count']})"
    )
    print("=" * 76)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ib-engine",
        description="Interactive Brokers Trading Engine (offline simulator default; live trading disabled).",
    )
    parser.add_argument(
        "--config",
        default=str(DEFAULT_CONFIG),
        help="Path to JSON configuration file (defaults to configs/offline_sim.json).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo_cmd = sub.add_parser("demo", help="Run the offline UK equities demo and failure/recovery scenario.")
    demo_cmd.add_argument("--json", action="store_true", help="Print full JSON report instead of summary table.")

    replay_cmd = sub.add_parser("replay", help="Replay a recorded JSONL session tape deterministically.")
    replay_cmd.add_argument("--tape", default=None, help="Path to JSONL replay tape.")

    dash_cmd = sub.add_parser("dashboard", help="Run offline demo and start the local HTTP audit dashboard.")
    dash_cmd.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1).")
    dash_cmd.add_argument("--port", type=int, default=8080, help="Bind port (default 8080).")

    sub.add_parser("check-config", help="Validate configuration file and safety guardrails.")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except ConfigurationError as exc:
        print(f"Configuration validation failed: {exc}", file=sys.stderr)
        return 2

    if args.command == "check-config":
        print(json.dumps({"valid": True, "summary": config.safe_summary()}, indent=2))
        return 0

    if args.command == "demo":
        engine, summary = run_portfolio_demo(config)
        if args.json:
            print(json.dumps(summary, indent=2))
        else:
            _print_demo_summary(summary)
        engine.shutdown()
        return 0

    if args.command == "replay":
        tape = args.tape or config.replay_path
        if not tape:
            print("No replay tape configured or supplied via --tape.", file=sys.stderr)
            return 2
        runner = ReplayRunner(config)
        summary = runner.run(tape)
        print(json.dumps(summary.to_dict(), indent=2))
        if runner.engine is not None:
            runner.engine.shutdown()
        return 0

    if args.command == "dashboard":
        engine, summary = run_portfolio_demo(config)
        _print_demo_summary(summary)
        server = create_audit_server(engine, host=args.host, port=args.port)
        print(f"Audit dashboard running at http://{args.host}:{args.port}/ (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            engine.shutdown()
        return 0

    return 1
