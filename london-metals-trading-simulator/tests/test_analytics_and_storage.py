"""Phase 4 tests: curve-risk analytics, contango/backwardation/margin-shock scenarios, and storage."""

from __future__ import annotations

import json
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from lme_sim.analytics import compute_curve_risk, run_stress_scenarios
from lme_sim.calendar import PromptCalendar
from lme_sim.contracts import ContractRegistry
from lme_sim.engine import DiscreteEventSimulator
from lme_sim.reporting import summary_to_dict
from lme_sim.storage import AnalyticsStore

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT_ROOT / "fixtures"
CONFIGS = PROJECT_ROOT / "configs"


class TestAnalyticsAndStorage(unittest.TestCase):
    def setUp(self) -> None:
        self.contracts = ContractRegistry.from_json_file(FIXTURES / "contracts.json")
        self.calendar = PromptCalendar.from_json_file(FIXTURES / "holidays.json")
        self.config = json.loads((CONFIGS / "default.json").read_text(encoding="utf-8"))
        self.stress_cfg = json.loads((CONFIGS / "stress_scenarios.json").read_text(encoding="utf-8"))

    def test_stress_scenarios_cover_contango_backwardation_and_margin_shock(self) -> None:
        # Use lower initial cash so margin_shock_adverse triggers a verifiable margin breach
        cfg = dict(self.config)
        cfg["initial_cash_usd"] = "450000.00"
        sim = DiscreteEventSimulator(self.contracts, self.calendar, cfg, run_id="stress-test")
        sim.schedule_events(
            [
                {
                    "event_id": "snap-1",
                    "timestamp_utc": "2026-06-15T09:00:00Z",
                    "type": "MARKET_SNAPSHOT",
                    "regime": "contango",
                },
                {
                    "event_id": "ord-1",
                    "timestamp_utc": "2026-06-15T09:01:00Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "long-cu-1",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 10,
                    "order_type": "MARKET",
                },
            ]
        )
        summary = sim.run_all()
        assert sim.current_snapshot is not None

        profiles = compute_curve_risk(sim.ledger, sim.current_snapshot)
        self.assertEqual(len(profiles), 1)
        self.assertEqual(profiles[0].net_lots, 10)
        self.assertEqual(profiles[0].net_tonnes, Decimal("250"))
        self.assertEqual(profiles[0].parallel_delta_per_1usd, Decimal("250.00"))

        results = run_stress_scenarios(
            sim.ledger,
            sim.current_snapshot,
            sim.market_gen,
            self.stress_cfg["scenarios"],
            max_margin_utilization=Decimal("0.80"),
        )
        by_name = {r.scenario_name: r for r in results}
        self.assertGreater(by_name["contango_base"].cu_cash_to_3m_spread, Decimal("0"))
        self.assertLess(by_name["backwardation_squeeze"].cu_cash_to_3m_spread, Decimal("0"))
        self.assertGreater(
            by_name["margin_shock_adverse"].stressed_initial_margin_usd,
            by_name["contango_base"].stressed_initial_margin_usd,
        )
        self.assertTrue(by_name["margin_shock_adverse"].margin_breach)

        # Verify SQLite persistence round-trip
        with tempfile.TemporaryDirectory() as tmpdir:
            db_file = str(Path(tmpdir) / "sim.db")
            store = AnalyticsStore(backend="sqlite", path=db_file)
            try:
                store.persist_simulation(
                    run_id="stress-test",
                    config_version=sim.config_version,
                    valuation_date="2026-06-15",
                    summary_dict=summary_to_dict(summary),
                    reports=sim.reports,
                    fills=sim.ledger.fills,
                    positions=sim.ledger.open_positions(),
                    alerts=sim.alerts,
                    scenarios=results,
                )
                counts = store.table_counts("stress-test")
                self.assertEqual(counts["orders"], 1)
                self.assertGreaterEqual(counts["fills"], 1)
                self.assertEqual(counts["positions"], 1)
                self.assertEqual(counts["stress_scenarios"], 4)
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
