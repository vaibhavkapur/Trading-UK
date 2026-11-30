#!/usr/bin/env python3
"""Generate the shared valid/invalid contract fixtures under ``contracts/examples``.

The same files are validated by the Python tests (pydantic + JSON Schema) and
by the TypeScript tests (Ajv against the published schemas), which is how the
two languages are kept compatible. ``--check`` fails on drift.

Each invalid example records the contract it targets and why it must fail, so
a validator that accepts it is demonstrably wrong.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "contracts" / "examples"
T0 = "2026-11-27T09:30:00Z"
T1 = "2026-11-27T10:00:00Z"

PROVENANCE = {"source_id": "contract-example", "synthetic": True, "dataset_hash": None, "note": None}

INSTRUMENT = {
    "instrument_id": "EQ.AZN.XLON", "symbol": "AZN", "name": "AstraZeneca PLC (synthetic)", "asset_class": "EQUITY",
    "venue_ids": {"XLON": "AZN.L"}, "quote_unit": "GBX", "settlement_currency": "GBP", "tick_size": "2",
    "lot_size": "1", "multiplier": "1", "expiry": None, "calendar": "XLON-SYNTHETIC-2026", "provenance": PROVENANCE,
}
QUOTE = {
    "instrument_id": "EQ.AZN.XLON", "bid": "10410", "ask": "10414", "last": "10412", "quote_unit": "GBX",
    "source_time": T0, "received_time": T0, "as_of": T0, "quality": "OK", "source_id": "contract-example",
    "executable": True,
}
FX_RATE = {"base": "GBP", "quote": "USD", "bid": "1.2648", "ask": "1.2652", "mid": "1.2650", "timestamp": T0,
           "source_id": "contract-example", "triangulation_path": []}
LEG = {"leg_id": "leg-1", "instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "1500", "order_type": "LIMIT",
       "limit_price": "10414", "quote_unit": "GBX", "settlement_currency": "GBP"}
ENVELOPE = {"eligible_venues": ["XLON"], "eligible_brokers": ["ibkr"], "max_quantity": "1500",
            "max_notional_base": "160000", "max_cost_base": "500", "limit_price_bound": "10414", "expires_at": T1}
PROPOSAL = {
    "proposal_id": "prop-example-1", "version": 1, "account_id": "ACC-DEMO-GBP-001", "portfolio_id": "PF-DEMO-001",
    "proposer_id": "demo.trader", "created_at": T0, "expires_at": T1, "snapshot_id": "MS-golden-2026-11-27",
    "snapshot_hash": "a" * 64, "legs": [LEG], "evidence_ids": ["ev-1"], "estimated_notional_base": "156210.00",
    "estimated_costs_base": "25.00", "policy_version": "pol-0123456789abcdef", "routing_envelope": ENVELOPE,
    "rationale": "Example proposal", "assumptions": [], "correlation_id": "corr-example-1",
    "mode": "OFFLINE_SIMULATION",
}
APPROVAL = {"approval_id": "apr-1", "proposal_id": "prop-example-1", "proposal_hash": "b" * 64,
            "approver_id": "demo.approver", "approver_role": "approver", "decision": "APPROVE", "nonce": "nonce-1",
            "decided_at": T0, "expires_at": T1, "note": None}
ORDER = {
    "order_id": "ord-1", "client_order_id": "cl-1", "proposal_id": "prop-example-1", "leg_id": "leg-1",
    "parent_order_id": None, "account_id": "ACC-DEMO-GBP-001", "portfolio_id": "PF-DEMO-001", "broker_id": "ibkr",
    "venue_id": "XLON", "instrument_id": "EQ.AZN.XLON", "side": "BUY", "quantity": "1500", "order_type": "LIMIT",
    "limit_price": "10414", "quote_unit": "GBX", "settlement_currency": "GBP", "status": "SUBMITTED",
    "filled_quantity": "0", "version": 2, "reconciled": False, "created_at": T0, "correlation_id": "corr-example-1",
}
EXEC_REPORT = {
    "exec_id": "exec-1", "order_id": "ord-1", "client_order_id": "cl-1", "broker_id": "ibkr", "venue_id": "XLON",
    "sequence": 2, "exec_type": "PARTIAL_FILL", "last_quantity": "600", "last_price": "10412",
    "cumulative_quantity": "600", "leaves_quantity": "900", "quote_unit": "GBX", "fee_amount": "5.00",
    "fee_currency": "GBP", "settlement_currency": "GBP", "executed_at": T0, "reject_reason": None,
    "source": "contract-example",
}
FILL = {"fill_id": "fill-1", "exec_id": "exec-1", "order_id": "ord-1", "instrument_id": "EQ.AZN.XLON", "side": "BUY",
        "quantity": "600", "price": "10412", "quote_unit": "GBX", "gross_amount": "62472.00", "fee_amount": "5.00",
        "fee_currency": "GBP", "settlement_currency": "GBP", "executed_at": T0, "venue_id": "XLON",
        "broker_id": "ibkr"}
JOURNAL = {
    "entry_id": "je-1", "posting_id": "fill:fill-1", "effective_time": T0, "description": "BUY 600 EQ.AZN.XLON",
    "postings": [
        {"account": "ASSET:SECURITY:EQ.AZN.XLON", "currency": "GBP", "amount": "62472.00"},
        {"account": "EXPENSE:FEE:GBP", "currency": "GBP", "amount": "5.00"},
        {"account": "ASSET:CASH:GBP", "currency": "GBP", "amount": "-62477.00"},
    ],
    "fill_ref": "fill-1", "valuation": {},
}
EVENT = {"schema_version": "1.0.0", "event_id": "evt-1", "event_type": "FillRecorded", "aggregate_id": "ord-1",
         "aggregate_version": 3, "occurred_at": T0, "recorded_at": T0, "correlation_id": "corr-example-1",
         "causation_id": None, "mode": "OFFLINE_SIMULATION", "payload": {"fill_id": "fill-1"}}
POLICY_DECISION = {
    "decision_id": "pd-1", "proposal_id": "prop-example-1", "proposal_hash": "b" * 64, "result": "PASS",
    "findings": [{"rule_id": "price_collar", "passed": True, "reason_code": "OK", "message": "within collar",
                  "observed": "0.02", "limit": "5"}],
    "reason_codes": [], "policy_version": "pol-0123456789abcdef", "input_versions": {"snapshot": "a" * 64},
    "reservation_ids": [], "decided_at": T0, "expires_at": T1, "reviewer_requirements": ["independent-approver"],
    "stage": "proposal",
}

VALID: Dict[str, Dict[str, Any]] = {
    "Instrument": INSTRUMENT, "Quote": QUOTE, "FXRate": FX_RATE, "OrderProposal": PROPOSAL, "Approval": APPROVAL,
    "Order": ORDER, "ExecutionReport": EXEC_REPORT, "Fill": FILL, "JournalEntry": JOURNAL, "EventEnvelope": EVENT,
    "PolicyDecision": POLICY_DECISION,
}


def mutate(base: Dict[str, Any], **changes: Any) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in changes.items():
        if value is ...:
            out.pop(key, None)
        else:
            out[key] = value
    return out


# layer: "schema" = JSON Schema alone must reject it (so TypeScript/Ajv rejects it too);
#        "semantic" = only the model's cross-field validation rejects it (documented gap in pure schema checks).
INVALID: List[Dict[str, Any]] = [
    {"name": "quote-missing-unit", "contract": "Quote", "layer": "schema",
     "reason": "quote_unit is required; units are never inferred from the symbol",
     "document": mutate(QUOTE, quote_unit=...)},
    {"name": "quote-unknown-field", "contract": "Quote", "layer": "schema",
     "reason": "unknown fields are rejected", "document": mutate(QUOTE, venue_hint="XLON")},
    {"name": "quote-crossed", "contract": "Quote", "layer": "semantic",
     "reason": "bid above ask", "document": mutate(QUOTE, bid="10420")},
    {"name": "order-live-mode-status", "contract": "Order", "layer": "schema",
     "reason": "status outside the enum", "document": mutate(ORDER, status="LIVE_SENT")},
    {"name": "order-quantity-not-decimal", "contract": "Order", "layer": "schema",
     "reason": "quantity must be a decimal string, not free text", "document": mutate(ORDER, quantity="lots")},
    {"name": "proposal-live-mode", "contract": "OrderProposal", "layer": "schema",
     "reason": "the only mode is OFFLINE_SIMULATION", "document": mutate(PROPOSAL, mode="LIVE")},
    {"name": "proposal-no-legs", "contract": "OrderProposal", "layer": "semantic",
     "reason": "a proposal needs at least one leg", "document": mutate(PROPOSAL, legs=[])},
    {"name": "proposal-smuggled-approval", "contract": "OrderProposal", "layer": "schema",
     "reason": "a proposal cannot carry its own approval", "document": mutate(PROPOSAL, approved=True)},
    {"name": "leg-limit-without-price", "contract": "OrderProposal", "layer": "semantic",
     "reason": "LIMIT leg without a limit price",
     "document": mutate(PROPOSAL, legs=[mutate(LEG, limit_price=None)])},
    {"name": "approval-by-agent", "contract": "Approval", "layer": "semantic",
     "reason": "approvals are never model-generated", "document": mutate(APPROVAL, approver_role="agent")},
    {"name": "approval-unknown-role", "contract": "Approval", "layer": "schema",
     "reason": "role outside the enum", "document": mutate(APPROVAL, approver_role="superuser")},
    {"name": "journal-unbalanced", "contract": "JournalEntry", "layer": "semantic",
     "reason": "postings do not balance per currency",
     "document": mutate(JOURNAL, postings=[
         {"account": "ASSET:CASH:GBP", "currency": "GBP", "amount": "-100.00"},
         {"account": "ASSET:CASH:USD", "currency": "USD", "amount": "126.50"}])},
    {"name": "event-version-zero", "contract": "EventEnvelope", "layer": "semantic",
     "reason": "aggregate_version starts at 1", "document": mutate(EVENT, aggregate_version=0)},
    {"name": "event-live-mode", "contract": "EventEnvelope", "layer": "schema",
     "reason": "the only mode is OFFLINE_SIMULATION", "document": mutate(EVENT, mode="LIVE")},
    {"name": "fx-missing-mid", "contract": "FXRate", "layer": "schema",
     "reason": "a missing rate is an error, never an implied 0 or 1", "document": mutate(FX_RATE, mid=...)},
    {"name": "fx-same-currency", "contract": "FXRate", "layer": "semantic",
     "reason": "base and quote must differ", "document": mutate(FX_RATE, quote="GBP")},
    {"name": "fill-number-amount", "contract": "Fill", "layer": "semantic",
     "reason": "a non-finite amount is not a valid decimal", "document": mutate(FILL, gross_amount="NaN")},
]


def build() -> Dict[str, str]:
    files: Dict[str, str] = {}
    for contract, document in sorted(VALID.items()):
        files[f"valid/{contract}.json"] = json.dumps({"contract": contract, "document": document}, indent=2) + "\n"
    for case in INVALID:
        files[f"invalid/{case['name']}.json"] = json.dumps(case, indent=2) + "\n"
    return files


def main() -> int:
    check = "--check" in sys.argv[1:]
    drift = []
    for relative, text in build().items():
        path = OUT / relative
        if check:
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                drift.append(relative)
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
    if drift:
        print(f"contract example drift: {drift}")
        return 1
    print(f"{len(VALID)} valid and {len(INVALID)} invalid contract examples {'verified' if check else 'written'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
