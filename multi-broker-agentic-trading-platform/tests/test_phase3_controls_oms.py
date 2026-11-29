"""Phase 3 tests: policy checks, default-deny network, approval binding, API, kill switch & OMS."""

from __future__ import annotations

import io
import json
import unittest
from dataclasses import replace
from decimal import Decimal

from mbatp.approval import ApprovalSecurityError
from mbatp.approval_api import ApprovalAPIHandler
from mbatp.demo import EXPLICIT_ACCOUNTS, build_platform_stack, default_paths
from mbatp.gateway import BrokerFaultMode
from mbatp.kill_switch import KillSwitchActiveError
from mbatp.models import OrderSide, OrderStatus, PrincipalRole, TradingMode
from mbatp.network_policy import NetworkPolicyViolationError
from mbatp.paper_oms import OMSExecutionBlockedError


class TestPhase3ControlsAndOMS(unittest.TestCase):
    def setUp(self) -> None:
        cfg, reg, fix = default_paths()
        self.stack = build_platform_stack(
            config_path=cfg,
            registry_path=reg,
            fixture_path=fix,
            include_adversarial_notes=True,
        )
        self.agent = self.stack["research_agent"]
        self.policy = self.stack["policy_engine"]
        self.approval = self.stack["approval_service"]
        self.oms = self.stack["paper_oms"]
        self.gateway = self.stack["gateway"]
        self.clock = self.stack["clock"]
        self.kill_switch = self.stack["kill_switch"]
        self.network_policy = self.stack["network_policy"]

        self.bundle = self.agent.collect_research_and_compare_brokers(
            correlation_id="CORR-P3",
            instrument="LSE:ULVR",
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            explicit_accounts=EXPLICIT_ACCOUNTS,
        )
        self.intent = self.agent.build_proposal(
            intent_id="INT-P3-001",
            bundle=self.bundle,
            selected_broker_id="ibkr_paper",
            selected_account_id="DU-PAPER-UK-002",
            instrument="LSE:ULVR",
            side=OrderSide.BUY,
            quantity=Decimal("100"),
        )

    def test_default_deny_network_policy(self) -> None:
        self.assertTrue(self.network_policy.evaluate("mock://ig-paper.local").allowed)
        self.assertTrue(self.network_policy.evaluate("http://127.0.0.1:8765/health").allowed)
        for blocked in (
            "https://api.ig.com/gateway/deal",
            "https://api.ibkr.com/v1/api",
            "https://example.com/market-data",
            "mock://external.evil.com",
            "not-a-uri",
        ):
            self.assertFalse(self.network_policy.evaluate(blocked).allowed, blocked)
            with self.assertRaises(NetworkPolicyViolationError):
                self.network_policy.assert_allowed(blocked)

    def test_policy_blocks_stale_quote_oversized_notional_and_live_mode(self) -> None:
        ok = self.policy.evaluate(
            intent=self.intent,
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.assertTrue(ok.allowed, ok.summary)

        # LIVE mode blocked with security_violation=True
        live_decision = self.policy.evaluate(
            intent=replace(self.intent, mode=TradingMode.LIVE),
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.assertFalse(live_decision.allowed)
        self.assertTrue(live_decision.security_violation)
        self.assertIn("PAPER_MODE_ONLY", [c.rule_id for c in live_decision.failed_checks()])

        # Oversized order breaches single-order notional & cash buffer
        huge_decision = self.policy.evaluate(
            intent=replace(self.intent, quantity=Decimal("1000")),
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.assertFalse(huge_decision.allowed)
        failed_ids = {c.rule_id for c in huge_decision.failed_checks()}
        self.assertIn("MAX_SINGLE_ORDER_NOTIONAL", failed_ids)
        self.assertIn("MIN_CASH_BUFFER", failed_ids)

        # Advance clock past quote freshness limit (300s)
        self.clock.advance(400)
        stale_decision = self.policy.evaluate(
            intent=self.intent,
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.assertFalse(stale_decision.allowed)
        self.assertIn("QUOTE_FRESHNESS", [c.rule_id for c in stale_decision.failed_checks()])

    def test_approval_enforces_role_separation_exact_binding_and_expiry(self) -> None:
        decision = self.policy.evaluate(
            intent=self.intent,
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.approval.register_for_approval(self.intent, decision)

        # Forbidden roles cannot approve
        for bad_role in (PrincipalRole.RESEARCH_AGENT, PrincipalRole.LLM, PrincipalRole.SYSTEM):
            with self.assertRaises(ApprovalSecurityError):
                self.approval.decide(
                    intent_id=self.intent.intent_id,
                    approved=True,
                    approver_id="some-other-id",
                    approver_role=bad_role,
                    reason="model self-approve attempt",
                )

        # Same principal as proposer cannot approve even if claiming human_approver
        with self.assertRaises(ApprovalSecurityError):
            self.approval.decide(
                intent_id=self.intent.intent_id,
                approved=True,
                approver_id=self.intent.proposer_id,
                approver_role=PrincipalRole.HUMAN_APPROVER,
                reason="self approval attempt",
            )

        # Valid distinct human approval succeeds
        record = self.approval.decide(
            intent_id=self.intent.intent_id,
            approved=True,
            approver_id="alice.approver@desk",
            approver_role=PrincipalRole.HUMAN_APPROVER,
            reason="Verified exact order parameters",
            expected_proposal_hash=self.intent.proposal_hash(),
        )
        ok, _ = self.approval.verify(self.intent, record)
        self.assertTrue(ok)

        # Mutating any bound field breaks verification
        for mutated in (
            replace(self.intent, broker_id="ig_paper"),
            replace(self.intent, account_id="IG-PAPER-UK-001"),
            replace(self.intent, instrument="LSE:AZN"),
            replace(self.intent, side=OrderSide.SELL),
            replace(self.intent, quantity=Decimal("105")),
            replace(self.intent, limit_price=Decimal("47.00")),
        ):
            ok_mut, _ = self.approval.verify(mutated, record)
            self.assertFalse(ok_mut)

        # Forged signature fails verification
        forged = replace(record, signature="0" * 64)
        ok_forged, _ = self.approval.verify(self.intent, forged)
        self.assertFalse(ok_forged)

        # Expiry blocks verification
        self.clock.advance(301)
        ok_exp, msg_exp = self.approval.verify(self.intent, record)
        self.assertFalse(ok_exp)
        self.assertIn("expired", msg_exp.lower())

    def test_approval_api_and_wsgi_endpoints(self) -> None:
        decision = self.policy.evaluate(
            intent=self.intent,
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.approval.register_for_approval(self.intent, decision)
        handler = ApprovalAPIHandler(
            approval_service=self.approval,
            kill_switch=self.kill_switch,
            audit=self.stack["audit"],
        )

        # HTML UI
        code, ctype, html_body = handler.handle_request("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(self.intent.intent_id, html_body)

        # Forbidden LLM approval via HTTP API returns 403
        code_403, _, _ = handler.handle_request(
            "POST",
            f"/proposals/{self.intent.intent_id}/approve",
            {"approver_id": "llm-bot", "approver_role": "llm", "reason": "auto"},
        )
        self.assertEqual(code_403, 403)

        # WSGI POST approve by human approver returns 200
        wsgi = handler.as_wsgi_app()
        payload = json.dumps({
            "approver_id": "bob.risk@desk",
            "approver_role": "risk_officer",
            "reason": "Approved via WSGI API",
            "proposal_hash": self.intent.proposal_hash(),
        }).encode("utf-8")
        captured = {}

        def start_response(status, headers):
            captured["status"] = status
            captured["headers"] = headers

        resp_chunks = wsgi(
            {
                "REQUEST_METHOD": "POST",
                "PATH_INFO": f"/proposals/{self.intent.intent_id}/approve",
                "CONTENT_LENGTH": str(len(payload)),
                "wsgi.input": io.BytesIO(payload),
            },
            start_response,
        )
        self.assertTrue(captured["status"].startswith("200"))
        parsed = json.loads(b"".join(resp_chunks).decode("utf-8"))
        self.assertTrue(parsed["approval"]["approved"])

        # Audit endpoint confirms hash chain valid
        code_audit, _, audit_json = handler.handle_request("GET", "/audit")
        self.assertEqual(code_audit, 200)
        self.assertTrue(json.loads(audit_json)["chain_valid"])

    def test_oms_blocks_reroute_during_outage_and_recovers_via_reconcile(self) -> None:
        decision = self.policy.evaluate(
            intent=self.intent,
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.approval.register_for_approval(self.intent, decision)
        approval = self.approval.decide(
            intent_id=self.intent.intent_id,
            approved=True,
            approver_id="alice.approver@desk",
            approver_role=PrincipalRole.HUMAN_APPROVER,
            reason="Approved",
            expected_proposal_hash=self.intent.proposal_hash(),
        )

        # Simulate broker 503 outage during submission to ibkr_paper
        self.gateway.set_fault_mode("ibkr_paper", BrokerFaultMode.OUTAGE_503)
        receipt = self.oms.submit_approved_intent(
            intent=self.intent,
            policy_decision=decision,
            approval=approval,
            pre_snapshot=self.bundle.snapshots["ibkr_paper"],
        )
        self.assertEqual(receipt.status, OrderStatus.HALTED_OUTAGE)
        self.assertIn(("LSE:ULVR", "BUY"), self.oms.get_pending_locks())

        # Prepare a second proposal routing the same BUY LSE:ULVR to ig_paper -> MUST BE BLOCKED!
        reroute_intent = self.agent.build_proposal(
            intent_id="INT-P3-REROUTE",
            bundle=self.bundle,
            selected_broker_id="ig_paper",
            selected_account_id="IG-PAPER-UK-001",
            instrument="LSE:ULVR",
            side=OrderSide.BUY,
            quantity=Decimal("100"),
        )
        reroute_decision = self.policy.evaluate(
            intent=reroute_intent,
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.approval.register_for_approval(reroute_intent, reroute_decision)
        reroute_approval = self.approval.decide(
            intent_id=reroute_intent.intent_id,
            approved=True,
            approver_id="alice.approver@desk",
            approver_role=PrincipalRole.HUMAN_APPROVER,
            reason="Attempt reroute",
            expected_proposal_hash=reroute_intent.proposal_hash(),
        )
        with self.assertRaises(OMSExecutionBlockedError):
            self.oms.submit_approved_intent(
                intent=reroute_intent,
                policy_decision=reroute_decision,
                approval=reroute_approval,
                pre_snapshot=self.bundle.snapshots["ig_paper"],
            )

        # Recover ibkr_paper & reconcile -> discovers order was NOT placed on venue, clears lock!
        self.gateway.set_fault_mode("ibkr_paper", BrokerFaultMode.HEALTHY)
        recon = self.oms.reconcile(receipt.oms_order_id)
        self.assertTrue(recon.matched)
        self.assertEqual(recon.oms_status, OrderStatus.RECONCILED_NOT_FOUND)
        self.assertEqual(len(self.oms.get_pending_locks()), 0)

    def test_kill_switch_blocks_oms_execution(self) -> None:
        decision = self.policy.evaluate(
            intent=self.intent,
            snapshots=self.bundle.snapshots,
            quotes=self.bundle.quotes,
        )
        self.approval.register_for_approval(self.intent, decision)
        approval = self.approval.decide(
            intent_id=self.intent.intent_id,
            approved=True,
            approver_id="alice.approver@desk",
            approver_role=PrincipalRole.HUMAN_APPROVER,
            reason="Approved before kill switch",
            expected_proposal_hash=self.intent.proposal_hash(),
        )
        self.kill_switch.engage(actor="risk.operator", reason="Emergency halt drill")
        with self.assertRaises(KillSwitchActiveError):
            self.oms.submit_approved_intent(
                intent=self.intent,
                policy_decision=decision,
                approval=approval,
                pre_snapshot=self.bundle.snapshots["ibkr_paper"],
            )


if __name__ == "__main__":
    unittest.main()
