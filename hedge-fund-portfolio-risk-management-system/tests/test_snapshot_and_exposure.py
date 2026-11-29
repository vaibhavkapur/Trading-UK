"""Unit and hand-calculated reconciliation tests for GBP valuation and exposure."""

from __future__ import annotations

import unittest
from decimal import Decimal
from pathlib import Path

from hedge_fund_risk.config import load_config
from hedge_fund_risk.exposure import compute_exposure_summary
from hedge_fund_risk.snapshot import (
    build_valuation_snapshot,
    load_market_payload,
    load_positions_payload,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class TestSnapshotAndExposure(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config(REPO_ROOT / "configs" / "default_risk_config.json")
        self.positions, _ = load_positions_payload(REPO_ROOT / "fixtures" / "positions.json")
        self.market, _ = load_market_payload(REPO_ROOT / "fixtures" / "market_snapshot.json")

    def test_fixture_valuation_and_exposure_reconcile_to_gbp_nav(self) -> None:
        snap = build_valuation_snapshot(self.positions, self.market, self.config)
        self.assertTrue(snap.is_complete)
        self.assertEqual(snap.missing_prices, ())
        self.assertEqual(snap.missing_fx, ())

        exp = compute_exposure_summary(snap)
        self.assertEqual(exp.reconciliation_nav_diff_gbp, Decimal("0.00"))
        self.assertEqual(exp.reconciliation_gross_diff_gbp, Decimal("0.00"))
        self.assertEqual(exp.reconciliation_net_diff_gbp, Decimal("0.00"))

        # Sum of positions + cash == NAV
        pos_sum = sum((vp.market_value_gbp for vp in snap.valued_positions), Decimal("0.00"))
        cash_sum = sum((vc.gbp_value for vc in snap.valued_cash), Decimal("0.00"))
        self.assertEqual(pos_sum + cash_sum, exp.nav_gbp)

        # Gross == long + |short|, Net == long + short
        self.assertEqual(exp.long_exposure_gbp + abs(exp.short_exposure_gbp), exp.gross_exposure_gbp)
        self.assertEqual(exp.long_exposure_gbp + exp.short_exposure_gbp, exp.net_exposure_gbp)

        # Currency net exposures (positions + cash) sum exactly to GBP NAV
        ccy_net_sum = sum((g.net_gbp for g in exp.by_currency), Decimal("0.00"))
        self.assertEqual(ccy_net_sum, exp.nav_gbp)

    def test_hand_calculated_mini_portfolio_reconciliation(self) -> None:
        """Verify exact hand-calculated GBP NAV, gross/net, leverage, FX, factor & DV01."""
        # Portfolio:
        # 1) Long 1,000 UK equity @ £100 = +£100,000 (beta UK_EQUITY=1.2)
        # 2) Short 500 US equity @ $200, FX USD->GBP = 0.80 => -$100,000 * 0.80 = -£80,000 (beta US_EQUITY=1.0)
        # 3) Long £100,000 face UK Gilt @ 95.00 (mult 0.01) => +£95,000 (UK_RATES_BP beta = -0.0007 => DV01 = -£66.50)
        # Cash: +£185,000 GBP, +$125,000 USD * 0.80 = +£100,000
        # Totals:
        #   Total Positions MV = £100,000 - £80,000 + £95,000 = £115,000
        #   Total Cash = £185,000 + £100,000 = £285,000
        #   GBP NAV = £400,000
        #   Long = £195,000, Short = -£80,000, Gross = £275,000 (0.6875x), Net = £115,000 (28.75%)
        #   USD Net Exposure = -£80,000 (equity) + £100,000 (cash) = +£20,000 (5.0% NAV)
        mini_pos = {
            "fund_id": "HAND_CALC",
            "as_of_date": "2026-06-15",
            "as_of_timestamp": "2026-06-15T16:30:00+01:00",
            "base_currency": "GBP",
            "cash_balances": [
                {"currency": "GBP", "amount": "185000.00"},
                {"currency": "USD", "amount": "125000.00"},
            ],
            "positions": [
                {
                    "instrument_id": "EQ_UK",
                    "name": "UK Co",
                    "asset_class": "equity",
                    "sector": "Industrials",
                    "region": "UK",
                    "currency": "GBP",
                    "quantity": "1000",
                    "contract_multiplier": "1",
                },
                {
                    "instrument_id": "EQ_US",
                    "name": "US Co",
                    "asset_class": "equity",
                    "sector": "Tech",
                    "region": "US",
                    "currency": "USD",
                    "quantity": "-500",
                    "contract_multiplier": "1",
                },
                {
                    "instrument_id": "GILT_10Y",
                    "name": "UK Gilt",
                    "asset_class": "rates",
                    "sector": "Sovereign",
                    "region": "UK",
                    "currency": "GBP",
                    "quantity": "100000",
                    "contract_multiplier": "0.01",
                },
            ],
        }
        mini_mkt = {
            "fx_rates_to_gbp": {
                "GBP": {"rate": "1.0", "timestamp": "2026-06-15T16:30:00+01:00", "source": "TEST"},
                "USD": {"rate": "0.80", "timestamp": "2026-06-15T16:25:00+01:00", "source": "TEST"},
            },
            "quotes": {
                "EQ_UK": {
                    "price": "100.00",
                    "currency": "GBP",
                    "timestamp": "2026-06-15T16:29:00+01:00",
                    "adv_units": "50000",
                    "bid_ask_bps": 5.0,
                    "factor_betas": {"UK_EQUITY": 1.2},
                },
                "EQ_US": {
                    "price": "200.00",
                    "currency": "USD",
                    "timestamp": "2026-06-15T16:29:00+01:00",
                    "adv_units": "50000",
                    "bid_ask_bps": 5.0,
                    "factor_betas": {"US_EQUITY": 1.0},
                },
                "GILT_10Y": {
                    "price": "95.00",
                    "currency": "GBP",
                    "timestamp": "2026-06-15T16:29:00+01:00",
                    "adv_units": "500000",
                    "bid_ask_bps": 4.0,
                    "modified_duration": 7.0,
                    "factor_betas": {"UK_RATES_BP": -0.0007},
                },
            },
        }
        snap = build_valuation_snapshot(mini_pos, mini_mkt, self.config)
        exp = compute_exposure_summary(snap)

        self.assertEqual(exp.total_positions_mv_gbp, Decimal("115000.00"))
        self.assertEqual(exp.total_cash_gbp, Decimal("285000.00"))
        self.assertEqual(exp.nav_gbp, Decimal("400000.00"))
        self.assertEqual(exp.long_exposure_gbp, Decimal("195000.00"))
        self.assertEqual(exp.short_exposure_gbp, Decimal("-80000.00"))
        self.assertEqual(exp.gross_exposure_gbp, Decimal("275000.00"))
        self.assertEqual(exp.net_exposure_gbp, Decimal("115000.00"))
        self.assertAlmostEqual(exp.gross_leverage, 0.6875, places=6)
        self.assertAlmostEqual(exp.net_leverage, 0.2875, places=6)
        self.assertEqual(exp.non_gbp_net_exposure_gbp, Decimal("20000.00"))
        self.assertAlmostEqual(exp.abs_non_gbp_net_pct_nav, 0.05, places=6)
        self.assertAlmostEqual(exp.factor_exposures_gbp["UK_EQUITY"], 120000.0, places=2)
        self.assertAlmostEqual(exp.factor_exposures_gbp["US_EQUITY"], -80000.0, places=2)
        self.assertAlmostEqual(exp.dv01_gbp["UK_RATES_BP"], -66.50, places=2)
        self.assertEqual(exp.reconciliation_nav_diff_gbp, Decimal("0.00"))


if __name__ == "__main__":
    unittest.main()
