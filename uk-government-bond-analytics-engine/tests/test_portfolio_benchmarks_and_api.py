"""Phase 4 integration tests: Portfolio ±25bp scenarios, limits, benchmarks, API, HTTP, and CLI."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
import io
import json
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from gilt_analytics.api.handlers import GiltAPIHandlers
from gilt_analytics.api.http_server import create_http_server, dispatch_http_request
from gilt_analytics.benchmarks.quantlib_crosscheck import quantlib_available
from gilt_analytics.cli import main as cli_main
from gilt_analytics.dashboard.terminal import render_scenario_dashboard
from gilt_analytics.models import PortfolioPosition
from gilt_analytics.portfolio.analytics import evaluate_portfolio
from gilt_analytics.service import GiltAnalyticsService


class TestPortfolioBenchmarksAndAPI(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.service = GiltAnalyticsService()
        cls.handlers = GiltAPIHandlers(cls.service)

    def test_three_gilt_portfolio_and_plus_minus_25bp_scenarios(self) -> None:
        summary, outcomes, audit = self.service.run_portfolio_and_scenarios(correlation_id="TEST-PORT-001")
        self.assertEqual(len(summary.positions), 3)
        self.assertEqual(summary.total_nominal_gbp, Decimal("9000000.00"))
        self.assertEqual(summary.limit_breaches, ())
        self.assertEqual(audit.correlation_id, "TEST-PORT-001")
        self.assertGreater(summary.total_dv01_gbp, Decimal("0.00"))

        by_name = {o.scenario_name: o for o in outcomes}
        up25 = by_name["PARALLEL_+25BP"]
        dn25 = by_name["PARALLEL_-25BP"]

        # Positive shift lowers value; negative shift raises value
        self.assertLess(up25.pnl_gbp, Decimal("0.00"))
        self.assertGreater(dn25.pnl_gbp, Decimal("0.00"))
        # Positive convexity: rally gain exceeds sell-off loss
        self.assertGreater(dn25.pnl_gbp, abs(up25.pnl_gbp))
        # Taylor 2nd-order approximation closely tracks full revaluation on ±25bp (< 1% of P&L residual)
        self.assertLess(abs(float(up25.unexplained_residual_gbp)) / abs(float(up25.pnl_gbp)), 0.01)
        self.assertLess(abs(float(dn25.unexplained_residual_gbp)) / abs(float(dn25.pnl_gbp)), 0.01)

    def test_portfolio_limit_breach_detection(self) -> None:
        tight_controls = replace(
            self.service.config.controls,
            portfolio_max_dv01_gbp=Decimal("1000.00"),
            max_single_gilt_weight=0.35,
        )
        tight_cfg = replace(self.service.config, controls=tight_controls)
        summary = evaluate_portfolio(
            portfolio_id="BREACH_TEST",
            trade_date=self.service.default_trade_date,
            positions=self.service.default_positions,
            gilts_by_isin=self.service.gilts_by_isin,
            curve=self.service.boe_curve,
            calendar=self.service.calendar,
            config=tight_cfg,
        )
        joined = " | ".join(summary.limit_breaches)
        self.assertIn("DV01_LIMIT_BREACH", joined)
        self.assertIn("CONCENTRATION_BREACH", joined)

    def test_reference_benchmarks_and_optional_quantlib(self) -> None:
        results = self.service.run_benchmarks(include_live_quantlib=True)
        self.assertGreaterEqual(len(results), 5)
        for r in results:
            self.assertTrue(
                r.passed,
                f"Benchmark {r.case_id} ({r.source}) failed: clean_diff={r.clean_price_diff}, "
                f"accrued_diff={r.accrued_diff}, dur_diff={r.mod_duration_diff}",
            )
        if quantlib_available():
            live_results = [r for r in results if r.source == "QuantLib_live"]
            self.assertEqual(len(live_results), 3)

    def test_api_handlers_happy_and_failure_paths(self) -> None:
        st, body = self.handlers.health()
        self.assertEqual(st, 200)
        self.assertEqual(body["status"], "ok")

        st, body = self.handlers.price_gilt({"isin": "GB00SYN00104", "correlation_id": "API-001"})
        self.assertEqual(st, 200)
        self.assertEqual(body["correlation_id"], "API-001")
        self.assertEqual(body["payload"]["isin"], "GB00SYN00104")

        # Index-linked gilt returns HTTP 422
        st, body = self.handlers.price_gilt({"isin": "GB00SYNIL019"})
        self.assertEqual(st, 422)
        self.assertEqual(body["error_type"], "UnsupportedInstrumentError")

        # Stale reference time returns HTTP 409
        st, body = self.handlers.price_gilt(
            {"isin": "GB00SYN00104", "reference_time_utc": "2026-06-01T12:00:00Z"}
        )
        self.assertEqual(st, 409)
        self.assertEqual(body["error_type"], "StaleDataError")

        # Unknown ISIN returns HTTP 400
        st, body = self.handlers.price_gilt({"isin": "GB00UNKNOWN1"})
        self.assertEqual(st, 400)

        # Curve endpoints (boe & bootstrap)
        st, body = self.handlers.get_curve(source="boe")
        self.assertEqual(st, 200)
        self.assertEqual(len(body["pillars"]), 11)
        st, body = self.handlers.get_curve(source="bootstrap")
        self.assertEqual(st, 200)
        self.assertEqual(len(body["payload"]["pillars"]), 8)

    def test_http_router_and_optional_socket_roundtrip(self) -> None:
        # Pure in-process HTTP router checks (always run, even without loopback socket permissions)
        status, data = dispatch_http_request(self.handlers, "GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(data["currency"], "GBP")

        status, data = dispatch_http_request(self.handlers, "GET", "/curve?source=bootstrap&interpolation=log_linear_df")
        self.assertEqual(status, 200)
        self.assertEqual(len(data["payload"]["pillars"]), 8)

        status, data = dispatch_http_request(
            self.handlers, "POST", "/price", json.dumps({"isin": "GB00SYN00021"}).encode("utf-8")
        )
        self.assertEqual(status, 200)
        self.assertEqual(data["payload"]["isin"], "GB00SYN00021")

        # Failure paths: index-linked gilt (422), malformed JSON (400), unknown route (404)
        status, data = dispatch_http_request(
            self.handlers, "POST", "/price", json.dumps({"isin": "GB00SYNIL019"}).encode("utf-8")
        )
        self.assertEqual(status, 422)
        status, _ = dispatch_http_request(self.handlers, "POST", "/price", b"{bad json")
        self.assertEqual(status, 400)
        status, _ = dispatch_http_request(self.handlers, "GET", "/nonexistent")
        self.assertEqual(status, 404)

        # Live loopback HTTPServer round-trip when environment permits local sockets
        try:
            server = create_http_server(host="127.0.0.1", port=0, handlers=self.handlers)
        except PermissionError:
            return
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            try:
                with urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
            except Exception as exc:
                if "Operation not permitted" in str(exc):
                    return
                raise

            req = Request(
                f"http://127.0.0.1:{port}/price",
                data=json.dumps({"isin": "GB00SYN00021"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                data = json.loads(resp.read().decode("utf-8"))
                self.assertEqual(data["payload"]["isin"], "GB00SYN00021")

            bad_req = Request(
                f"http://127.0.0.1:{port}/price",
                data=json.dumps({"isin": "GB00SYNIL019"}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(HTTPError) as ctx:
                urlopen(bad_req, timeout=5)
            self.assertEqual(ctx.exception.code, 422)
        finally:
            server.shutdown()
            server.server_close()

    def test_terminal_dashboard_and_cli_subcommands(self) -> None:
        summary, outcomes, audit = self.service.run_portfolio_and_scenarios()
        boot_curve, _ = self.service.build_bootstrapped_curve()
        benchmarks = self.service.run_benchmarks(include_live_quantlib=False)
        rendered = render_scenario_dashboard(
            summary=summary,
            scenarios=outcomes,
            curve=self.service.boe_curve,
            bootstrapped_curve=boot_curve,
            benchmarks=benchmarks,
            correlation_id=audit.correlation_id,
        )
        self.assertIn("UK GOVERNMENT BOND ANALYTICS ENGINE", rendered)
        self.assertIn("PARALLEL_+25BP", rendered)
        self.assertIn("PARALLEL_-25BP", rendered)
        self.assertIn("PASS", rendered)

        # Verify CLI benchmark and price commands exit 0
        import contextlib

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli_main(["benchmark"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        self.assertTrue(all(item["passed"] for item in parsed))


if __name__ == "__main__":
    unittest.main()
