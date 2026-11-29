#!/usr/bin/env python3
"""Offline demonstration script for the Trading 212 Trading Engine.

Runs completely offline from local fixtures with zero credentials or network calls:
1. Loads instrument/exchange catalogue & polls initial account state
2. Executes a fractional GBX market buy (AZNl_EQ — AstraZeneca, pence sterling)
3. Places a GBP ETF limit buy (VUAGl_EQ)
4. Exercises HTTP 429 rate-limit backoff during portfolio polling
5. Simulates an ambiguous HTTP timeout after broker acceptance and reconciles without duplicate POST
6. Cancels the VUAG limit order and verifies blocked cash release
7. Prints portfolio summary, cash reconciliation, and exports redacted JSONL audit trail
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from t212_engine.cli import run_offline_demo  # noqa: E402


def main() -> int:
    config_path = ROOT / "configs" / "default.json"
    audit_path = ROOT / "artifacts" / "demo_audit_trail.jsonl"
    result = run_offline_demo(config_path, export_audit_path=audit_path)

    print("=== Trading 212 Demo-Only Trading Engine (Offline Simulation) ===")
    print(f"Config version      : {result['config_version']} (mode={result['mode']})")
    print(f"Catalogue loaded    : {result['catalogue_instruments']} instruments")
    print(f"Initial free cash   : £{result['initial_free_cash_gbp']} (reconciled={result['initial_reconciled']})")
    print()

    azn = result["market_buy_azn_gbx"]
    print("[1] Market Buy (GBX fractional): AZNl_EQ qty=2.5")
    print(f"    -> broker_order_id={azn['broker_order']['order_id']} status={azn['broker_order']['status']} corr={azn['correlation_id']}")

    vuag = result["limit_buy_vuag_gbp"]
    print("[2] Limit Buy (GBP ETF): VUAGl_EQ qty=4 @ £84.00 GTC")
    print(f"    -> broker_order_id={vuag['broker_order']['order_id']} status={vuag['broker_order']['status']} corr={vuag['correlation_id']}")

    print(f"[3] Portfolio Polling with HTTP 429 recovery: positions={result['post_trade_positions_count']} rate_limit_waits={result['rate_limit_waits_recorded']}")

    amb = result["ambiguous_timeout_recovery"]
    print("[4] Ambiguous HTTP Timeout after POST (VWRPl_EQ limit buy qty=3 @ £101.50):")
    print(f"    -> journal_state={amb['journal_record']['state']} broker_order_id={amb['broker_order']['order_id']} duplicate_prevented={amb['duplicate_prevented']}")

    cancel = result["cancel_vuag_limit"]
    print(f"[5] Order Cancellation: order_id={cancel['order_id']} cancelled={cancel['cancelled']}")

    recon = result["final_cash_reconciliation"]
    port = result["final_portfolio"]
    print()
    print("[6] Final Portfolio & Cash Reconciliation (GBP):")
    print(f"    Free cash       : £{port['cash']['free']} (ledger expected £{recon['ledger_expected_free']}, diff £{recon['free_cash_diff']})")
    print(f"    Blocked cash    : £{port['cash']['blocked']}")
    print(f"    Invested        : £{port['cash']['invested']} (positions sum £{recon['computed_invested']}, diff £{recon['invested_diff']})")
    print(f"    Unrealised P&L  : £{port['cash']['ppl']}")
    print(f"    Total equity    : £{port['cash']['total']} (computed £{recon['computed_total']}, diff £{recon['total_diff']})")
    print(f"    Reconciled      : {recon['is_reconciled']} (tolerance £{recon['tolerance']})")
    print(f"    Active orders   : {len(port['active_orders'])}")
    print(f"    Audit events    : {result['audit_event_count']} exported to {result['audit_export']['path']}")
    print()
    print("Full JSON summary:")
    print(json.dumps(result["final_cash_reconciliation"], indent=2))
    return 0 if recon["is_reconciled"] and amb["duplicate_prevented"] else 1


if __name__ == "__main__":
    sys.exit(main())
