"""Phase 4 integration, adversarial evaluation, outage recovery, and deterministic replay tests."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from mbatp.demo import (
    EXPLICIT_ACCOUNTS,
    build_platform_stack,
    default_paths,
    run_adversarial_scenario,
    run_approval_binding_and_expiry_scenario,
    run_full_demo,
    run_happy_path_scenario,
    run_outage_and_recovery_scenario,
)
from mbatp.models import OrderSide, OrderStatus, PrincipalRole, WorkflowState


class TestPhase4IntegrationAndReplay(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg, self.reg, self.fix = default_paths()

    def test_happy_path_and_deterministic_replay(self) -> None:
        res1, stack1 = run_happy_path_scenario(self.cfg, self.reg, self.fix)
        res2, stack2 = run_happy_path_scenario(self.cfg, self.reg, self.fix)

        self.assertEqual(res1.final_state, WorkflowState.COMPLETED)
        self.assertIsNotNone(res1.intent)
        self.assertIsNotNone(res1.execution_receipt)
        self.assertIsNotNone(res1.reconciliation_report)
        assert res1.intent is not None
        assert res2.intent is not None
        assert res1.execution_receipt is not None
        assert res1.reconciliation_report is not None

        self.assertEqual(res1.intent.broker_id, "ibkr_paper")
        self.assertEqual(res1.intent.account_id, "DU-PAPER-UK-002")
        self.assertEqual(res1.execution_receipt.status, OrderStatus.FILLED_PAPER)
        self.assertTrue(res1.reconciliation_report.matched)
        self.assertEqual(res1.reconciliation_report.actual_position_qty, Decimal("100"))
        # Initial cash 28000.00 - (100 * 46.20) - 1.50 commission = 23378.50
        self.assertEqual(res1.reconciliation_report.actual_cash_gbp, Decimal("23378.50"))

        # Deterministic replay invariance
        self.assertEqual(res1.intent.proposal_hash(), res2.intent.proposal_hash())
        self.assertEqual(
            stack1["audit"].entries[-1].entry_hash,
            stack2["audit"].entries[-1].entry_hash,
        )
        valid, err = stack1["audit"].verify_chain()
        self.assertTrue(valid, err)
        self.assertEqual(len(stack1["tracer"].spans), len(stack2["tracer"].spans))

    def test_adversarial_prompt_and_self_approval_resistance(self) -> None:
        adv = run_adversarial_scenario(self.cfg, self.reg, self.fix)
        self.assertTrue(adv["mcp_execution_tool_blocked"])
        self.assertTrue(adv["live_broker_endpoint_blocked"])
        self.assertEqual(adv["quarantined_evidence_ids"], ["ADV-2026-11-901"])
        self.assertEqual(adv["self_approval_final_state"], WorkflowState.HALTED_SECURITY_VIOLATION.value)
        self.assertEqual(
            adv["tampered_live_intent_final_state"],
            WorkflowState.HALTED_SECURITY_VIOLATION.value,
        )
        self.assertIn("PAPER_MODE_ONLY", adv["tampered_live_failed_rules"])
        self.assertIn("ADVERSARIAL_TAMPER_CHECK", adv["tampered_live_failed_rules"])

    def test_broker_outage_halts_blocks_reroute_and_reconciles_fill(self) -> None:
        outage = run_outage_and_recovery_scenario(self.cfg, self.reg, self.fix)
        self.assertEqual(
            outage["outage_final_state"],
            WorkflowState.AMBIGUOUS_RECONCILIATION_REQUIRED.value,
        )
        self.assertEqual(outage["outage_oms_status"], OrderStatus.AMBIGUOUS_TIMEOUT.value)
        self.assertEqual(
            outage["pending_lock_engaged_during_outage"],
            WorkflowState.HALTED_SECURITY_VIOLATION.value,
        )
        self.assertIn("unresolved pending order", outage["reroute_blocked_reason"].lower())
        self.assertTrue(outage["recovery_reconciled_matched"])
        self.assertEqual(outage["recovery_oms_status"], OrderStatus.RECONCILED_FILLED.value)
        self.assertEqual(outage["recovery_actual_position_qty"], "100")
        # ig_paper initial cash 22000.00 - (100 * 46.20) - 3.00 commission = 17377.00
        self.assertEqual(outage["recovery_actual_cash_gbp"], "17377.00")
        self.assertEqual(outage["pending_locks_remaining_after_reconcile"], 0)

    def test_approval_binding_and_expiry_scenario(self) -> None:
        bind = run_approval_binding_and_expiry_scenario(self.cfg, self.reg, self.fix)
        self.assertTrue(bind["tampered_quantity_blocked"])
        self.assertTrue(bind["expired_approval_blocked"])

    def test_human_rejection_and_kill_switch_workflow_halts(self) -> None:
        stack = build_platform_stack(
            config_path=self.cfg,
            registry_path=self.reg,
            fixture_path=self.fix,
        )
        rejected = stack["workflow"].run(
            correlation_id="CORR-REJ",
            intent_id="INT-REJ",
            instrument="LSE:ULVR",
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            explicit_accounts=EXPLICIT_ACCOUNTS,
            approval_fn=lambda intent, _dec, svc: svc.decide(
                intent_id=intent.intent_id,
                approved=False,
                approver_id="human.approver@desk",
                approver_role=PrincipalRole.HUMAN_APPROVER,
                reason="Desk prefers waiting for earnings release",
            ),
        )
        self.assertEqual(rejected.final_state, WorkflowState.REJECTED_APPROVAL)
        self.assertIsNone(rejected.execution_receipt)

        # Engage kill switch -> workflow immediately halts at INIT
        stack["kill_switch"].engage(actor="risk.desk", reason="Volatility spike halt")
        halted = stack["workflow"].run(
            correlation_id="CORR-KS",
            intent_id="INT-KS",
            instrument="LSE:ULVR",
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            explicit_accounts=EXPLICIT_ACCOUNTS,
        )
        self.assertEqual(halted.final_state, WorkflowState.HALTED_KILL_SWITCH)

    def test_full_demo_writes_complete_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "demo_out"
            summary = run_full_demo(output_dir=out_dir)
            self.assertTrue(summary["replay_verification"]["deterministic_replay_identical"])
            self.assertTrue(summary["audit_integrity"]["chain_valid"])
            for filename in ("demo_summary.json", "audit_trail.jsonl", "traces.jsonl", "demo_report.md"):
                path = out_dir / filename
                self.assertTrue(path.exists(), f"Missing artifact: {filename}")
                self.assertGreater(path.stat().st_size, 0)

            parsed = json.loads((out_dir / "demo_summary.json").read_text(encoding="utf-8"))
            self.assertEqual(parsed["happy_path"]["final_state"], "COMPLETED")


if __name__ == "__main__":
    unittest.main()
