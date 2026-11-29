"""Phase 3 tests: Screening DSL, composable filters, ranking, snapshots, and alert deduplication."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from uk_equity_scanner.adapters.fixture_loader import (
    LocalFixtureRepository,
    load_alert_rules,
    load_config,
)
from uk_equity_scanner.adapters.sqlite_store import JsonlAuditLogger, SQLiteScannerStore
from uk_equity_scanner.application.scanner_service import EquityScannerService
from uk_equity_scanner.domain.dsl import (
    DSLSyntaxError,
    FieldPredicate,
    parse_dsl,
)
from uk_equity_scanner.domain.models import AlertRule, parse_utc_timestamp

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestDSLSnapshotsAndAlerts(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.out = Path(self.tmpdir.name)
        self.config = load_config(PROJECT_ROOT / "configs" / "scanner_config_v1.json")
        self.rules = load_alert_rules(PROJECT_ROOT / "configs" / "alert_rules.json")
        self.repo = LocalFixtureRepository(PROJECT_ROOT / self.config.fixtures_dir)
        self.store = SQLiteScannerStore(self.out / "scanner.sqlite3")
        self.audit = JsonlAuditLogger(self.out / "audit.jsonl")
        self.service = EquityScannerService(self.repo, self.store, self.config, self.audit)
        self.as_of = parse_utc_timestamp("2026-03-10T15:30:00Z")

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_dsl_boolean_in_contains_and_null_checks(self) -> None:
        res = self.service.screen(
            as_of=self.as_of,
            dsl="adv_value_gbp_20d >= 5000000 AND (sector IN ('Energy', 'Financials') OR ticker == 'AZN.L') AND NOT sector == 'Tobacco'",
            sort_by="adv_value_gbp_20d",
            sort_dir="desc",
        )
        self.assertGreater(res.matched_count, 0)
        for item in res.results:
            self.assertNotEqual(item.instrument.sector, "Tobacco")
            self.assertIn(
                True,
                (
                    item.instrument.sector in ("Energy", "Financials"),
                    item.instrument.ticker == "AZN.L",
                ),
            )
            assert item.metrics.adv_value_gbp_20d is not None
            self.assertGreaterEqual(float(item.metrics.adv_value_gbp_20d), 5_000_000.0)

        # IS NULL check cleanly locates loss-making / ETF / IPO instruments with null P/E
        null_pe = self.service.screen(as_of=self.as_of, dsl="pe_ratio IS NULL")
        tickers = {r.instrument.ticker for r in null_pe.results}
        self.assertIn("LOSS.L", tickers)
        self.assertIn("NEWT.L", tickers)
        self.assertIn("ISF.L", tickers)

        # CONTAINS check
        pharma = self.service.screen(as_of=self.as_of, dsl="name CONTAINS 'Pharma'")
        self.assertEqual([r.instrument.ticker for r in pharma.results], ["AZN.L"])

    def test_composable_python_filter_and_json_spec(self) -> None:
        node = (
            FieldPredicate("exchange_currency", "==", "GBP")
            & FieldPredicate("adv_value_gbp_20d", ">=", 1_000_000)
        )
        res_node = self.service.screen(as_of=self.as_of, filter_node=node, sort_by="ticker", sort_dir="asc")
        self.assertEqual([r.instrument.ticker for r in res_node.results], ["ISF.L", "SMIT.L"])

        spec = {
            "and": [
                {"field": "exchange_currency", "op": "==", "value": "GBP"},
                {"field": "adv_value_gbp_20d", "op": ">=", "value": 1_000_000},
            ]
        }
        res_spec = self.service.screen(as_of=self.as_of, filter_spec=spec, sort_by="ticker", sort_dir="asc")
        self.assertEqual([r.instrument.ticker for r in res_spec.results], ["ISF.L", "SMIT.L"])

    def test_dsl_rejects_unknown_fields_and_invalid_syntax(self) -> None:
        for bad_dsl in (
            "__import__('os').system('ls')",
            "unknown_metric > 5",
            "pe_ratio <= ",
            "(adv_value_gbp_20d > 1000",
            "sector LIKE 'Tech'",
        ):
            with self.assertRaises(DSLSyntaxError):
                parse_dsl(bad_dsl)

        with self.assertRaises(DSLSyntaxError):
            self.service.screen(as_of=self.as_of, sort_by="nonexistent_field")

    def test_repeated_scan_emits_one_alert_per_rule_instrument_window(self) -> None:
        first = self.service.run_alert_scan(self.rules, as_of=self.as_of, correlation_id="RUN-1")
        self.assertGreater(len(first.emitted_alerts), 0)
        self.assertEqual(first.suppressed_duplicates, 0)

        # Stale instrument STAL.L must NEVER receive an alert
        emitted_tickers = {a.ticker for a in first.emitted_alerts}
        self.assertNotIn("STAL.L", emitted_tickers)

        # Second scan 5 minutes later in same window: ZERO new alerts, ALL suppressed!
        later_same_window = parse_utc_timestamp("2026-03-10T15:35:00Z")
        second = self.service.run_alert_scan(
            self.rules, as_of=later_same_window, correlation_id="RUN-2"
        )
        # Note: some quotes are still fresh within 900s at 15:35; every matching alert must be suppressed
        self.assertEqual(len(second.emitted_alerts), 0)
        self.assertGreater(second.suppressed_duplicates, 0)

        # Exact same timestamp replay: 0 emitted, exact same count suppressed as first emitted
        exact_replay = self.service.run_alert_scan(self.rules, as_of=self.as_of, correlation_id="RUN-3")
        self.assertEqual(len(exact_replay.emitted_alerts), 0)
        self.assertEqual(exact_replay.suppressed_duplicates, len(first.emitted_alerts))

        # Verify persisted alert count equals first emitted count
        stored = self.store.list_alerts(limit=500)
        self.assertEqual(len(stored), len(first.emitted_alerts))

    def test_new_alert_window_emits_fresh_alert(self) -> None:
        # 60-second window rule tested across two separate minute buckets
        rule = AlertRule(
            rule_id="RULE-SHORT-WIN",
            name="Short Window Test",
            description="Test bucket rollover",
            dsl="ticker == 'AZN.L'",
            severity="LOW",
            window_seconds=60,
        )
        t1 = parse_utc_timestamp("2026-03-10T15:30:10Z")
        t2 = parse_utc_timestamp("2026-03-10T15:30:45Z")  # same 60s bucket
        t3 = parse_utc_timestamp("2026-03-10T15:31:05Z")  # next 60s bucket (quote still fresh)

        s1 = self.service.run_alert_scan([rule], as_of=t1)
        s2 = self.service.run_alert_scan([rule], as_of=t2)
        s3 = self.service.run_alert_scan([rule], as_of=t3)

        self.assertEqual(len(s1.emitted_alerts), 1)
        self.assertEqual(len(s2.emitted_alerts), 0)
        self.assertEqual(s2.suppressed_duplicates, 1)
        self.assertEqual(len(s3.emitted_alerts), 1)

    def test_snapshot_persistence_and_retrieval(self) -> None:
        result = self.service.screen(
            as_of=self.as_of,
            dsl="adv_value_gbp_20d >= 5000000",
            persist_snapshot=True,
        )
        fetched = self.store.get_snapshot(result.snapshot_id)
        self.assertIsNotNone(fetched)
        assert fetched is not None
        self.assertEqual(fetched["result_digest"], result.result_digest)
        self.assertEqual(len(self.store.list_snapshots()), 1)


if __name__ == "__main__":
    unittest.main()
