"""Phase 2 tests: deterministic limits, approvals, stale data, kill switches, and persistence."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from compliance_agent.domain.models import Decision, OrderIntent, parse_utc_timestamp
from compliance_agent.domain.shared_events import load_shared_control_events
from compliance_agent.services.compliance_service import ComplianceActionError
from compliance_agent.services.evidence_pack import build_default_service


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CLOCK = parse_utc_timestamp("2026-11-28T10:00:00Z")


def _clean_order(**overrides: object) -> OrderIntent:
    base = {
        "client_order_id": "ORD-TEST-001",
        "correlation_id": "CORR-TEST-001",
        "strategy_id": "STRAT-FTSE-MOM",
        "strategy_version": "1.2.0",
        "instrument": "AZN.L",
        "side": "BUY",
        "quantity": "500",
        "limit_price": "110.50",
        "currency": "GBP",
        "submitted_at_utc": "2026-11-28T09:59:58Z",
        "execution_mode": "PAPER",
        "trader_note": "Standard paper test order.",
    }
    base.update(overrides)
    return OrderIntent.from_dict(base)


class TestPhase2ControlsAndPersistence(unittest.TestCase):
    def setUp(self) -> None:
        self.service = build_default_service(PROJECT_ROOT, db_path=":memory:")

    def test_clean_order_passes_and_writes_audit_with_policy_and_actor(self) -> None:
        bundle = self.service.evaluate_order(_clean_order(), now_utc=CLOCK)
        self.assertEqual(bundle.evaluation.decision, Decision.PASS)
        self.assertIsNone(bundle.queue_item)
        audits = self.service.store.list_audit_records(case_id=bundle.evaluation.case_id)
        self.assertEqual(len(audits), 1)
        self.assertEqual(audits[0].policy_version, "2026.1.0")
        self.assertTrue(audits[0].reviewer_identity)

    def test_missing_control_evidence_never_returns_pass(self) -> None:
        # 1. Missing required order field (correlation_id / quantity) -> BLOCK
        res_missing_field = self.service.evaluate_order(
            _clean_order(client_order_id="ORD-MISS-1", quantity=None),
            now_utc=CLOCK,
        )
        self.assertIn(res_missing_field.evaluation.decision, {Decision.REVIEW, Decision.BLOCK})
        self.assertEqual(res_missing_field.evaluation.decision, Decision.BLOCK)

        # 2. Missing market quote -> BLOCK
        res_missing_quote = self.service.evaluate_order(
            _clean_order(client_order_id="ORD-MISS-2", instrument="NO_QUOTE.L"),
            now_utc=CLOCK,
        )
        self.assertEqual(res_missing_quote.evaluation.decision, Decision.BLOCK)

        # 3. Unavailable risk store exposure -> BLOCK (fail closed)
        res_outage = self.service.evaluate_order(
            _clean_order(client_order_id="ORD-MISS-3"),
            now_utc=CLOCK,
            simulate_risk_store_unavailable=True,
        )
        self.assertEqual(res_outage.evaluation.decision, Decision.BLOCK)

        # 4. Strategy with PENDING_EVIDENCE / missing QA test signoff -> REVIEW (never PASS)
        res_pending_strat = self.service.evaluate_order(
            _clean_order(
                client_order_id="ORD-MISS-4",
                strategy_id="STRAT-PENDING-EVID",
                strategy_version="0.9.0",
                quantity="100",
            ),
            now_utc=CLOCK,
        )
        self.assertEqual(res_pending_strat.evaluation.decision, Decision.REVIEW)

        # 5. Naive timestamp (no UTC timezone) -> BLOCK
        res_naive_ts = self.service.evaluate_order(
            _clean_order(
                client_order_id="ORD-MISS-5",
                submitted_at_utc="2026-11-28T09:59:58",
            ),
            now_utc=CLOCK,
        )
        self.assertEqual(res_naive_ts.evaluation.decision, Decision.BLOCK)

    def test_limits_daily_cap_stale_data_and_approvals(self) -> None:
        # Expired strategy approval -> BLOCK
        res_exp = self.service.evaluate_order(
            _clean_order(
                client_order_id="ORD-EXP-1",
                strategy_id="STRAT-EXPIRED",
                strategy_version="1.0.0",
                instrument="BP.L",
                limit_price="4.52",
            ),
            now_utc=CLOCK,
        )
        self.assertEqual(res_exp.evaluation.decision, Decision.BLOCK)

        # Version mismatch -> BLOCK
        res_ver = self.service.evaluate_order(
            _clean_order(client_order_id="ORD-VER-1", strategy_version="9.9.9"),
            now_utc=CLOCK,
        )
        self.assertEqual(res_ver.evaluation.decision, Decision.BLOCK)

        # Stale data (VOD.L quote is 95s old) -> BLOCK
        res_stale = self.service.evaluate_order(
            _clean_order(
                client_order_id="ORD-STALE-1",
                strategy_id="STRAT-FTSE-MR",
                strategy_version="2.0.1",
                instrument="VOD.L",
                quantity="100",
                limit_price="0.72",
            ),
            now_utc=CLOCK,
        )
        self.assertEqual(res_stale.evaluation.decision, Decision.BLOCK)

        # Cumulative daily notional cap on STRAT-FTSE-MR (cap GBP 600,000; single order cap GBP 200,000)
        for i in range(3):
            b = self.service.evaluate_order(
                _clean_order(
                    client_order_id=f"ORD-CAP-{i}",
                    correlation_id=f"CORR-CAP-{i}",
                    strategy_id="STRAT-FTSE-MR",
                    strategy_version="2.0.1",
                    instrument="SHEL.L",
                    quantity="6000",
                    limit_price="26.40",  # 158,400 each -> 3 orders = 475,200 (<= 600k)
                ),
                now_utc=CLOCK,
            )
            self.assertIn(b.evaluation.decision, {Decision.PASS, Decision.REVIEW})

        # Push cumulative passed notional over GBP 600,000 -> BLOCK on RULE-LIM-003
        # Ensure we use clean PASS orders (below 85% of 200k = 170k; 158.4k is 79.2%, 3rd pushes daily to 79.2%)
        # 4th order of 158,400 pushes daily to 633,600 > 600,000 -> BLOCK
        b4 = self.service.evaluate_order(
            _clean_order(
                client_order_id="ORD-CAP-OVER",
                correlation_id="CORR-CAP-OVER",
                strategy_id="STRAT-FTSE-MR",
                strategy_version="2.0.1",
                instrument="SHEL.L",
                quantity="6000",
                limit_price="26.40",
            ),
            now_utc=CLOCK,
        )
        self.assertEqual(b4.evaluation.decision, Decision.BLOCK)
        triggered_ids = {r.rule_id for r in b4.evaluation.triggered_rules}
        self.assertIn("RULE-LIM-003", triggered_ids)

    def test_duplicate_retry_reconciliation_guard(self) -> None:
        first = self.service.evaluate_order(_clean_order(client_order_id="ORD-DUP-1"), now_utc=CLOCK)
        self.assertEqual(first.evaluation.decision, Decision.PASS)

        # Retry without reconciliation token -> BLOCK
        dup = self.service.evaluate_order(_clean_order(client_order_id="ORD-DUP-1"), now_utc=CLOCK)
        self.assertEqual(dup.evaluation.decision, Decision.BLOCK)
        self.assertIn("RULE-REC-001", {r.rule_id for r in dup.evaluation.triggered_rules})

        # Retry WITH explicit reconciled_retry_token -> PASS
        reconciled = self.service.evaluate_order(
            _clean_order(client_order_id="ORD-DUP-1", reconciled_retry_token="RECON-2026-991"),
            now_utc=CLOCK,
        )
        self.assertEqual(reconciled.evaluation.decision, Decision.PASS)

    def test_kill_switch_and_project27_shared_events_and_sqlite_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = str(Path(tmpdir) / "compliance.db")
            svc1 = build_default_service(PROJECT_ROOT, db_path=db_file)

            # Ingest Project 27 shared control event activating halt on STRAT-FTSE-MR
            events = load_shared_control_events(PROJECT_ROOT / "fixtures" / "shared_control_events.json")
            svc1.ingest_shared_control_event(events[0])

            # Re-open fresh service on same SQLite file to verify persistence
            svc2 = build_default_service(PROJECT_ROOT, db_path=db_file)
            halted = svc2.evaluate_order(
                _clean_order(
                    client_order_id="ORD-KS-1",
                    strategy_id="STRAT-FTSE-MR",
                    strategy_version="2.0.1",
                    instrument="SHEL.L",
                    quantity="500",
                    limit_price="26.40",
                ),
                now_utc=CLOCK,
            )
            self.assertEqual(halted.evaluation.decision, Decision.BLOCK)
            self.assertIn("RULE-KS-001", {r.rule_id for r in halted.evaluation.triggered_rules})

            # Unauthorized junior role cannot clear kill switch
            with self.assertRaises(ComplianceActionError):
                svc2.set_kill_switch(
                    scope="STRAT-FTSE-MR",
                    active=False,
                    operator_identity="analyst:bob",
                    operator_role="compliance_analyst",
                    reason="Trying to resume without senior sign-off",
                )

            # Authorized shared clear event resumes strategy
            svc2.ingest_shared_control_event(events[1], operator_role="head_of_compliance")
            resumed = svc2.evaluate_order(
                _clean_order(
                    client_order_id="ORD-KS-2",
                    strategy_id="STRAT-FTSE-MR",
                    strategy_version="2.0.1",
                    instrument="SHEL.L",
                    quantity="500",
                    limit_price="26.40",
                ),
                now_utc=CLOCK,
            )
            self.assertEqual(resumed.evaluation.decision, Decision.PASS)

            # Every audit record persisted in DB has policy_version & reviewer_identity
            audits = svc2.store.list_audit_records()
            self.assertGreaterEqual(len(audits), 4)
            for rec in audits:
                self.assertTrue(rec.policy_version)
                self.assertTrue(rec.reviewer_identity)


if __name__ == "__main__":
    unittest.main()
