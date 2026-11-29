"""Phase 1 tests: GBX/GBP exact normalization, validation failures, and fixture loaders."""

from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from uk_equity_scanner.adapters.fixture_loader import (
    LocalFixtureRepository,
    load_alert_rules,
    load_config,
)
from uk_equity_scanner.domain.currency import (
    CurrencyNormalizationError,
    compute_market_cap_gbp,
    compute_notional_gbp,
    normalize_to_gbp,
)
from uk_equity_scanner.domain.models import parse_decimal, parse_utc_timestamp

PROJECT_ROOT = Path(__file__).resolve().parents[1]


class TestCurrencyNormalizationAndLoaders(unittest.TestCase):
    def test_gbx_versus_gbp_yields_exact_market_value(self) -> None:
        # LSE equity quoted in GBX (pence): 2750.50p = £27.5050
        gbx_price = Decimal("2750.50")
        self.assertEqual(normalize_to_gbp(gbx_price, "GBX"), Decimal("27.5050"))
        gbx_mcap = compute_market_cap_gbp(gbx_price, "GBX", 1_000_000)
        self.assertEqual(gbx_mcap, Decimal("27505000.00"))

        # LSE ETF/Trust quoted in GBP (pounds): £27.5050 stays £27.5050 (NOT divided by 100!)
        gbp_price = Decimal("27.5050")
        self.assertEqual(normalize_to_gbp(gbp_price, "GBP"), Decimal("27.5050"))
        gbp_mcap = compute_market_cap_gbp(gbp_price, "GBP", 1_000_000)
        self.assertEqual(gbp_mcap, Decimal("27505000.00"))

        # Same numeric figure in GBX vs GBP differs by exact 100x
        mcap_as_gbx = compute_market_cap_gbp(Decimal("10.00"), "GBX", 1_000_000)
        mcap_as_gbp = compute_market_cap_gbp(Decimal("10.00"), "GBP", 1_000_000)
        self.assertEqual(mcap_as_gbx, Decimal("100000.00"))
        self.assertEqual(mcap_as_gbp, Decimal("10000000.00"))
        self.assertEqual(mcap_as_gbp / mcap_as_gbx, Decimal("100"))

    def test_notional_value_gbx_and_gbp(self) -> None:
        self.assertEqual(
            compute_notional_gbp(Decimal("545.25"), "GBX", 2_000_000),
            Decimal("10905000.00"),
        )
        self.assertEqual(
            compute_notional_gbp(Decimal("8.4200"), "GBP", 2_000_000),
            Decimal("16840000.00"),
        )

    def test_currency_and_timestamp_failure_cases(self) -> None:
        with self.assertRaises(CurrencyNormalizationError):
            normalize_to_gbp(Decimal("100.00"), "USD")
        with self.assertRaises(CurrencyNormalizationError):
            normalize_to_gbp(Decimal("0"), "GBX")
        with self.assertRaises(CurrencyNormalizationError):
            normalize_to_gbp(Decimal("-15.0"), "GBX")
        with self.assertRaises(CurrencyNormalizationError):
            compute_market_cap_gbp(Decimal("100.0"), "GBX", 0)
        with self.assertRaises(CurrencyNormalizationError):
            compute_notional_gbp(Decimal("100.0"), "GBX", -10)
        with self.assertRaises(ValueError):
            parse_utc_timestamp("2026-03-10T15:30:00")  # naive timestamp rejected
        with self.assertRaises(ValueError):
            parse_decimal("NaN", "price")

    def test_fixture_loaders_load_synthetic_universe(self) -> None:
        config = load_config(PROJECT_ROOT / "configs" / "scanner_config_v1.json")
        rules = load_alert_rules(PROJECT_ROOT / "configs" / "alert_rules.json")
        repo = LocalFixtureRepository(PROJECT_ROOT / config.fixtures_dir)

        instruments = repo.load_instruments()
        quotes = repo.load_quotes()
        bars = repo.load_ohlcv_bars()
        stmts = repo.load_financial_statements()

        self.assertEqual(config.config_version, "1.0.0")
        self.assertGreaterEqual(len(rules), 3)
        self.assertGreaterEqual(len(instruments), 15)
        self.assertGreater(len(quotes), 15)
        self.assertGreater(len(bars), 500)
        self.assertGreater(len(stmts), 20)

        currencies = {i.exchange_currency for i in instruments}
        self.assertEqual(currencies, {"GBX", "GBP"})


if __name__ == "__main__":
    unittest.main()
