"""Phase 4 tests: full fixture replay, daily reconciliation, custodian breaks, SQLite round-trip, and CLI demo."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from portfolio_engine.cli import run_demo
from portfolio_engine.config import EngineConfig
from portfolio_engine.engine import PortfolioEngine
from portfolio_engine.fixtures_loader import build_engine_from_fixtures
from portfolio_engine.money import parse_utc_timestamp
from portfolio_engine.reconciliation import CustodianStatement, run_daily_reconciliation
from portfolio_engine.storage import SQLiteLedgerStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = PROJECT_ROOT / "fixtures"
CONFIG_PATH = PROJECT_ROOT / "configs" / "default.json"


class TestPhase4IntegrationAndReconciliation(unittest.TestCase):
    def test_full_fixture_reconciliation_passes_for_fifo_and_average_cost(self) -> None:
        end_dt = parse_utc_timestamp("2026-01-09T17:00:00Z")
        prev_dt = parse_utc_timestamp("2026-01-08T17:00:00Z")

        navs = {}
        for method in ("FIFO", "AVERAGE_COST"):
            cfg = EngineConfig.from_json_file(CONFIG_PATH)
            d = cfg.to_dict()
            d["cost_basis_method"] = method
            engine, loaded = build_engine_from_fixtures(FIXTURES_DIR, EngineConfig.from_dict(d))

            report, snap, attr = run_daily_reconciliation(
                engine=engine,
                as_of=end_dt,
                previous_as_of=prev_dt,
                custodian=loaded.custodian,
            )
            self.assertTrue(report.passed, f"Reconciliation failed for {method}: {report.to_dict()}")
            self.assertTrue(attr.within_tolerance)
            self.assertEqual(len(report.checks), 5)
            navs[method] = snap.nav_base

        # Total GBP NAV must be invariant to FIFO vs AVERAGE_COST choice
        self.assertEqual(navs["FIFO"], navs["AVERAGE_COST"])

    def test_custodian_break_detection_fails_reconciliation(self) -> None:
        engine, _ = build_engine_from_fixtures(FIXTURES_DIR)
        end_dt = parse_utc_timestamp("2026-01-09T17:00:00Z")

        bad_custodian = CustodianStatement(
            as_of=end_dt,
            source="SIM_CUSTODIAN_WITH_BREAK",
            revision="break-1",
            settled_cash={"GBP": Decimal("33984.08"), "USD": Decimal("27500.00"), "EUR": Decimal("8143.00")},
            pending_settlement_cash={"GBP": Decimal("5690.05"), "USD": Decimal("0.00"), "EUR": Decimal("0.00")},
            positions={"AZN.L": Decimal("150"), "AAPL": Decimal("49"), "SAP.DE": Decimal("120")},
        )

        report, _, _ = run_daily_reconciliation(engine, end_dt, custodian=bad_custodian)
        self.assertFalse(report.passed)
        cust_check = [c for c in report.checks if c.check_name == "external_custodian_tie_out"][0]
        self.assertFalse(cust_check.passed)
        self.assertIn("USD", cust_check.details)
        self.assertIn("AAPL", cust_check.details)

    def test_sqlite_persistence_round_trip_reproduces_identical_state(self) -> None:
        engine, loaded = build_engine_from_fixtures(FIXTURES_DIR)
        end_dt = parse_utc_timestamp("2026-01-09T17:00:00Z")
        orig_snap = engine.value_portfolio(end_dt)

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "audit.sqlite"
            store = SQLiteLedgerStore(db_path)
            for evt in engine.events:
                evt_entries = [e for e in engine.ledger.entries if e.event_id == evt.event_id]
                self.assertTrue(store.save_event_and_entries(evt, evt_entries))
                # Re-saving the same event is idempotent and returns False
                self.assertFalse(store.save_event_and_entries(evt, evt_entries))
            store.save_nav_snapshot(orig_snap)
            counts = store.count_records()
            self.assertEqual(counts["ledger_events"], len(engine.events))
            self.assertEqual(counts["nav_snapshots"], 1)

            reloaded_events = store.load_events()
            store.close()

        rebuilt = PortfolioEngine(
            config=engine.config,
            fx_graph=engine.fx_graph,
            price_store=engine.price_store,
            instruments=loaded.instruments,
        )
        rebuilt.apply_events(reloaded_events)
        rebuilt_snap = rebuilt.value_portfolio(end_dt)
        self.assertEqual(rebuilt_snap.state_digest, orig_snap.state_digest)
        self.assertEqual(rebuilt_snap.nav_base, orig_snap.nav_base)

    def test_cli_demo_exports_complete_audit_pack_and_dashboard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_dir = Path(tmp) / "demo_out"
            rc = run_demo(FIXTURES_DIR, CONFIG_PATH, out_dir)
            self.assertEqual(rc, 0)

            expected_files = [
                "audit_records.jsonl",
                "nav_snapshots.json",
                "attribution_report.json",
                "reconciliation_report.json",
                "trial_balance.csv",
                "positions.csv",
                "ledger_postings.csv",
                "dashboard.html",
                "portfolio_audit.sqlite",
            ]
            for fname in expected_files:
                fpath = out_dir / fname
                self.assertTrue(fpath.exists(), f"Missing exported artifact: {fname}")
                self.assertGreater(fpath.stat().st_size, 0, f"Empty exported artifact: {fname}")

            recon_doc = json.loads((out_dir / "reconciliation_report.json").read_text(encoding="utf-8"))
            self.assertTrue(recon_doc["passed"])
            dash_html = (out_dir / "dashboard.html").read_text(encoding="utf-8")
            self.assertIn("RECONCILED", dash_html)
            self.assertIn("AZN.L", dash_html)


if __name__ == "__main__":
    unittest.main()
