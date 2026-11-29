"""Phase 3 tests: outright/spread execution, partial spread legging alerts, controls, and retries."""

from __future__ import annotations

import json
import unittest
from pathlib import Path

from lme_sim.calendar import PromptCalendar
from lme_sim.contracts import ContractRegistry
from lme_sim.engine import DiscreteEventSimulator
from lme_sim.types import OrderStatus

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT_ROOT / "fixtures"
CONFIGS = PROJECT_ROOT / "configs"


class TestEngineAndControls(unittest.TestCase):
    def setUp(self) -> None:
        self.contracts = ContractRegistry.from_json_file(FIXTURES / "contracts.json")
        self.calendar = PromptCalendar.from_json_file(FIXTURES / "holidays.json")
        self.config = json.loads((CONFIGS / "default.json").read_text(encoding="utf-8"))

    def _new_sim(self) -> DiscreteEventSimulator:
        return DiscreteEventSimulator(self.contracts, self.calendar, self.config, run_id="test-run")

    def test_partial_spread_fill_creates_separate_maturity_exposures_and_alert(self) -> None:
        sim = self._new_sim()
        sim.schedule_events(
            [
                {
                    "event_id": "snap-1",
                    "timestamp_utc": "2026-06-15T09:00:00Z",
                    "type": "MARKET_SNAPSHOT",
                    "regime": "contango",
                    "curve_slope_bps_per_month": "45",
                    "depth_overrides": {
                        "CU_SYN:2026-09-15": {
                            "bid_lots_per_level": [3, 2, 2],
                            "ask_lots_per_level": [10, 10, 10],
                        }
                    },
                },
                {
                    "event_id": "spd-1",
                    "timestamp_utc": "2026-06-15T09:01:00Z",
                    "type": "SUBMIT_SPREAD",
                    "client_order_id": "cli-spd-1",
                    "correlation_id": "corr-spd-1",
                    "symbol": "CU_SYN",
                    "near_prompt_date": "2026-06-17",
                    "far_prompt_date": "2026-09-15",
                    "strategy": "BORROW",
                    "lots": 8,
                    "order_type": "LIMIT",
                    "near_limit_price": "9410.00",
                    "far_limit_price": "9525.00",
                },
            ]
        )
        summary = sim.run_all()
        self.assertTrue(summary.reconciled)

        rep = sim.reports[0]
        self.assertEqual(rep.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(rep.filled_lots_primary, 8)
        self.assertEqual(rep.filled_lots_secondary, 3)

        # Verify separate maturity exposures exist in ledger
        near_pos = sim.ledger.get_position("CU_SYN", "2026-06-17")  # type: ignore[arg-type]
        far_pos = sim.ledger.get_position("CU_SYN", "2026-09-15")  # type: ignore[arg-type]
        self.assertEqual(near_pos.net_lots, 8)
        self.assertEqual(far_pos.net_lots, -3)

        # Verify PARTIAL_SPREAD_LEG_IMBALANCE alert was raised with correlation ID
        leg_alerts = [a for a in sim.alerts if a.code == "PARTIAL_SPREAD_LEG_IMBALANCE"]
        self.assertEqual(len(leg_alerts), 1)
        self.assertEqual(leg_alerts[0].correlation_id, "corr-spd-1")
        self.assertEqual(leg_alerts[0].details["unhedged_lots"], 5)
        self.assertEqual(leg_alerts[0].details["matched_spread_lots"], 3)

    def test_invalid_prompt_quantity_stale_data_and_concentration_rejected(self) -> None:
        sim = self._new_sim()
        sim.schedule_events(
            [
                {
                    "event_id": "snap-1",
                    "timestamp_utc": "2026-06-15T09:00:00Z",
                    "type": "MARKET_SNAPSHOT",
                    "regime": "contango",
                },
                # 1) Invalid prompt date (bank holiday)
                {
                    "event_id": "bad-prompt",
                    "timestamp_utc": "2026-06-15T09:01:00Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "bad-1",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-08-31",
                    "side": "BUY",
                    "lots": 2,
                    "order_type": "MARKET",
                },
                # 2) Invalid quantity (zero)
                {
                    "event_id": "bad-qty-zero",
                    "timestamp_utc": "2026-06-15T09:01:10Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "bad-2",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 0,
                    "order_type": "MARKET",
                },
                # 3) Invalid quantity (fractional float)
                {
                    "event_id": "bad-qty-float",
                    "timestamp_utc": "2026-06-15T09:01:20Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "bad-3",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 2.5,
                    "order_type": "MARKET",
                },
                # 4) Unknown contract
                {
                    "event_id": "bad-sym",
                    "timestamp_utc": "2026-06-15T09:01:30Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "bad-4",
                    "symbol": "PB_UNKNOWN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 2,
                    "order_type": "MARKET",
                },
                # 5) Exceeds per-prompt net lot limit (limit is 40)
                {
                    "event_id": "bad-limit",
                    "timestamp_utc": "2026-06-15T09:01:40Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "bad-5",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 45,
                    "order_type": "MARKET",
                },
                # 6) Stale market data (> 300s after 09:00:00Z)
                {
                    "event_id": "bad-stale",
                    "timestamp_utc": "2026-06-15T09:10:00Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "bad-6",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 2,
                    "order_type": "MARKET",
                },
            ]
        )
        sim.run_all()
        self.assertEqual(len(sim.reports), 6)
        self.assertTrue(all(r.status == OrderStatus.REJECTED for r in sim.reports))

        codes = [a.code for a in sim.alerts]
        self.assertIn("INVALID_PROMPT_DATE", codes)
        self.assertIn("INVALID_QUANTITY", codes)
        self.assertIn("UNKNOWN_CONTRACT", codes)
        self.assertIn("PROMPT_NET_LIMIT_EXCEEDED", codes)
        self.assertIn("STALE_MARKET_DATA", codes)
        self.assertEqual(len(sim.ledger.fills), 0)

    def test_duplicate_ambiguous_retry_is_reconciled_without_double_fill(self) -> None:
        sim = self._new_sim()
        sim.schedule_events(
            [
                {
                    "event_id": "snap-1",
                    "timestamp_utc": "2026-06-15T09:00:00Z",
                    "type": "MARKET_SNAPSHOT",
                    "regime": "contango",
                },
                {
                    "event_id": "o1",
                    "timestamp_utc": "2026-06-15T09:01:00Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "dup-order-1",
                    "correlation_id": "corr-1",
                    "symbol": "AL_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 4,
                    "order_type": "MARKET",
                },
                {
                    "event_id": "o1-retry",
                    "timestamp_utc": "2026-06-15T09:01:15Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "dup-order-1",
                    "correlation_id": "corr-1-retry",
                    "symbol": "AL_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 4,
                    "order_type": "MARKET",
                },
            ]
        )
        sim.run_all()
        self.assertEqual(sim.reports[0].status, OrderStatus.FILLED)
        self.assertEqual(sim.reports[1].status, OrderStatus.DUPLICATE_RECONCILED)
        self.assertEqual(sim.reports[1].reconciled_from_order_id, sim.reports[0].order_id)
        self.assertEqual(sim.ledger.get_position("AL_SYN", "2026-09-15").net_lots, 4)  # type: ignore[arg-type]

    def test_concentration_ratio_and_tick_price_controls(self) -> None:
        sim = self._new_sim()
        sim.schedule_events(
            [
                {
                    "event_id": "snap-1",
                    "timestamp_utc": "2026-06-15T09:00:00Z",
                    "type": "MARKET_SNAPSHOT",
                    "regime": "contango",
                },
                # Invalid tick alignment (CU_SYN tick is 0.50; 9500.25 must be rejected)
                {
                    "event_id": "bad-tick",
                    "timestamp_utc": "2026-06-15T09:00:30Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "tick-1",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 2,
                    "order_type": "LIMIT",
                    "limit_price": "9500.25",
                },
                # Establish 5 lots on Cash and 10 lots on 3M (total 15 lots < 20 min threshold)
                {
                    "event_id": "o-cash",
                    "timestamp_utc": "2026-06-15T09:01:00Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "conc-1",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-06-17",
                    "side": "BUY",
                    "lots": 5,
                    "order_type": "MARKET",
                },
                {
                    "event_id": "o-3m",
                    "timestamp_utc": "2026-06-15T09:01:10Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "conc-2",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 10,
                    "order_type": "MARKET",
                },
                # Adding 10 more lots on 3M makes 20/25 = 0.80 > 0.65 concentration ratio -> rejected
                {
                    "event_id": "o-3m-excess",
                    "timestamp_utc": "2026-06-15T09:01:20Z",
                    "type": "SUBMIT_OUTRIGHT",
                    "client_order_id": "conc-3",
                    "symbol": "CU_SYN",
                    "prompt_date": "2026-09-15",
                    "side": "BUY",
                    "lots": 10,
                    "order_type": "MARKET",
                },
            ]
        )
        sim.run_all()
        self.assertEqual(sim.reports[0].status, OrderStatus.REJECTED)
        self.assertEqual(sim.reports[1].status, OrderStatus.FILLED)
        self.assertEqual(sim.reports[2].status, OrderStatus.FILLED)
        self.assertEqual(sim.reports[3].status, OrderStatus.REJECTED)
        codes = [a.code for a in sim.alerts]
        self.assertIn("INVALID_TICK_PRICE", codes)
        self.assertIn("PROMPT_CONCENTRATION_LIMIT_EXCEEDED", codes)


if __name__ == "__main__":
    unittest.main()
