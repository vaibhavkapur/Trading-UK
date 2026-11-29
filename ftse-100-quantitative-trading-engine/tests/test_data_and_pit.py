"""Tests for synthetic FTSE dataset, PIT membership, corporate actions, and data validation."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal
import tempfile
from pathlib import Path
import unittest

from ftse_quant.config import BacktestConfig, CostConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.data.synthetic import (
    SyntheticDataset,
    export_dataset_to_fixtures,
    generate_synthetic_ftse_dataset,
    load_dataset_from_fixtures,
)
from ftse_quant.data.validation import validate_dataset
from ftse_quant.execution.simulator import EventFillSimulator
from ftse_quant.models import (
    CorporateAction,
    CorporateActionType,
    DataProvenance,
    IndexMembership,
    LSE_OPEN_TIME,
    Order,
    OrderReason,
    PriceBar,
    Security,
    Side,
    gbx_to_gbp,
    session_timestamp_utc,
)


class TestDataAndPointInTime(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dataset = generate_synthetic_ftse_dataset(seed=42)
        cls.store = PointInTimeStore.from_dataset(cls.dataset)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.store.close()

    def test_dataset_validation_and_fixture_roundtrip(self) -> None:
        report = validate_dataset(self.dataset)
        self.assertTrue(report.passed, msg=f"Validation errors: {report.errors}")
        self.assertEqual(report.stats["securities"], 24)
        self.assertGreater(report.stats["price_bars"], 25_000)

        with tempfile.TemporaryDirectory() as tmp:
            fixtures_dir = Path(tmp) / "synth"
            export_dataset_to_fixtures(self.dataset, fixtures_dir)
            reloaded = load_dataset_from_fixtures(fixtures_dir)
            with PointInTimeStore.from_dataset(reloaded) as store2:
                self.assertEqual(self.store.dataset_hash(), store2.dataset_hash())

    def test_validation_catches_bad_data_failure_cases(self) -> None:
        bad_bar = PriceBar(
            ticker="SYN_ASTR",
            trading_date=date(2024, 1, 2),
            open=Decimal("10.0000"),
            high=Decimal("9.0000"),  # Invalid: high < open
            low=Decimal("8.0000"),
            close=Decimal("9.5000"),
            volume=-10,  # Invalid: negative volume
        )
        bad_ca = CorporateAction(
            ticker="SYN_ASTR",
            ex_date=date(2024, 1, 3),
            action_type=CorporateActionType.SPLIT,
            ratio=Decimal("0"),  # Invalid: non-positive split ratio
        )
        bad_ds = SyntheticDataset(
            provenance=DataProvenance(source="", as_of_utc="", revision="", licence=""),
            securities=(
                Security(ticker="SYN_ASTR", name="Test", sector="Healthcare", isin="GB00TEST0001"),
            ),
            memberships=(
                IndexMembership(
                    index_name="SYNTH_FTSE100",
                    ticker="SYN_ASTR",
                    effective_from=date(2024, 1, 10),
                    effective_to=date(2024, 1, 5),  # Invalid interval
                ),
            ),
            corporate_actions=(bad_ca,),
            price_bars=(bad_bar,),
        )
        report = validate_dataset(bad_ds)
        self.assertFalse(report.passed)
        self.assertGreaterEqual(len(report.errors), 5)

    def test_delisted_names_remain_in_historical_universe(self) -> None:
        early_universe = self.store.get_universe("SYNTH_FTSE100", date(2020, 6, 15))
        late_universe = self.store.get_universe("SYNTH_FTSE100", date(2024, 9, 15))

        # Delisted names MUST be present historically (no survivorship bias)
        self.assertIn("SYN_CARL", early_universe)
        self.assertIn("SYN_DEBN", early_universe)
        # And absent after removal/delisting
        self.assertNotIn("SYN_CARL", late_universe)
        self.assertNotIn("SYN_DEBN", late_universe)

        # Late entrants absent before promotion, present after
        self.assertNotIn("SYN_HALE", early_universe)
        self.assertNotIn("SYN_DARK", early_universe)
        self.assertIn("SYN_HALE", late_universe)
        self.assertIn("SYN_DARK", late_universe)

    def test_split_adjustment_eliminates_artificial_price_discontinuity(self) -> None:
        # SYN_ASTR has a 2-for-1 split on 2021-06-15
        split_date = date(2021, 6, 15)
        series = self.store.get_adjusted_close_series(
            "SYN_ASTR", as_of_date=date(2021, 6, 18), lookback_bars=10, include_dividends=False
        )
        by_date = dict(series)
        prev_dates = [d for d in by_date if d < split_date]
        self.assertTrue(prev_dates)
        prev_d = max(prev_dates)

        raw_prev = self.store.get_raw_bar("SYN_ASTR", prev_d)
        raw_split = self.store.get_raw_bar("SYN_ASTR", split_date)
        assert raw_prev is not None and raw_split is not None

        # Raw price drops roughly by half on 2-for-1 split
        raw_jump = float(raw_split.close / raw_prev.close) - 1.0
        self.assertLess(raw_jump, -0.35)

        # Split-adjusted series is continuous (daily move within normal synthetic bounds)
        adj_jump = (by_date[split_date] / by_date[prev_d]) - 1.0
        self.assertLess(abs(adj_jump), 0.25)

    def test_portfolio_split_preserves_economic_value_and_cash_in_lieu(self) -> None:
        # Mini deterministic dataset: 1 stock with 2-for-1 split then 1-for-5 reverse split
        sec = Security(ticker="SYN_SPLT", name="SplitTest plc", sector="Industrials", isin="GB00SPLT0001")
        mem = IndexMembership(index_name="TEST", ticker="SYN_SPLT", effective_from=date(2024, 1, 2))
        bars = (
            PriceBar("SYN_SPLT", date(2024, 1, 2), Decimal("100.0000"), Decimal("100.0000"), Decimal("100.0000"), Decimal("100.0000"), 100000),
            # 2-for-1 split on Jan 3: raw price halves cleanly to 50.0000 (0% economic return)
            PriceBar("SYN_SPLT", date(2024, 1, 3), Decimal("50.0000"), Decimal("50.0000"), Decimal("50.0000"), Decimal("50.0000"), 200000),
            # 1-for-5 reverse split on Jan 4: raw price 5x to 250.0000 (0% economic return)
            PriceBar("SYN_SPLT", date(2024, 1, 4), Decimal("250.0000"), Decimal("250.0000"), Decimal("250.0000"), Decimal("250.0000"), 40000),
        )
        actions = (
            CorporateAction("SYN_SPLT", date(2024, 1, 3), CorporateActionType.SPLIT, ratio=Decimal("2")),
            CorporateAction("SYN_SPLT", date(2024, 1, 4), CorporateActionType.SPLIT, ratio=Decimal("0.2")),
        )
        ds = SyntheticDataset(
            provenance=DataProvenance("unit-test", "2024-01-04T16:30:00Z", "1", "SYNTHETIC-CC0-1.0"),
            securities=(sec,),
            memberships=(mem,),
            corporate_actions=actions,
            price_bars=bars,
        )

        cfg = BacktestConfig(
            index_name="TEST",
            initial_capital_gbp=Decimal("10000.00"),
            costs=CostConfig.zero_cost(),
        )
        with PointInTimeStore.from_dataset(ds) as mini_store:
            sim = EventFillSimulator(mini_store, cfg)
            # Buy 11 shares on Jan 2 @ 100.00 (notional = 1,100.00; leaves 8,900.00 cash)
            buy_order = Order(
                client_order_id="ord-1",
                correlation_id="corr-1",
                ticker="SYN_SPLT",
                side=Side.BUY,
                quantity=11,
                signal_date=date(2024, 1, 1),
                execution_date=date(2024, 1, 2),
                reference_price=Decimal("100.0000"),
                reason=OrderReason.REBALANCE,
                estimated_notional=Decimal("1100.00"),
            )
            s1 = sim.process_trading_day(date(2024, 1, 2), [buy_order])
            self.assertEqual(s1.nav, Decimal("10000.00"))
            self.assertEqual(sim.positions["SYN_SPLT"], 11)

            # Jan 3: 2-for-1 split -> 22 shares @ 50.00 = 1,100.00 -> NAV unchanged at 10,000.00
            s2 = sim.process_trading_day(date(2024, 1, 3), [])
            self.assertEqual(sim.positions["SYN_SPLT"], 22)
            self.assertEqual(s2.nav, Decimal("10000.00"))
            self.assertAlmostEqual(s2.daily_return, 0.0, places=9)

            # Jan 4: 1-for-5 reverse split -> 22 * 0.2 = 4.4 shares -> 4 shares @ 250 (=1,000) + 0.4*250 (=100) cash-in-lieu
            s3 = sim.process_trading_day(date(2024, 1, 4), [])
            self.assertEqual(sim.positions["SYN_SPLT"], 4)
            self.assertEqual(s3.nav, Decimal("10000.00"))
            self.assertAlmostEqual(s3.daily_return, 0.0, places=9)

            recon = sim.reconcile_accounting()
            self.assertTrue(recon.reconciled)
            self.assertEqual(recon.discrepancy_gbp, Decimal("0.00"))

    def test_currency_and_lse_timezone_helpers(self) -> None:
        self.assertEqual(gbx_to_gbp(Decimal("1245.50")), Decimal("12.4550"))
        # Winter (GMT = UTC+0): 08:00 Europe/London == 08:00Z
        self.assertEqual(session_timestamp_utc(date(2024, 1, 15), LSE_OPEN_TIME), "2024-01-15T08:00:00Z")
        # Summer (BST = UTC+1): 08:00 Europe/London == 07:00Z
        self.assertEqual(session_timestamp_utc(date(2024, 7, 15), LSE_OPEN_TIME), "2024-07-15T07:00:00Z")


if __name__ == "__main__":
    unittest.main()
