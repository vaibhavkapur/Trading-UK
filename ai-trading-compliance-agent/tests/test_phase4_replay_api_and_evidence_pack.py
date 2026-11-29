"""Phase 4 tests: 10-order replay, compliance evidence pack export, and REST API integration."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from compliance_agent.api.handlers import ComplianceApiRouter
from compliance_agent.services.evidence_pack import (
    build_default_service,
    export_evidence_pack,
    run_synthetic_replay,
)


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase4ReplayEvidencePackAndApi(unittest.TestCase):
    def test_ten_order_synthetic_replay_and_evidence_pack_export(self) -> None:
        service = build_default_service(PROJECT_ROOT, db_path=":memory:")
        report = run_synthetic_replay(
            service=service,
            orders_path=PROJECT_ROOT / "fixtures" / "synthetic_orders.json",
            include_reviewer_demo=True,
            include_failure_recovery_drill=True,
        )

        self.assertEqual(report.total_orders, 10)
        self.assertEqual(report.expected_match_count, 10)
        self.assertEqual(report.counts_by_decision["PASS"], 2)
        self.assertEqual(report.counts_by_decision["REVIEW"], 2)
        self.assertEqual(report.counts_by_decision["BLOCK"], 6)
        self.assertTrue(report.audit_integrity_verified)
        self.assertTrue(report.failure_recovery_drill["passed"])

        with tempfile.TemporaryDirectory() as tmpdir:
            md_path, json_path = export_evidence_pack(service, report, Path(tmpdir))
            md_text = md_path.read_text(encoding="utf-8")
            pack = json.loads(json_path.read_text(encoding="utf-8"))

            self.assertIn("REGULATORY SCOPE LIMITATIONS", md_text)
            self.assertIn("does NOT constitute legal advice", md_text)
            self.assertIn("ORD-20261128-001", md_text)
            self.assertIn("ORD-20261128-009", md_text)
            self.assertIn("FCA-ALGO-RISK", md_text)

            self.assertEqual(pack["replay_summary"]["total_orders"], 10)
            self.assertEqual(pack["policy_catalogue"]["policy_version"], "2026.1.0")
            self.assertTrue(pack["replay_summary"]["audit_integrity_verified"])
            self.assertGreaterEqual(len(pack["audit_history"]), 10)
            for audit in pack["audit_history"]:
                self.assertTrue(audit["policy_version"])
                self.assertTrue(audit["reviewer_identity"])

    def test_api_router_end_to_end_and_error_paths(self) -> None:
        service = build_default_service(PROJECT_ROOT, db_path=":memory:")
        router = ComplianceApiRouter(service)

        status, health = router.dispatch("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["policy_version"], "2026.1.0")

        status, policies = router.dispatch("GET", "/v1/policies")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(policies["rules"]), 10)

        # Evaluate a near-threshold REVIEW order via API
        status, eval_resp = router.dispatch(
            "POST",
            "/v1/evaluate",
            body={
                "evaluation_clock_utc": "2026-11-28T10:00:00Z",
                "order": {
                    "client_order_id": "ORD-API-001",
                    "correlation_id": "CORR-API-001",
                    "strategy_id": "STRAT-FTSE-MOM",
                    "strategy_version": "1.2.0",
                    "instrument": "BARC.L",
                    "side": "BUY",
                    "quantity": "9000",
                    "limit_price": "24.50",
                    "currency": "GBP",
                    "submitted_at_utc": "2026-11-28T09:59:59Z",
                    "execution_mode": "PAPER",
                },
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(eval_resp["evaluation"]["decision"], "REVIEW")
        case_id = eval_resp["evaluation"]["case_id"]

        # Queue contains the case
        status, queue_resp = router.dispatch("GET", "/v1/queue", query={"status": "PENDING"})
        self.assertEqual(status, 200)
        self.assertEqual(queue_resp["count"], 1)

        # Invalid review action -> 400
        status, err = router.dispatch(
            "POST",
            f"/v1/cases/{case_id}/review",
            body={"action": "INVALID_ACTION", "reviewer_identity": "analyst:a", "reason": "long enough"},
        )
        self.assertEqual(status, 400)
        self.assertIn("Invalid review action", err["error"])

        # Valid human review override -> 200
        status, review_resp = router.dispatch(
            "POST",
            f"/v1/cases/{case_id}/review",
            body={
                "action": "OVERRIDE_ALLOW",
                "reviewer_identity": "analyst:m.khan",
                "reviewer_role": "compliance_analyst",
                "reason": "Confirmed intraday risk headroom via UK desk blotter.",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(review_resp["queue_item"]["status"], "OVERRIDDEN")

        # Unknown case -> 404
        status, _ = router.dispatch("GET", "/v1/cases/CASE-DOES-NOT-EXIST")
        self.assertEqual(status, 404)

        # Kill switch endpoint -> 200
        status, ks_resp = router.dispatch(
            "POST",
            "/v1/kill-switch",
            body={
                "scope": "GLOBAL",
                "active": True,
                "operator_identity": "ops:k.turner",
                "operator_role": "compliance_officer",
                "reason": "API integration test global halt",
            },
        )
        self.assertEqual(status, 200)
        self.assertTrue(ks_resp["kill_switch"]["active"])

        # Audit endpoint returns full trail
        status, audit_resp = router.dispatch("GET", "/v1/audit")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(audit_resp["count"], 3)


if __name__ == "__main__":
    unittest.main()
