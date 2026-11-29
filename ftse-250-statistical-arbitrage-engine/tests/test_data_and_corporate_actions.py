"""Phase 1 tests: contracts, exact Decimal rounding, corporate actions, fixtures, and config safety."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
import json
import math
from pathlib import Path
import tempfile
import unittest

from ftse250_statarb.config import load_config
from ftse250_statarb.data.store import MarketDataStore
from ftse250_statarb.data.synthetic import (
    generate_synthetic_ftse250_dataset,
    write_fixture_bundle,
)
from ftse250_statarb.models import gbx_to_gbp, q_cash, q_price

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "fixtures" / "ftse250_synthetic_v1"
DEFAULT_CONFIG = ROOT / "configs" / "default.json"


class TestFoundationAndContracts(unittest.TestCase):
    def test_exact_decimal_rounding_and_gbx_conversion(self) -> None:
        # Banker's rounding (ROUND_HALF_EVEN)
        self.assertEqual(q_cash(Decimal("10.005")), Decimal("10.00"))
        self.assertEqual(q_cash(Decimal("10.015")), Decimal("10.02"))
        self.assertEqual(q_price(Decimal("4.12345")), Decimal("4.1234"))
        self.assertEqual(gbx_to_gbp(Decimal("425.50")), Decimal("4.2550"))

    def test_synthetic_generator_determinism_and_provenance(self) -> None:
        b1 = generate_synthetic_ftse250_dataset(seed=12345, num_days=180)
        b2 = generate_synthetic_ftse250_dataset(seed=12345, num_days=180)
        self.assertEqual(b1.bars, b2.bars)
        self.assertEqual(b1.borrow_quotes, b2.borrow_quotes)
        self.assertTrue(b1.provenance.is_synthetic)
        self.assertEqual(b1.provenance.currency, "GBP")
        self.assertEqual(b1.provenance.timezone, "Europe/London")
        self.assertIn("MIT", b1.provenance.licence)

        with tempfile.TemporaryDirectory() as tmp:
            c1 = write_fixture_bundle(b1, Path(tmp) / "run1")
            c2 = write_fixture_bundle(b2, Path(tmp) / "run2")
            self.assertEqual(c1, c2)

    def test_corporate_action_split_and_dividend_continuity(self) -> None:
        store = MarketDataStore.from_fixture_dir(FIXTURE_DIR)
        try:
            dates = store.trading_dates
            # Find ALBN 2-for-1 split date
            split_actions = [
                ca for ca in store.get_corporate_actions("ALBN") if ca.action_type.value == "SPLIT"
            ]
            self.assertEqual(len(split_actions), 1)
            ex_date = split_actions[0].ex_date
            ex_idx = dates.index(ex_date)
            prev_bar = store.get_bar(dates[ex_idx - 1], "ALBN")
            ex_bar = store.get_bar(ex_date, "ALBN")
            assert prev_bar is not None and ex_bar is not None

            # Raw close drops roughly in half across the 2-for-1 split
            raw_ratio = float(ex_bar.raw_close_gbp / prev_bar.raw_close_gbp)
            self.assertLess(raw_ratio, 0.65)
            self.assertGreater(raw_ratio, 0.35)

            # Adjusted close remains smooth (normal single-day equity return, no 50% cliff)
            adj_ret = abs(math.log(float(ex_bar.adj_close_gbp / prev_bar.adj_close_gbp)))
            self.assertLess(adj_ret, 0.12)
        finally:
            store.close()

    def test_point_in_time_index_membership_and_sql_store(self) -> None:
        store = MarketDataStore.from_fixture_dir(FIXTURE_DIR)
        try:
            dates = store.trading_dates
            # KSTL joins at day index 130; LNDR exits at day index 250
            early_date = dates[50]
            mid_date = dates[180]
            late_date = dates[300]

            self.assertFalse(store.is_index_member("KSTL", early_date))
            self.assertTrue(store.is_index_member("KSTL", mid_date))
            self.assertTrue(store.is_index_member("LNDR", early_date))
            self.assertFalse(store.is_index_member("LNDR", late_date))

            # SQL catalog matches domain point-in-time check
            early_sql = store.point_in_time_members_sql(early_date)
            late_sql = store.point_in_time_members_sql(late_date)
            self.assertNotIn("KSTL", early_sql)
            self.assertIn("LNDR", early_sql)
            self.assertIn("KSTL", late_sql)
            self.assertNotIn("LNDR", late_sql)
        finally:
            store.close()

    def test_config_rejects_secrets_and_live_mode_and_zero_delay(self) -> None:
        base = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmp:
            # Secret key rejection
            bad_secret = dict(base)
            bad_secret["broker_api_key"] = "should-fail"
            p1 = Path(tmp) / "secret.json"
            p1.write_text(json.dumps(bad_secret), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(p1)

            # Live trading mode rejection
            bad_mode = dict(base)
            bad_mode["mode"] = "live_trading"
            p2 = Path(tmp) / "live.json"
            p2.write_text(json.dumps(bad_mode), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(p2)

            # Zero execution delay rejection (prevents same-bar lookahead)
            bad_delay = json.loads(json.dumps(base))
            bad_delay["execution"]["execution_delay_bars"] = 0
            p3 = Path(tmp) / "delay.json"
            p3.write_text(json.dumps(bad_delay), encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(p3)


if __name__ == "__main__":
    unittest.main()
