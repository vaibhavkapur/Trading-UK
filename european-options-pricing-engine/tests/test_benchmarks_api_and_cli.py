"""Phase 4 integration tests: benchmark cross-check, HTTP Pricing API (happy & failure paths), CLI, and offline demo."""

from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from options_engine.api.handlers import ApiRouter
from options_engine.api.http_server import create_stdlib_server
from options_engine.cli import main as cli_main
from options_engine.service import PricingService

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestBenchmarksApiAndCli(unittest.TestCase):
    def setUp(self) -> None:
        self.service = PricingService()

    def test_benchmark_fixture_suite_passes(self) -> None:
        report = self.service.run_benchmarks()
        self.assertTrue(report.all_passed, f"Benchmark failures: {report.to_dict()}")
        self.assertGreaterEqual(report.cases_run, 10)
        self.assertLess(report.max_price_diff, 1e-6)
        self.assertLess(report.max_greek_diff, 1e-5)

    def _build_sample_price_payload(self) -> dict:
        return {
            "valuation_time": "2026-06-15T10:00:00Z",
            "contract": {
                "contract_id": "UKX_API_C8200",
                "underlying": "UKX",
                "underlying_type": "EQUITY_INDEX",
                "option_type": "CALL",
                "strike": "8200",
                "expiry": "2026-09-18T10:15:00Z",
                "exercise_style": "EUROPEAN",
                "currency": "GBP",
                "multiplier": "10",
            },
            "market": {
                "underlying": "UKX",
                "spot_or_forward": 8200.0,
                "risk_free_rate": 0.045,
                "dividend_yield": 0.036,
                "volatility": 0.168,
                "provenance": {
                    "source": "api_test_fixture",
                    "as_of": "2026-06-15T09:58:00Z",
                    "revision": "r1",
                    "licence": "CC0-1.0",
                },
            },
        }

    def test_api_router_happy_and_failure_routes(self) -> None:
        router = ApiRouter(service=self.service)

        # 1. Health check
        status, health = router.dispatch("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["status"], "ok")

        # 2. Price European option (happy path with custom correlation ID)
        price_payload = self._build_sample_price_payload()
        status, priced = router.dispatch("POST", "/v1/price", body=price_payload, correlation_id="api-corr-123")
        self.assertEqual(status, 200)
        self.assertEqual(priced["model"], "BSM")
        self.assertEqual(priced["correlation_id"], "api-corr-123")
        self.assertGreater(priced["unit_price"], 200.0)

        # 3. Implied volatility round-trip via API
        iv_payload = dict(price_payload)
        iv_payload["market_price"] = priced["unit_price"]
        status, iv_resp = router.dispatch("POST", "/v1/implied-volatility", body=iv_payload)
        self.assertEqual(status, 200)
        self.assertAlmostEqual(iv_resp["implied_volatility"], 0.168, places=7)

        # 4. Failure: American exercise style rejected with 422
        bad_american = json.loads(json.dumps(price_payload))
        bad_american["contract"]["exercise_style"] = "AMERICAN"
        status, err_resp = router.dispatch("POST", "/v1/price", body=bad_american)
        self.assertEqual(status, 422)
        self.assertEqual(err_resp["error_code"], "UNSUPPORTED_EXERCISE_STYLE")

        # 5. Failure: Stale market data rejected with 409
        stale_payload = json.loads(json.dumps(price_payload))
        stale_payload["market"]["provenance"]["as_of"] = "2026-06-10T09:58:00Z"
        status, err_resp = router.dispatch("POST", "/v1/price", body=stale_payload)
        self.assertEqual(status, 409)
        self.assertEqual(err_resp["error_code"], "STALE_MARKET_DATA")

        # 6. Failure: Arbitrage-violating quote rejected with 422
        bad_iv = json.loads(json.dumps(price_payload))
        bad_iv["contract"]["strike"] = "7800"
        bad_iv["market_price"] = 10.0
        status, err_resp = router.dispatch("POST", "/v1/implied-volatility", body=bad_iv)
        self.assertEqual(status, 422)
        self.assertEqual(err_resp["error_code"], "NO_ARBITRAGE_VIOLATION")

        # 7. Failure: Missing required field rejected with 422
        status, missing_resp = router.dispatch("POST", "/v1/price", body={})
        self.assertEqual(status, 422)
        self.assertEqual(missing_resp["error_code"], "MISSING_FIELD")

        # 8. Surface diagnostics route
        surf_fixture = json.loads((PROJECT_ROOT / "fixtures" / "vol_surface_ftse100.json").read_text(encoding="utf-8"))
        surf_payload = dict(surf_fixture["clean_surface"])
        surf_payload["provenance"] = surf_fixture["provenance"]
        surf_payload["query"] = {"strike": 8150.0, "expiry_years": 0.35}
        status, surf_resp = router.dispatch("POST", "/v1/surface/diagnostics", body=surf_payload)
        self.assertEqual(status, 200)
        self.assertTrue(surf_resp["is_arbitrage_free"])
        self.assertIn("interpolated_query", surf_resp)

        # 9. Portfolio & scenario routes
        port_fixture = json.loads((PROJECT_ROOT / "fixtures" / "portfolio_positions.json").read_text(encoding="utf-8"))
        status, port_resp = router.dispatch("POST", "/v1/portfolio/evaluate", body=port_fixture)
        self.assertEqual(status, 200)
        self.assertIn("GBP", port_resp["totals_by_currency"])

        status, scen_resp = router.dispatch("POST", "/v1/portfolio/scenarios", body=port_fixture)
        self.assertEqual(status, 200)
        self.assertEqual(len(scen_resp["cells"]), 15)

        # 10. Audit log route & 404 unknown route
        status, audit_resp = router.dispatch("GET", "/v1/audit")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(audit_resp["count"], 6)

        status, not_found = router.dispatch("GET", "/v1/does-not-exist")
        self.assertEqual(status, 404)
        self.assertEqual(not_found["error_code"], "NOT_FOUND")

    def test_http_server_socket_roundtrip_when_permitted(self) -> None:
        try:
            server = create_stdlib_server(host="127.0.0.1", port=0, service=self.service)
        except PermissionError:
            self.skipTest("Localhost socket binding disabled in current sandbox")

        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/health", method="GET")
            try:
                with urllib.request.urlopen(req, timeout=5) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(body["status"], "ok")
            except urllib.error.URLError as err:
                if isinstance(err.reason, PermissionError):
                    self.skipTest("Localhost socket connect disabled in current sandbox")
                raise
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_cli_subcommands_and_offline_demo_replay(self) -> None:
        for argv in (
            ["chain", "--json"],
            ["surface", "--surface-key", "clean_surface"],
            ["portfolio", "--horizon-days", "3"],
            ["benchmark", "--timing-iterations", "500"],
        ):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli_main(argv)
            self.assertEqual(code, 0, f"CLI command {argv} failed")
            self.assertGreater(len(buf.getvalue().strip()), 10)

        proc = subprocess.run(
            [sys.executable, str(PROJECT_ROOT / "scripts" / "demo.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Demo failed:\n{proc.stderr}")
        self.assertIn("EUROPEAN OPTIONS PRICING ENGINE", proc.stdout)
        self.assertIn("[RECOVERED]", proc.stdout)


if __name__ == "__main__":
    unittest.main()
