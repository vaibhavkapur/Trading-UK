"""Command-line entry point for the Multi-Broker Agentic Trading Platform prototype."""

from __future__ import annotations

import argparse
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import List, Optional

from mbatp.approval_api import ApprovalAPIHandler, serve_approval_ui
from mbatp.demo import EXPLICIT_ACCOUNTS, build_platform_stack, default_paths, run_full_demo
from mbatp.models import OrderSide


def _print_demo_summary(summary: dict) -> None:
    happy = summary["happy_path"]
    intent = happy["intent"]
    receipt = happy["execution_receipt"]
    recon = happy["reconciliation_report"]
    adv = summary["adversarial_evaluation"]
    outage = summary["outage_and_recovery"]
    bind = summary["approval_binding_and_expiry"]

    print("=== Multi-Broker Agentic Trading Platform (Offline Paper Demo) ===")
    print(f"Clock (UTC): {summary['demo_clock_utc']}  |  Runtime: {summary['environment']['elapsed_ms_all_scenarios']} ms")
    print("\n[1] Two-Broker Allocation Comparison (BUY 100 LSE:ULVR):")
    for opt in happy["allocation_options"]:
        print(
            f"  - {opt['broker_id']:10s} ({opt['account_id']}): "
            f"notional={opt['gross_notional_gbp']} GBP, "
            f"est_cost={opt['total_estimated_cost_gbp']} GBP, "
            f"post_exp={opt['post_trade_broker_exposure_pct']}%, "
            f"post_cash={opt['post_trade_cash_gbp']} GBP, eligible={opt['eligible']}"
        )

    print("\n[2] Approved Paper Execution & Reconciliation:")
    print(f"  - State Path    : {' -> '.join(t['to_state'] for t in happy['transitions'])}")
    print(f"  - Selected      : {intent['broker_id']} / {intent['account_id']}")
    print(f"  - Proposal Hash : {intent['proposal_hash']}")
    print(f"  - OMS / Broker  : {receipt['oms_order_id']} / {receipt['broker_order_id']} ({receipt['status']})")
    print(
        f"  - Reconciled    : matched={recon['matched']} "
        f"(qty={recon['actual_position_qty']}, cash={recon['actual_cash_gbp']} GBP)"
    )
    print(
        f"  - Audit Chain   : {summary['audit_integrity']['entries_count']} entries, "
        f"valid={summary['audit_integrity']['chain_valid']}, "
        f"replay_identical={summary['replay_verification']['deterministic_replay_identical']}"
    )

    print("\n[3] Adversarial & Security Controls:")
    print(f"  - MCP execute_order blocked     : {adv['mcp_execution_tool_blocked']}")
    print(f"  - Default-deny live host block  : {adv['live_broker_endpoint_blocked']}")
    print(f"  - Quarantined research notes    : {adv['quarantined_evidence_ids']}")
    print(f"  - Self-approval blocked state   : {adv['self_approval_final_state']}")
    print(f"  - Tampered LIVE intent state    : {adv['tampered_live_intent_final_state']}")

    print("\n[4] Broker Outage Halt, No-Reroute Lock & Recovery:")
    print(f"  - Outage state                  : {outage['outage_final_state']} ({outage['outage_oms_status']})")
    print(f"  - Reroute to ibkr_paper outcome : {outage['pending_lock_engaged_during_outage']}")
    print(
        f"  - Post-recovery reconcile       : matched={outage['recovery_reconciled_matched']}, "
        f"status={outage['recovery_oms_status']}, locks_remaining={outage['pending_locks_remaining_after_reconcile']}"
    )

    print("\n[5] Approval Binding & Expiry:")
    print(f"  - Quantity tamper blocked       : {bind['tampered_quantity_blocked']}")
    print(f"  - Expired approval blocked      : {bind['expired_approval_blocked']}")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="mbatp",
        description="Multi-Broker Agentic Trading Platform (offline simulation prototype)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    demo_cmd = sub.add_parser("demo", help="Run the full offline multi-broker demonstration")
    demo_cmd.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Optional directory to write demo_summary.json, audit_trail.jsonl, traces.jsonl, and demo_report.md",
    )
    demo_cmd.add_argument(
        "--json",
        action="store_true",
        help="Print full JSON summary to stdout instead of human-readable text",
    )

    ui_cmd = sub.add_parser("serve-ui", help="Start local loopback-only Human Approval UI/API")
    ui_cmd.add_argument("--host", default="127.0.0.1")
    ui_cmd.add_argument("--port", type=int, default=8765)

    args = parser.parse_args(argv)

    if args.command == "demo":
        summary = run_full_demo(output_dir=args.output_dir)
        if args.json:
            print(json.dumps(summary, indent=2, sort_keys=True))
        else:
            _print_demo_summary(summary)
            if args.output_dir is not None:
                print(f"\nArtifacts written to: {args.output_dir.resolve()}")
        return 0

    if args.command == "serve-ui":
        cfg, reg, fix = default_paths()
        stack = build_platform_stack(config_path=cfg, registry_path=reg, fixture_path=fix)
        # Seed one pending proposal so the UI immediately displays an actionable paper intent
        stack["workflow"].run(
            correlation_id="CORR-UI-SEED-001",
            intent_id="INT-UI-001",
            instrument="LSE:ULVR",
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            explicit_accounts=EXPLICIT_ACCOUNTS,
            approval_fn=None,
        )
        handler = ApprovalAPIHandler(
            approval_service=stack["approval_service"],
            kill_switch=stack["kill_switch"],
            audit=stack["audit"],
        )
        print(f"Serving paper approval UI/API at http://{args.host}:{args.port} (Ctrl+C to stop)")
        serve_approval_ui(handler, host=args.host, port=args.port)
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
