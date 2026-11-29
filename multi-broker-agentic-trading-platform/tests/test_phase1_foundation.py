"""Phase 1 tests: deterministic state machine, exact models, audit chain, and tracing."""

from __future__ import annotations

import json
import tempfile
import unittest
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from mbatp.audit import AuditTrail, redact_sensitive
from mbatp.clock import Clock, parse_utc
from mbatp.models import (
    OrderSide,
    OrderType,
    PaperOrderIntent,
    PrincipalRole,
    TradingMode,
    compute_proposal_hash,
    to_decimal,
)
from mbatp.state_machine import InvalidStateTransitionError, WorkflowStateMachine
from mbatp.models import WorkflowState
from mbatp.tracing import Tracer


def _sample_intent() -> PaperOrderIntent:
    return PaperOrderIntent(
        intent_id="INT-001",
        correlation_id="CORR-001",
        mode=TradingMode.PAPER,
        broker_id="ibkr_paper",
        account_id="DU-PAPER-UK-002",
        instrument="LSE:ULVR",
        side=OrderSide.BUY,
        quantity=Decimal("100"),
        order_type=OrderType.LIMIT,
        limit_price=Decimal("46.20"),
        currency="GBP",
        proposer_id="research-agent-v1",
        proposer_role=PrincipalRole.RESEARCH_AGENT,
        created_utc="2026-11-28T14:30:00Z",
        expires_utc="2026-11-28T14:35:00Z",
        quote_timestamp_utc="2026-11-28T14:29:50Z",
        evidence_ids=("RES-2026-11-001",),
        rationale="Defensive UK staples diversification",
        config_version="1.0.0",
        policy_version="2026.11.v1",
    )


class TestPhase1Foundation(unittest.TestCase):
    def test_state_machine_happy_path_transitions(self) -> None:
        clock = Clock.from_iso("2026-11-28T14:30:00Z")
        sm = WorkflowStateMachine(correlation_id="CORR-1", clock=clock)
        sequence = [
            WorkflowState.RESEARCH,
            WorkflowState.PROPOSAL,
            WorkflowState.POLICY,
            WorkflowState.APPROVAL,
            WorkflowState.SIMULATED_EXECUTION,
            WorkflowState.RECONCILE,
            WorkflowState.COMPLETED,
        ]
        for state in sequence:
            sm.transition(state, f"enter {state.value}")
        self.assertEqual(sm.state, WorkflowState.COMPLETED)
        self.assertTrue(sm.is_terminal)
        self.assertEqual(len(sm.history), len(sequence))

    def test_state_machine_blocks_execution_bypass_jumps(self) -> None:
        clock = Clock.from_iso("2026-11-28T14:30:00Z")
        sm = WorkflowStateMachine(correlation_id="CORR-BYPASS", clock=clock)
        sm.transition(WorkflowState.RESEARCH, "start research")

        with self.assertRaises(InvalidStateTransitionError):
            sm.transition(WorkflowState.SIMULATED_EXECUTION, "illegal jump from research")

        sm.transition(WorkflowState.PROPOSAL, "emit proposal")
        with self.assertRaises(InvalidStateTransitionError):
            sm.transition(WorkflowState.SIMULATED_EXECUTION, "illegal jump skipping policy & approval")

        sm.transition(WorkflowState.POLICY, "run policy")
        with self.assertRaises(InvalidStateTransitionError):
            sm.transition(WorkflowState.SIMULATED_EXECUTION, "illegal jump skipping human approval")

    def test_decimal_and_utc_clock_validation(self) -> None:
        self.assertEqual(to_decimal("46.20"), Decimal("46.20"))
        with self.assertRaises(ValueError):
            to_decimal(46.20)  # float rejected
        with self.assertRaises(ValueError):
            to_decimal(True)
        with self.assertRaises(ValueError):
            parse_utc("2026-11-28T14:30:00")  # naive timestamp rejected

        clock = Clock.from_iso("2026-11-28T14:30:00Z")
        clock.advance(60)
        self.assertEqual(clock.now_iso(), "2026-11-28T14:31:00Z")

    def test_proposal_hash_binds_exact_fields(self) -> None:
        base = _sample_intent()
        base_hash = compute_proposal_hash(base)
        self.assertEqual(base_hash, base.proposal_hash())

        mutations = [
            replace(base, broker_id="ig_paper"),
            replace(base, account_id="IG-PAPER-UK-001"),
            replace(base, instrument="LSE:AZN"),
            replace(base, side=OrderSide.SELL),
            replace(base, quantity=Decimal("101")),
            replace(base, limit_price=Decimal("46.21")),
            replace(base, mode=TradingMode.DEMO),
            replace(base, expires_utc="2026-11-28T14:40:00Z"),
        ]
        for mutated in mutations:
            self.assertNotEqual(base_hash, compute_proposal_hash(mutated))

    def test_audit_trail_hash_chain_tamper_detection_and_redaction(self) -> None:
        clock = Clock.from_iso("2026-11-28T14:30:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "audit.jsonl"
            audit = AuditTrail(clock=clock, config_version="1.0.0", jsonl_path=log_path)
            audit.append(
                correlation_id="CORR-1",
                event_type="TEST_EVENT",
                actor="tester",
                payload={
                    "api_key": "super-secret-value",
                    "note": "Authorization Bearer abcdef1234567890",
                    "safe_field": "ok",
                },
            )
            audit.append(
                correlation_id="CORR-1",
                event_type="TEST_EVENT_2",
                actor="tester",
                payload={"step": 2},
            )

            valid, err = audit.verify_chain()
            self.assertTrue(valid, err)
            self.assertEqual(audit.entries[0].payload["api_key"], "[REDACTED]")
            self.assertIn("[REDACTED]", audit.entries[0].payload["note"])
            self.assertNotIn("super-secret-value", log_path.read_text(encoding="utf-8"))

            # Tamper persisted JSONL and reload -> chain verification must fail
            lines = log_path.read_text(encoding="utf-8").splitlines()
            tampered = json.loads(lines[0])
            tampered["payload"]["safe_field"] = "mutated"
            lines[0] = json.dumps(tampered)
            log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

            reloaded = AuditTrail(clock=clock, config_version="1.0.0", jsonl_path=log_path)
            valid2, err2 = reloaded.verify_chain()
            self.assertFalse(valid2)
            self.assertIn("Tampered", err2 or "")

        cleaned = redact_sensitive({"token": "tok_abcdefghijklm1234", "x": "sk_1234567890abcdef"})
        self.assertEqual(cleaned["token"], "[REDACTED]")
        self.assertEqual(cleaned["x"], "[REDACTED]")

    def test_tracer_records_parent_child_spans_and_exports(self) -> None:
        clock = Clock.from_iso("2026-11-28T14:30:00Z")
        tracer = Tracer(service_name="mbatp-test", clock=clock)
        with tracer.span("parent", correlation_id="CORR-T1") as parent:
            with tracer.span("child", correlation_id="CORR-T1", attributes={"api_key": "hidden"}) as child:
                self.assertEqual(child.parent_span_id, parent.span_id)
                self.assertEqual(child.attributes["api_key"], "[REDACTED]")

        self.assertEqual(len(tracer.spans), 2)
        with tempfile.TemporaryDirectory() as tmp:
            out = tracer.export_jsonl(Path(tmp) / "traces.jsonl")
            lines = out.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 2)


if __name__ == "__main__":
    unittest.main()
