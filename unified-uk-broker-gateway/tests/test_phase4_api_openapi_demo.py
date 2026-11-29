"""Phase 4 tests: HTTP API router, OpenAPI 3.1 spec, HTML dashboard, CLI, and offline demo."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import unittest

from uk_broker_gateway.application import UnifiedBrokerGateway
from uk_broker_gateway.cli import main as cli_main
from uk_broker_gateway.clock import ManualClock
from uk_broker_gateway.demo import run_portfolio_demo
from uk_broker_gateway.http_api import GatewayHTTPRouter


class TestPhase4ApiOpenApiAndDemo(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = ManualClock(datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc))
        self.cfg_path = Path(__file__).resolve().parents[1] / "configs" / "offline_gateway.json"
        self.gw = UnifiedBrokerGateway.from_config_file(
            self.cfg_path,
            clock=self.clock,
            sqlite_path_override=":memory:",
        )
        self.router = GatewayHTTPRouter(self.gw)

    def tearDown(self) -> None:
        self.gw.close()

    def test_http_api_happy_and_failure_flows(self) -> None:
        status, _, health = self.router.dispatch("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")
        self.assertFalse(health["allow_live_brokers"])

        status, _, spec = self.router.dispatch("GET", "/openapi.json")
        self.assertEqual(status, 200)
        self.assertEqual(spec["openapi"], "3.1.0")
        self.assertIn("/v1/orders", spec["paths"])

        status, _, caps = self.router.dispatch("GET", "/v1/capabilities")
        self.assertEqual(status, 200)
        self.assertEqual(len(caps["capabilities"]), 5)

        # Reject float quantity over HTTP (Decimal contract enforced)
        status, _, err = self.router.dispatch(
            "POST",
            "/v1/orders",
            {
                "client_id": "http-c1",
                "idempotency_key": "http-float-1",
                "target_broker": "ibkr",
                "canonical_symbol": "SHEL.L",
                "side": "BUY",
                "quantity": 10.5,
                "order_type": "MARKET",
            },
        )
        self.assertEqual(status, 422)
        self.assertEqual(err["error_code"], "INVALID_DECIMAL_CONTRACT")

        # Valid order + idempotent HTTP replay
        order_body = {
            "client_id": "http-c1",
            "idempotency_key": "http-ord-1",
            "target_broker": "trading212",
            "account_type": "ISA",
            "canonical_symbol": "SHEL.L",
            "expected_product_class": "CASH_EQUITY",
            "side": "BUY",
            "quantity": "12.5",
            "order_type": "MARKET",
        }
        status1, _, res1 = self.router.dispatch("POST", "/v1/orders", order_body)
        status2, _, res2 = self.router.dispatch("POST", "/v1/orders", order_body)
        self.assertEqual(status1, 200)
        self.assertEqual(status2, 200)
        self.assertFalse(res1["replayed"])
        self.assertTrue(res2["replayed"])
        self.assertEqual(res1["order"]["order_id"], res2["order"]["order_id"])

        # Fault injection -> UNKNOWN -> reconciliation over HTTP
        status, _, _ = self.router.dispatch(
            "POST",
            "/v1/faults",
            {"broker": "ibkr", "fault": "DROP_AFTER_ACCEPT", "count": 1},
        )
        self.assertEqual(status, 200)

        status, _, amb = self.router.dispatch(
            "POST",
            "/v1/orders",
            {
                "client_id": "http-c1",
                "idempotency_key": "http-amb-1",
                "target_broker": "ibkr",
                "canonical_symbol": "SHEL.L",
                "side": "BUY",
                "quantity": "25",
                "order_type": "MARKET",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(amb["order"]["state"], "UNKNOWN")

        status, _, recon = self.router.dispatch("POST", "/v1/reconcile", {"broker": "ibkr"})
        self.assertEqual(status, 200)
        self.assertEqual(recon["status"], "MATCHED")
        self.assertEqual(recon["unknown_orders_resolved"], 1)

        # Dashboard renders HTML cleanly with live orders and exposure buckets
        status, ctype, html_body = self.router.dispatch("GET", "/dashboard")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn("Unified UK Broker Gateway", html_body)
        self.assertIn("CASH_EQUITY", html_body)

        # Audit log populated
        status, _, audit = self.router.dispatch("GET", "/v1/audit")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(audit["audit"]), 3)

    def test_cli_check_config_and_openapi_and_demo(self) -> None:
        self.assertEqual(cli_main(["--config", str(self.cfg_path), "check-config"]), 0)
        self.assertEqual(cli_main(["--config", str(self.cfg_path), "export-openapi", "--check"]), 0)

        demo_res = run_portfolio_demo(self.cfg_path)
        self.assertEqual(demo_res["reconciliation"]["status"], "MATCHED")  # type: ignore[index]
        self.assertEqual(demo_res["reconciliation"]["unknown_orders_resolved"], 1)  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()
