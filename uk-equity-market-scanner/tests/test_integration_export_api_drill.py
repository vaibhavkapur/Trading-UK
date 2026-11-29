"""Phase 4 tests: Reproducible historical screen, CSV export, dashboard, API, and failure/recovery drill."""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
from pathlib import Path

from uk_equity_scanner.adapters.api import ScannerAPIHandlers
from uk_equity_scanner.adapters.csv_export import render_screening_csv
from uk_equity_scanner.adapters.fixture_loader import (
    LocalFixtureRepository,
    load_alert_rules,
    load_config,
)
from uk_equity_scanner.adapters.sqlite_store import JsonlAuditLogger, SQLiteScannerStore
from uk_equity_scanner.application.scanner_service import EquityScannerService
from uk_equity_scanner.domain.models import parse_utc_timestamp

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestIntegrationExportAPIAndDrill(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.out = Path(self.tmpdir.name)
        self.config = load_config(PROJECT_ROOT / "configs" / "scanner_config_v1.json")
        self.rules = load_alert_rules(PROJECT_ROOT / "configs" / "alert_rules.json")
        self.fx_dir = PROJECT_ROOT / self.config.fixtures_dir
        self.repo = LocalFixtureRepository(self.fx_dir)
        self.store = SQLiteScannerStore(self.out / "scanner.sqlite3")
        self.audit = JsonlAuditLogger(self.out / "audit.jsonl")
        self.service = EquityScannerService(self.repo, self.store, self.config, self.audit)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_reproducible_historical_screen_is_deterministic_and_pit_safe(self) -> None:
        hist_as_of = parse_utc_timestamp("2026-01-10T15:30:00Z")
        dsl = "adv_value_gbp_20d >= 2000000"

        run_a = self.service.screen(as_of=hist_as_of, dsl=dsl, sort_by="market_cap_gbp", sort_dir="desc")
        run_b = self.service.screen(as_of=hist_as_of, dsl=dsl, sort_by="market_cap_gbp", sort_dir="desc")

        self.assertEqual(run_a.result_digest, run_b.result_digest)
        self.assertEqual(run_a.snapshot_id, run_b.snapshot_id)

        tickers = {r.instrument.ticker for r in run_a.results}
        self.assertIn("DARK.L", tickers)  # Active on 2026-01-10 before delisting
        self.assertNotIn("NEWT.L", tickers)  # Not yet IPO'd on 2026-01-10

        # No filing published after 2026-01-10 may appear in any lineage
        for item in run_a.results:
            if item.lineage.fundamental_published_at is not None:
                self.assertLessEqual(item.lineage.fundamental_published_at, hist_as_of)

    def test_csv_export_and_html_dashboard_include_lineage_and_licence(self) -> None:
        as_of = parse_utc_timestamp("2026-03-10T15:30:00Z")
        result = self.service.screen(
            as_of=as_of,
            dsl="adv_value_gbp_20d >= 5000000 AND momentum_20d >= 0.04",
            sort_by="momentum_20d",
            sort_dir="desc",
            correlation_id="TEST-EXPORT-01",
        )
        csv_text = render_screening_csv(result)
        self.assertIn("# as_of: 2026-03-10T15:30:00Z", csv_text)
        self.assertIn("# correlation_id: TEST-EXPORT-01", csv_text)
        self.assertIn(f"# data_licence: {self.config.default_licence}", csv_text)
        self.assertIn(f"# result_digest: {result.result_digest}", csv_text)

        data_lines = [line for line in csv_text.splitlines() if not line.startswith("#")]
        rows = list(csv.DictReader(io.StringIO("\n".join(data_lines))))
        self.assertEqual(len(rows), len(result.results))
        self.assertGreater(len(rows), 0)
        self.assertEqual(rows[0]["data_licence"], self.config.default_licence)
        self.assertEqual(rows[0]["is_quote_fresh"], "True")

        artifacts = self.service.export_snapshot_artifacts(result, self.out / "exports")
        html_content = Path(artifacts["dashboard_html"]).read_text(encoding="utf-8")
        self.assertIn("UK Equity Market Scanner", html_content)
        self.assertIn(result.snapshot_id, html_content)
        self.assertIn(self.config.default_licence, html_content)

    def test_api_handlers_happy_and_failure_paths(self) -> None:
        handlers = ScannerAPIHandlers(self.service, alert_rules=self.rules)

        code, _, body = handlers.health()
        self.assertEqual(code, 200)
        self.assertEqual(body["status"], "ok")

        code, _, body = handlers.screen(
            {"dsl": "adv_value_gbp_20d >= 5000000", "sort_by": "momentum_20d", "limit": 5}
        )
        self.assertEqual(code, 200)
        self.assertLessEqual(len(body["results"]), 5)

        # Invalid DSL returns HTTP 400
        code, _, body = handlers.screen({"dsl": "bad_column > 10"})
        self.assertEqual(code, 400)
        self.assertIn("error", body)

        # Lineage endpoint for eligible vs excluded vs unknown
        code, _, body = handlers.lineage("AZN.L")
        self.assertEqual(code, 200)
        self.assertEqual(body["status"], "ELIGIBLE")
        self.assertEqual(body["record"]["lineage"]["excluded_future_filings_count"], 1)

        code, _, body = handlers.lineage("STAL.L")
        self.assertEqual(code, 200)
        self.assertEqual(body["status"], "EXCLUDED")
        self.assertIn("STALE_QUOTE", body["excluded"]["reason"])

        code, _, body = handlers.lineage("GB00UNKNOWN99")
        self.assertEqual(code, 404)

        # Alert scan via API + CSV export via API
        code, _, body = handlers.run_alerts({})
        self.assertEqual(code, 200)
        self.assertGreater(body["emitted_count"], 0)

        code, ctype, csv_body = handlers.export_csv({"dsl": "exchange_currency == 'GBP'"})
        self.assertEqual(code, 200)
        self.assertIn("text/csv", ctype)
        self.assertIn("ISF.L", csv_body)

    def test_failure_recovery_drill_and_audit_trail(self) -> None:
        as_of = parse_utc_timestamp("2026-03-10T15:30:00Z")
        drill = self.service.run_failure_recovery_drill(
            fixtures_dir=self.fx_dir,
            rules=self.rules,
            as_of=as_of,
        )
        degraded = drill["degraded_phase"]
        recovered = drill["recovered_phase"]
        dedupe = drill["alert_dedupe_check"]

        # Degraded feed injects 4 extra stale + 1 negative price + 1 USD currency = 6 degraded symbols
        self.assertEqual(recovered["restored_eligible_delta"], 6)
        self.assertGreaterEqual(degraded["excluded_stale"], 5)
        self.assertGreaterEqual(degraded["excluded_invalid"], 2)
        self.assertEqual(recovered["excluded_invalid"], 0)
        self.assertGreater(dedupe["first_scan_emitted"], 0)
        self.assertEqual(dedupe["replay_scan_emitted"], 0)
        self.assertEqual(dedupe["replay_scan_suppressed"], dedupe["first_scan_emitted"])

        # Audit trail recorded correlation IDs
        audit_lines = (self.out / "audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
        self.assertGreaterEqual(len(audit_lines), 4)
        parsed_events = [json.loads(line) for line in audit_lines]
        corr_ids = {ev["correlation_id"] for ev in parsed_events}
        self.assertIn("DRILL-DEGRADED-01", corr_ids)
        self.assertIn("DRILL-RECOVERED-02", corr_ids)


if __name__ == "__main__":
    unittest.main()
