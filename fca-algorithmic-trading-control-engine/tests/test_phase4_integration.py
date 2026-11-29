from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from fca_control_engine.adapters.http_api import ControlAPIHandler
from fca_control_engine.application.evidence import (
    build_evidence_pack,
    export_evidence_pack,
    verify_evidence_pack_file,
)
from fca_control_engine.application.replay import run_incident_drill, run_order_replay
from fca_control_engine.cli import bootstrap_engine, main as cli_main

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestPhase4IntegrationReportingAndDemo(unittest.TestCase):
    def test_full_replay_incident_drill_and_evidence_pack_verification(self) -> None:
        engine, market_data, store = bootstrap_engine(PROJECT_ROOT)
        try:
            replay = run_order_replay(engine, PROJECT_ROOT / "fixtures" / "synthetic_orders.json")
            self.assertEqual(replay["total_orders"], 10)
            self.assertEqual(replay["status_counts"].get("APPROVED"), 3)
            self.assertEqual(replay["status_counts"].get("REJECTED"), 6)
            self.assertEqual(replay["status_counts"].get("BLOCKED_FAIL_CLOSED"), 1)

            by_scenario = {r["scenario"]: r for r in replay["results"]}
            self.assertEqual(by_scenario["valid_baseline_order_1"]["status"], "APPROVED")
            self.assertEqual(by_scenario["valid_baseline_order_2"]["status"], "APPROVED")
            self.assertIn("ORDER_SIZE_LIMIT_EXCEEDED", by_scenario["oversized_quantity_and_notional"]["failed_codes"])
            self.assertIn("PRICE_COLLAR_BREACHED", by_scenario["price_collar_breach"]["failed_codes"])
            self.assertIn("INSTRUMENT_RESTRICTED", by_scenario["restricted_instrument_block"]["failed_codes"])
            self.assertIn("STALE_MARKET_DATA", by_scenario["stale_market_data_block"]["failed_codes"])
            self.assertIn("STRATEGY_NOT_APPROVED", by_scenario["unapproved_strategy_block"]["failed_codes"])
            self.assertEqual(by_scenario["rapid_fire_burst_1"]["status"], "APPROVED")
            self.assertIn(
                "STRATEGY_MESSAGE_RATE_EXCEEDED", by_scenario["rapid_fire_burst_2_rate_exceeded"]["failed_codes"]
            )
            self.assertIn(
                "STRATEGY_MESSAGE_RATE_EXCEEDED", by_scenario["rapid_fire_burst_3_rate_exceeded"]["failed_codes"]
            )

            drill = run_incident_drill(engine, PROJECT_ROOT / "fixtures" / "incident_drill.json", market_data=market_data)
            self.assertTrue(drill["all_expectations_met"])
            self.assertEqual(drill["steps_executed"], 9)

            pack = build_evidence_pack(
                engine=engine,
                replay_summary=replay,
                incident_drill=drill,
                test_results={"suite": "phase4_integration", "status": "PASS"},
            )
            self.assertTrue(pack["audit_integrity"]["chain_verified"])
            self.assertGreaterEqual(pack["audit_integrity"]["event_count"], 18)
            self.assertGreaterEqual(len(pack["alerts"]), 6)

            with tempfile.TemporaryDirectory() as tmpdir:
                out_file = Path(tmpdir) / "evidence_pack.json"
                export_evidence_pack(pack, out_file)
                ok, msg = verify_evidence_pack_file(out_file)
                self.assertTrue(ok, msg)

                # Tamper detection: alter a single audit payload field and verify rejection
                tampered = json.loads(out_file.read_text(encoding="utf-8"))
                tampered["audit_events"][0]["actor"] = "tampered@evil.local"
                tampered_file = Path(tmpdir) / "tampered_evidence_pack.json"
                tampered_file.write_text(json.dumps(tampered), encoding="utf-8")
                ok_tampered, _ = verify_evidence_pack_file(tampered_file)
                self.assertFalse(ok_tampered)
        finally:
            store.close()

    def test_http_api_routes_and_error_handling(self) -> None:
        engine, _, store = bootstrap_engine(PROJECT_ROOT)
        try:
            handler = ControlAPIHandler(engine)
            code, health = handler.handle("GET", "/health")
            self.assertEqual(code, 200)
            self.assertTrue(health["risk_store_healthy"])

            code, policies = handler.handle("GET", "/v1/policies")
            self.assertEqual(code, 200)
            self.assertEqual(policies["active_policy_version"], "2026.01.0-v1")

            code, decision = handler.handle(
                "POST",
                "/v1/intents",
                {
                    "intent_id": "API-001",
                    "idempotency_key": "IDEMP-API-001",
                    "correlation_id": "CORR-API-001",
                    "strategy_id": "UK-EQ-MM-01",
                    "instrument": "AZN.L",
                    "side": "BUY",
                    "quantity": "20",
                    "limit_price": "115.00",
                    "currency": "GBP",
                    "timestamp_utc": "2026-03-10T09:30:00Z",
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(decision["status"], "APPROVED")

            # Invalid intent returns 400
            code, bad_resp = handler.handle("POST", "/v1/intents", {"intent_id": "BAD"})
            self.assertEqual(code, 400)
            self.assertIn("error", bad_resp)

            code, _ = handler.handle(
                "POST",
                "/v1/kill-switch/global",
                {
                    "actor": "head.ops@demo.local",
                    "reason": "API drill halt",
                    "incident_ticket": "INC-API-01",
                    "correlation_id": "CORR-API-HALT",
                },
            )
            self.assertEqual(code, 200)

            code, blocked = handler.handle(
                "POST",
                "/v1/intents",
                {
                    "intent_id": "API-002",
                    "idempotency_key": "IDEMP-API-002",
                    "correlation_id": "CORR-API-002",
                    "strategy_id": "UK-EQ-MM-01",
                    "instrument": "AZN.L",
                    "side": "BUY",
                    "quantity": "10",
                    "limit_price": "115.00",
                    "currency": "GBP",
                    "timestamp_utc": "2026-03-10T09:30:00Z",
                },
            )
            self.assertEqual(code, 200)
            self.assertEqual(blocked["status"], "BLOCKED_FAIL_CLOSED")

            # Unauthorised restart returns 403
            code, denied = handler.handle(
                "POST",
                "/v1/restart",
                {
                    "requested_by": "quant.dev@demo.local",
                    "approved_by": "quant.dev@demo.local",
                    "incident_ticket": "INC-API-01",
                    "reconciliation_confirmed": False,
                    "reason": "Self-approved",
                    "correlation_id": "CORR-API-RST-BAD",
                },
            )
            self.assertEqual(code, 403)
            self.assertFalse(denied["accepted"])

            # Authorised restart returns 200
            code, resumed = handler.handle(
                "POST",
                "/v1/restart",
                {
                    "requested_by": "risk.ops@demo.local",
                    "approved_by": "head.risk@demo.local",
                    "incident_ticket": "INC-API-01",
                    "reconciliation_confirmed": True,
                    "reason": "Reconciled and approved",
                    "correlation_id": "CORR-API-RST-OK",
                },
            )
            self.assertEqual(code, 200)
            self.assertTrue(resumed["accepted"])

            # Evidence endpoint returns verified pack
            code, ev = handler.handle("GET", "/v1/evidence")
            self.assertEqual(code, 200)
            self.assertTrue(ev["audit_integrity"]["chain_verified"])
            self.assertTrue(ev["pack_checksum_sha256"])

            # Unknown route returns 404
            code, _ = handler.handle("GET", "/v1/does-not-exist")
            self.assertEqual(code, 404)

            # Degraded risk store makes /health return 503
            store.set_fault_mode(unavailable=True)
            code, unhealth = handler.handle("GET", "/health")
            self.assertEqual(code, 503)
            self.assertFalse(unhealth["risk_store_healthy"])
        finally:
            store.close()

    def test_cli_offline_demo_and_verify_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "demo_out"
            rc = cli_main(["--root", str(PROJECT_ROOT), "demo", "--output-dir", str(out_dir)])
            self.assertEqual(rc, 0)
            evidence_path = out_dir / "evidence_pack.json"
            self.assertTrue(evidence_path.exists())
            self.assertTrue((out_dir / "audit_trail.jsonl").exists())
            self.assertTrue((out_dir / "alerts.jsonl").exists())

            rc_verify = cli_main(["--root", str(PROJECT_ROOT), "verify-evidence", str(evidence_path)])
            self.assertEqual(rc_verify, 0)


if __name__ == "__main__":
    unittest.main()
