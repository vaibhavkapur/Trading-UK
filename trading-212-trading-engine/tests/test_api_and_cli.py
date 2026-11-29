"""Integration tests for the API facade, CLI, and offline demo scenario."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from t212_engine.api import ApiRouterFacade
from t212_engine.cli import main as cli_main, run_offline_demo
from t212_engine.service import Trading212EngineService

CONFIG_PATH = Path(__file__).resolve().parents[1] / "configs" / "default.json"


class ApiAndCliTests(unittest.TestCase):
    def test_api_router_facade_end_to_end(self) -> None:
        svc = Trading212EngineService.from_config_file(CONFIG_PATH, sleeper=lambda _: None)
        self.addCleanup(svc.close)
        api = ApiRouterFacade(svc)

        health = api.health()
        self.assertEqual(health["status"], "ok")
        self.assertFalse(health["live_endpoints_enabled"])

        caps = api.capabilities()
        self.assertIn("MARKET", caps["supported_order_types"])
        self.assertIn("live", caps["blocked_environments"])

        instruments = api.instruments()
        self.assertEqual(instruments["count"], 5)

        created = api.create_order(
            {
                "ticker": "VUAGl_EQ",
                "side": "BUY",
                "order_type": "LIMIT",
                "quantity": "2",
                "limit_price": "83.50",
                "time_validity": "DAY",
                "correlation_id": "api-test-1",
            }
        )
        order_id = created["broker_order"]["order_id"]
        self.assertEqual(api.orders()["journal_records"][-1]["correlation_id"], "api-test-1")

        cancelled = api.delete_order(order_id, correlation_id="api-test-cancel")
        self.assertTrue(cancelled["cancelled"])

        recon = api.reconcile_cash()
        self.assertTrue(recon["is_reconciled"])

        audit = api.audit_events(correlation_id="api-test-1")
        self.assertGreaterEqual(audit["count"], 2)

    def test_offline_demo_runs_without_secrets_and_exports_audit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            audit_file = Path(tmp) / "demo_audit.jsonl"
            result = run_offline_demo(CONFIG_PATH, export_audit_path=audit_file)

            self.assertEqual(result["mode"], "offline")
            self.assertTrue(result["initial_reconciled"])
            self.assertTrue(result["final_cash_reconciliation"]["is_reconciled"])
            self.assertTrue(result["ambiguous_timeout_recovery"]["duplicate_prevented"])
            self.assertEqual(
                result["ambiguous_timeout_recovery"]["journal_record"]["state"],
                "RECONCILED_FOUND",
            )
            self.assertTrue(result["cancel_vuag_limit"]["cancelled"])
            self.assertGreaterEqual(result["rate_limit_waits_recorded"], 1)
            self.assertTrue(audit_file.exists())
            self.assertGreater(result["audit_export"]["exported_events"], 0)

    def test_cli_reconcile_command_outputs_valid_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli_main(["--config", str(CONFIG_PATH), "reconcile"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertTrue(payload["is_reconciled"])


if __name__ == "__main__":
    unittest.main()
