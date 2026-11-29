"""Command-line entry point for the offline FIX 4.4 Order Execution Gateway portfolio demo."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import platform
import shutil
import sys
import time
from typing import Any, Dict

from fix_gateway.counterparty.simulator import MockCounterparty
from fix_gateway.gateway import OrderExecutionGateway
from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.observability.trace import ProtocolTracer
from fix_gateway.oms.models import (
    ControlConfig,
    MarketReferenceSnapshot,
    NewOrderRequest,
    OrderCancelInput,
)
from fix_gateway.protocol.constants import OrdStatus
from fix_gateway.protocol.dictionary import DataDictionary
from fix_gateway.storage.sqlite_store import SqliteGatewayStore


def run_portfolio_demo(project_root: Path, runtime_dir: Path, keep_artifacts: bool = False) -> Dict[str, Any]:
    """Run the end-to-end offline portfolio demo:
    1. Start local Mock Counterparty Acceptor and Initiator Gateway (FIX 4.4 + XML dictionary + SQLite).
    2. Place & partially fill AZN.L, then cancel remaining qty.
    3. Place & fully fill HSBA.L in two tranches; attempt cancel -> OrderCancelReject.
    4. Trigger simulated venue reject (BP.L) & pre-trade risk/stale control reject.
    5. Inject wire sequence gap on counterparty -> automatic ResendRequest + PossDup recovery.
    6. Inject duplicate ExecutionReport (same ExecID) -> verified zero double-counting.
    7. Place resting VOD.L order, abruptly crash Initiator without Logout, emit offline partial fill on
       counterparty, restart Initiator from persistent SQLite store, auto-recover missed fill via
       ResendRequest, cancel remainder, and log out cleanly.
    """
    if runtime_dir.exists() and not keep_artifacts:
        shutil.rmtree(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    cfg = json.loads((project_root / "configs" / "gateway_local.json").read_text(encoding="utf-8"))
    dictionary = DataDictionary.from_xml(project_root / cfg["dictionary_path"])
    control_cfg = ControlConfig.from_dict(cfg["controls"], config_version=cfg["config_version"])
    # Refresh synthetic market reference timestamp to current UTC for live stale-data check
    now_utc = datetime.now(timezone.utc)
    market_ref = MarketReferenceSnapshot.from_json_file(
        project_root / "fixtures" / "market_reference.json",
        as_of_override=now_utc,
    )
    demo_fixture = json.loads((project_root / "fixtures" / "demo_orders.json").read_text(encoding="utf-8"))
    venue_rules = demo_fixture["venue_rules"]
    ref_prices = {sym: inst.reference_price for sym, inst in market_ref.instruments.items()}

    initiator_db = runtime_dir / "initiator_state.db"
    acceptor_db = runtime_dir / "acceptor_state.db"
    trace_path = runtime_dir / "protocol_trace.jsonl"

    tracer = ProtocolTracer(trace_path=trace_path)
    metrics = GatewayMetrics()

    acceptor_store = SqliteGatewayStore(acceptor_db)
    initiator_store = SqliteGatewayStore(initiator_db)

    sess_cfg = cfg["session"]
    counterparty = MockCounterparty(
        host=sess_cfg["host"],
        port=0,
        sender_comp_id=sess_cfg["acceptor_comp_id"],
        target_comp_id=sess_cfg["initiator_comp_id"],
        dictionary=dictionary,
        store=acceptor_store,
        venue_rules=venue_rules,
        reference_prices=ref_prices,
        heartbeat_interval_sec=sess_cfg["heartbeat_interval_sec"],
        config_version=cfg["config_version"],
        tracer=tracer,
        metrics=metrics,
    )
    counterparty.start()

    gateway = OrderExecutionGateway(
        host=sess_cfg["host"],
        port=counterparty.port,
        sender_comp_id=sess_cfg["initiator_comp_id"],
        target_comp_id=sess_cfg["acceptor_comp_id"],
        dictionary=dictionary,
        store=initiator_store,
        control_config=control_cfg,
        market_ref=market_ref,
        heartbeat_interval_sec=sess_cfg["heartbeat_interval_sec"],
        tracer=tracer,
        metrics=metrics,
    )

    t0 = time.perf_counter()
    print("=" * 78)
    print("FIX 4.4 Order Execution Gateway — Offline Institutional Simulation Demo")
    print("=" * 78)
    print(f"Environment   : Python {platform.python_version()} on {platform.system()} ({platform.machine()})")
    print(f"Config Version: {cfg['config_version']} | Mode: {cfg['mode']}")
    print(f"Sessions      : {gateway.session.session_id} <-> 127.0.0.1:{counterparty.port}")
    print()

    try:
        # Step 1: Logon
        assert gateway.connect(reset_seq_num=True), "Initial FIX Logon failed"
        print(
            f"[1/7] Session Logon established | Initiator seq(in={gateway.session.next_in_seq}, "
            f"out={gateway.session.next_out_seq})"
        )

        # Step 2: Partial fill + cancel remainder (AZN.L)
        ord1_data = demo_fixture["demo_orders"][0]
        ord1_req = NewOrderRequest(
            cl_ord_id=ord1_data["cl_ord_id"],
            account=ord1_data["account"],
            symbol=ord1_data["symbol"],
            side=ord1_data["side"],
            ord_type=ord1_data["ord_type"],
            order_qty=Decimal(ord1_data["order_qty"]),
            price=Decimal(ord1_data["price"]),
            currency=ord1_data["currency"],
            time_in_force=ord1_data["time_in_force"],
        )
        res1 = gateway.submit_order(ord1_req, now_utc=now_utc)
        assert res1.accepted
        ord1_pf = gateway.wait_for_order_status("ORD-DEMO-001", {OrdStatus.PARTIALLY_FILLED})
        assert ord1_pf is not None and ord1_pf.ord_status == OrdStatus.PARTIALLY_FILLED
        gateway.cancel_order(
            OrderCancelInput(
                cl_ord_id="CXL-DEMO-001",
                orig_cl_ord_id="ORD-DEMO-001",
                symbol="AZN.L",
                side="1",
                order_qty=Decimal("1000"),
            )
        )
        ord1_cxl = gateway.wait_for_order_status("ORD-DEMO-001", {OrdStatus.CANCELED})
        assert ord1_cxl is not None and ord1_cxl.ord_status == OrdStatus.CANCELED
        print(
            f"[2/7] Partial Fill + Cancel : {ord1_cxl.cl_ord_id} ({ord1_cxl.symbol}) "
            f"status={ord1_cxl.ord_status} cumQty={ord1_cxl.cum_qty} leavesQty={ord1_cxl.leaves_qty} "
            f"avgPx={ord1_cxl.avg_px}"
        )

        # Step 3: Two-tranche fill + Cancel Reject (HSBA.L) + Duplicate ExecID dedupe
        ord2_data = demo_fixture["demo_orders"][1]
        ord2_req = NewOrderRequest(
            cl_ord_id=ord2_data["cl_ord_id"],
            account=ord2_data["account"],
            symbol=ord2_data["symbol"],
            side=ord2_data["side"],
            ord_type=ord2_data["ord_type"],
            order_qty=Decimal(ord2_data["order_qty"]),
            price=Decimal(ord2_data["price"]),
            currency=ord2_data["currency"],
            time_in_force=ord2_data["time_in_force"],
        )
        res2 = gateway.submit_order(ord2_req, now_utc=now_utc)
        assert res2.accepted
        ord2_filled = gateway.wait_for_order_status("ORD-DEMO-002", {OrdStatus.FILLED})
        assert ord2_filled is not None and ord2_filled.ord_status == OrdStatus.FILLED
        last_exec_id = ord2_filled.last_exec_id
        assert last_exec_id is not None

        # Inject application-level duplicate ExecutionReport (same ExecID, fresh MsgSeqNum)
        before_events = len(gateway.applied_events())
        counterparty.resend_duplicate_execution_as_new_seq(last_exec_id)
        gateway.wait_for_event_count(before_events + 1)
        ord2_after_dup = initiator_store.get_order_by_cl_ord_id("ORD-DEMO-002")
        assert ord2_after_dup is not None and ord2_after_dup.cum_qty == Decimal("2000")

        # Attempt cancel on already-filled order -> OrderCancelReject (35=9)
        before_events = len(gateway.applied_events())
        gateway.cancel_order(
            OrderCancelInput(
                cl_ord_id="CXL-DEMO-002",
                orig_cl_ord_id="ORD-DEMO-002",
                symbol="HSBA.L",
                side="2",
                order_qty=Decimal("2000"),
            )
        )
        gateway.wait_for_event_count(before_events + 1)
        ord2_final = initiator_store.get_order_by_cl_ord_id("ORD-DEMO-002")
        assert ord2_final is not None and ord2_final.ord_status == OrdStatus.FILLED
        print(
            f"[3/7] Two-Tranche Fill + Dedupe + CancelReject : {ord2_final.cl_ord_id} ({ord2_final.symbol}) "
            f"status={ord2_final.ord_status} cumQty={ord2_final.cum_qty} avgPx={ord2_final.avg_px} "
            f"| dupExecSuppressed={metrics.get('oms.duplicate_exec_id_suppressed')} "
            f"| cancelRejects={metrics.get('oms.cancel_rejects')}"
        )

        # Step 4: Venue reject (BP.L) + Pre-trade risk limit reject
        ord4_data = demo_fixture["demo_orders"][3]
        gateway.submit_order(
            NewOrderRequest(
                cl_ord_id=ord4_data["cl_ord_id"],
                account=ord4_data["account"],
                symbol=ord4_data["symbol"],
                side=ord4_data["side"],
                ord_type=ord4_data["ord_type"],
                order_qty=Decimal(ord4_data["order_qty"]),
                price=Decimal(ord4_data["price"]),
                currency=ord4_data["currency"],
                time_in_force=ord4_data["time_in_force"],
            ),
            now_utc=now_utc,
        )
        ord4_rej = gateway.wait_for_order_status("ORD-DEMO-004", {OrdStatus.REJECTED})
        assert ord4_rej is not None and ord4_rej.ord_status == OrdStatus.REJECTED

        blocked = gateway.submit_order(
            NewOrderRequest(
                cl_ord_id="ORD-DEMO-COLLAR-BREACH",
                account="SIM-UK-EQ-01",
                symbol="AZN.L",
                side="1",
                ord_type="2",
                order_qty=Decimal("100"),
                price=Decimal("150.00"),  # +33% above 112.50 reference -> blocked by collar
                currency="GBP",
            ),
            now_utc=now_utc,
        )
        assert not blocked.accepted and blocked.control_decision.code == "PRICE_COLLAR_BREACH"
        print(
            f"[4/7] Rejects & Controls    : Venue rejected {ord4_rej.cl_ord_id} ({ord4_rej.reject_reason}); "
            f"Pre-trade blocked ORD-DEMO-COLLAR-BREACH ({blocked.control_decision.code})"
        )

        # Step 5: Live Sequence Gap + ResendRequest + PossDup Recovery on BARC.L
        # Drop the first outbound message (New ack) on counterparty so the immediate Trade creates a real seq gap!
        counterparty.drop_next_outbound_messages(1)
        gateway.submit_order(
            NewOrderRequest(
                cl_ord_id="ORD-DEMO-GAP-005",
                account="SIM-UK-EQ-01",
                symbol="BARC.L",
                side="1",
                ord_type="2",
                order_qty=Decimal("1000"),
                price=Decimal("2.48"),
                currency="GBP",
            ),
            now_utc=now_utc,
        )
        ord5_filled = gateway.wait_for_order_status("ORD-DEMO-GAP-005", {OrdStatus.FILLED}, timeout=5.0)
        assert ord5_filled is not None and ord5_filled.ord_status == OrdStatus.FILLED
        print(
            f"[5/7] Sequence Gap & Resend : {ord5_filled.cl_ord_id} ({ord5_filled.symbol}) recovered to "
            f"status={ord5_filled.ord_status} cumQty={ord5_filled.cum_qty} "
            f"| gapsDetected={metrics.get('session.sequence_gaps_detected')} "
            f"| resendReqSent={metrics.get('session.resend_requests_sent')} "
            f"| appMsgResent={metrics.get('session.app_messages_resent')}"
        )

        # Step 6: Place resting VOD.L order, abruptly crash Initiator, emit offline fill on Counterparty
        ord3_data = demo_fixture["demo_orders"][2]
        gateway.submit_order(
            NewOrderRequest(
                cl_ord_id=ord3_data["cl_ord_id"],
                account=ord3_data["account"],
                symbol=ord3_data["symbol"],
                side=ord3_data["side"],
                ord_type=ord3_data["ord_type"],
                order_qty=Decimal(ord3_data["order_qty"]),
                price=Decimal(ord3_data["price"]),
                currency=ord3_data["currency"],
                time_in_force=ord3_data["time_in_force"],
            ),
            now_utc=now_utc,
        )
        ord3_new = gateway.wait_for_order_status("ORD-DEMO-003", {OrdStatus.NEW})
        assert ord3_new is not None and ord3_new.ord_status == OrdStatus.NEW

        pre_crash_in = gateway.session.next_in_seq
        pre_crash_out = gateway.session.next_out_seq
        gateway.crash_without_logout()
        initiator_store.close()

        # Emit an execution while Initiator is offline (persisted in Counterparty outbound store)
        counterparty.emit_execution_for_resting_order("ORD-DEMO-003", Decimal("1500"), Decimal("0.72"))
        print(
            f"[6/7] Endpoint Crash & Offline Fill : Initiator crashed at seq(in={pre_crash_in}, out={pre_crash_out}); "
            "Counterparty filled 1500 VOD.L while Initiator offline"
        )

        # Step 7: Restart Initiator from persistent SQLite store -> auto-recovery via ResendRequest -> cancel rest
        restarted_store = SqliteGatewayStore(initiator_db)
        restarted_gateway = OrderExecutionGateway(
            host=sess_cfg["host"],
            port=counterparty.port,
            sender_comp_id=sess_cfg["initiator_comp_id"],
            target_comp_id=sess_cfg["acceptor_comp_id"],
            dictionary=dictionary,
            store=restarted_store,
            control_config=control_cfg,
            market_ref=market_ref,
            heartbeat_interval_sec=sess_cfg["heartbeat_interval_sec"],
            tracer=tracer,
            metrics=metrics,
        )
        assert restarted_gateway.connect(reset_seq_num=False), "Post-restart FIX Logon failed"
        ord3_recovered = restarted_gateway.wait_for_order_status(
            "ORD-DEMO-003", {OrdStatus.PARTIALLY_FILLED}, timeout=5.0
        )
        assert ord3_recovered is not None and ord3_recovered.cum_qty == Decimal("1500")

        restarted_gateway.cancel_order(
            OrderCancelInput(
                cl_ord_id="CXL-DEMO-003",
                orig_cl_ord_id="ORD-DEMO-003",
                symbol="VOD.L",
                side="1",
                order_qty=Decimal("5000"),
            )
        )
        ord3_final = restarted_gateway.wait_for_order_status("ORD-DEMO-003", {OrdStatus.CANCELED})
        assert ord3_final is not None and ord3_final.ord_status == OrdStatus.CANCELED

        restarted_gateway.logout_and_close("Portfolio demo complete")
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        print(
            f"[7/7] Restart Recovery      : {ord3_final.cl_ord_id} ({ord3_final.symbol}) recovered offline fill "
            f"(cumQty={ord3_final.cum_qty}, avgPx={ord3_final.avg_px}) and canceled remaining 3500 "
            f"| Final seq(in={restarted_gateway.session.next_in_seq}, out={restarted_gateway.session.next_out_seq})"
        )

        orders = restarted_gateway.reconcile_orders()
        snap = metrics.snapshot()
        print()
        print("--- Reconciled Persistent OMS State ---")
        print(f"{'ClOrdID':<18} {'Symbol':<8} {'Status':<8} {'Qty':>8} {'CumQty':>8} {'Leaves':>8} {'AvgPx':>11}")
        for o in orders:
            print(
                f"{o.cl_ord_id:<18} {o.symbol:<8} {o.ord_status:<8} "
                f"{str(o.order_qty):>8} {str(o.cum_qty):>8} {str(o.leaves_qty):>8} {str(o.avg_px):>11}"
            )

        print()
        print("--- Measured Metrics & Protocol Trace Summary ---")
        lat = snap["measured_round_trip_latency"]
        print(f"Total Demo Wall Time    : {elapsed_ms:.1f} ms")
        print(f"Measured Order RTT (ms) : samples={lat['samples']} min={lat.get('min_ms')} median={lat.get('median_ms')} p95={lat.get('p95_ms')} max={lat.get('max_ms')}")
        print(f"Protocol Trace Entries  : {len(tracer.entries())} (written to {trace_path})")
        print(f"Duplicate ExecID Blocked: {metrics.get('oms.duplicate_exec_id_suppressed')}")
        print(f"Sequence Gaps Recovered : {metrics.get('session.sequence_gaps_detected')}")
        print(f"App Messages Resent     : {metrics.get('session.app_messages_resent')}")
        print(f"GapFills Sent/Received  : {metrics.get('session.gap_fills_sent')}/{metrics.get('session.gap_fills_received')}")
        print()
        print("--- Sample FIX 4.4 Protocol Trace (last 6 frames) ---")
        for entry in tracer.entries()[-6:]:
            note = f" [{entry['note']}]" if entry.get("note") else ""
            print(f"  {entry['direction']:<3} seq={entry['msg_seq_num']:<2} 35={entry['msg_type']}{note}: {entry['fix']}")

        restarted_store.close()
        return {
            "elapsed_ms": round(elapsed_ms, 2),
            "orders": [o.__dict__ for o in orders],
            "metrics": snap,
            "trace_count": len(tracer.entries()),
        }
    finally:
        counterparty.stop()
        acceptor_store.close()
        try:
            initiator_store.close()
        except Exception:
            pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FIX 4.4 Order Execution Gateway CLI")
    parser.add_argument(
        "command",
        nargs="?",
        default="demo",
        choices=["demo"],
        help="Command to execute (default: demo)",
    )
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=None,
        help="Directory for SQLite databases and protocol trace output",
    )
    args = parser.parse_args(argv)
    project_root = Path(__file__).resolve().parents[2]
    runtime_dir = args.runtime_dir or (project_root / "runtime" / "demo")

    if args.command == "demo":
        run_portfolio_demo(project_root=project_root, runtime_dir=runtime_dir)
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
