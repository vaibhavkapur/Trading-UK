from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from gbp_fx.data.store import FXQuoteStore
from gbp_fx.data.synthetic import generate_synthetic_fx_fixtures, load_boe_reference_csv
from gbp_fx.data.validation import validate_candles, validate_reference_rates
from gbp_fx.models import FXCandle, FXQuote, QuoteType, ensure_utc
from gbp_fx.rates import (
    check_cross_rate_consistency,
    compute_currency_exposures,
    convert_amount_to_gbp,
    derive_cross_quote,
    invert_quote,
)


class TestPhase1DataAndRates(unittest.TestCase):
    def test_synthetic_fixture_generation_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            meta1 = generate_synthetic_fx_fixtures(out, seed=42, start_date="2024-01-02", end_date="2024-03-31")
            meta2 = generate_synthetic_fx_fixtures(out, seed=42, start_date="2024-01-02", end_date="2024-03-31")
            self.assertEqual(meta1["dataset_hash"], meta2["dataset_hash"])
            self.assertEqual(meta1["licence"], "SYNTHETIC-CC0-1.0")
            self.assertTrue(meta1["is_synthetic"])

            store = FXQuoteStore()
            try:
                store.load_fixture_directory(out)
                for pair in ("GBP/USD", "EUR/GBP", "GBP/JPY"):
                    candles = store.get_executable_candles(pair, include_missing=True)
                    self.assertGreater(len(candles), 100)
                    rep = validate_candles(candles)
                    self.assertTrue(rep.is_valid, f"Validation errors for {pair}: {rep.errors}")
                    refs = store.get_reference_rates(pair)
                    self.assertGreater(len(refs), 30)
                    rrep = validate_reference_rates(refs)
                    self.assertTrue(rrep.is_valid)
                    self.assertTrue(all(r.quote_type == QuoteType.REFERENCE for r in refs))
            finally:
                store.close()

    def test_executable_vs_reference_strict_separation_and_as_of_filter(self) -> None:
        store = FXQuoteStore()
        try:
            t1 = datetime(2024, 5, 1, 8, 0, tzinfo=timezone.utc)
            t2 = datetime(2024, 5, 1, 12, 0, tzinfo=timezone.utc)
            bad_candle = FXCandle(
                pair="GBP/USD",
                timestamp_utc=t1,
                bid_open=Decimal("1.25000"),
                bid_high=Decimal("1.25100"),
                bid_low=Decimal("1.24900"),
                bid_close=Decimal("1.25050"),
                ask_open=Decimal("1.25010"),
                ask_high=Decimal("1.25110"),
                ask_low=Decimal("1.24910"),
                ask_close=Decimal("1.25060"),
                quote_type=QuoteType.REFERENCE,
            )
            with self.assertRaises(ValueError):
                store.insert_executable_candles([bad_candle])

            good1 = FXCandle(
                pair="GBP/USD",
                timestamp_utc=t1,
                bid_open=Decimal("1.25000"),
                bid_high=Decimal("1.25100"),
                bid_low=Decimal("1.24900"),
                bid_close=Decimal("1.25050"),
                ask_open=Decimal("1.25010"),
                ask_high=Decimal("1.25110"),
                ask_low=Decimal("1.24910"),
                ask_close=Decimal("1.25060"),
                quote_type=QuoteType.EXECUTABLE,
            )
            good2 = FXCandle(
                pair="GBP/USD",
                timestamp_utc=t2,
                bid_open=Decimal("1.25050"),
                bid_high=Decimal("1.25200"),
                bid_low=Decimal("1.25000"),
                bid_close=Decimal("1.25150"),
                ask_open=Decimal("1.25060"),
                ask_high=Decimal("1.25210"),
                ask_low=Decimal("1.25010"),
                ask_close=Decimal("1.25160"),
                quote_type=QuoteType.EXECUTABLE,
            )
            store.insert_executable_candles([good1, good2])
            res = store.get_executable_candles("GBP/USD", as_of_utc=t1)
            self.assertEqual(len(res), 1)
            self.assertEqual(res[0].timestamp_utc, t1)
        finally:
            store.close()

    def test_boe_reference_csv_loader_marks_reference_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            csv_file = Path(tmp) / "boe_gbpusd.csv"
            csv_file.write_text(
                "Date,Spot exchange rate into US Dollar\n"
                "02 Jan 24,1.2645\n"
                "03 Jan 24,1.2662\n"
                "2024-01-04,1.2688\n",
                encoding="utf-8",
            )
            rates = load_boe_reference_csv(csv_file, pair="GBP/USD")
            self.assertEqual(len(rates), 3)
            for r in rates:
                self.assertEqual(r.quote_type, QuoteType.REFERENCE)
                self.assertEqual(r.source, "bank_of_england_iadb_reference")
                self.assertIsNotNone(r.timestamp_utc.tzinfo)

    def test_reciprocal_and_cross_rate_consistency_within_tolerance(self) -> None:
        ts = datetime(2024, 6, 10, 12, 0, tzinfo=timezone.utc)
        q_gu = FXQuote("GBP/USD", ts, Decimal("1.27200"), Decimal("1.27210"))
        q_eg = FXQuote("EUR/GBP", ts, Decimal("0.84600"), Decimal("0.84610"))
        q_gj = FXQuote("GBP/JPY", ts, Decimal("199.500"), Decimal("199.520"))

        # Reciprocal check: bid(USD/GBP) = 1 / ask(GBP/USD) <= ask(USD/GBP) = 1 / bid(GBP/USD)
        inv = invert_quote(q_gu)
        self.assertEqual(inv.pair, "USD/GBP")
        self.assertLess(inv.bid, inv.ask)
        round_trip = invert_quote(inv)
        ok_rt, rel_rt = check_cross_rate_consistency(q_gu.mid, round_trip.mid, Decimal("0.0000001"))
        self.assertTrue(ok_rt, f"Reciprocal error too large: {rel_rt}")

        # Cross checks: EUR/USD = EUR/GBP * GBP/USD; USD/JPY = GBP/JPY / GBP/USD; EUR/JPY = EUR/GBP * GBP/JPY
        eur_usd = derive_cross_quote(q_eg, q_gu)
        self.assertEqual(eur_usd.pair, "EUR/USD")
        self.assertLess(eur_usd.bid, eur_usd.ask)
        expected_eu = q_eg.mid * q_gu.mid
        ok_eu, _ = check_cross_rate_consistency(expected_eu, eur_usd.mid, Decimal("0.0001"))
        self.assertTrue(ok_eu)

        usd_jpy = derive_cross_quote(q_gu, q_gj)
        self.assertEqual(usd_jpy.pair, "USD/JPY")
        expected_uj = q_gj.mid / q_gu.mid
        ok_uj, _ = check_cross_rate_consistency(expected_uj, usd_jpy.mid, Decimal("0.0001"))
        self.assertTrue(ok_uj)

        eur_jpy = derive_cross_quote(q_eg, q_gj)
        self.assertEqual(eur_jpy.pair, "EUR/JPY")
        expected_ej = q_eg.mid * q_gj.mid
        ok_ej, _ = check_cross_rate_consistency(expected_ej, eur_jpy.mid, Decimal("0.0001"))
        self.assertTrue(ok_ej)

    def test_currency_exposure_decomposition_and_gbp_offset(self) -> None:
        ts = datetime(2024, 6, 10, 12, 0, tzinfo=timezone.utc)
        quotes = {
            "GBP/USD": FXQuote("GBP/USD", ts, Decimal("1.25000"), Decimal("1.25000")),
            "EUR/GBP": FXQuote("EUR/GBP", ts, Decimal("0.85000"), Decimal("0.85000")),
        }
        # Long 100,000 GBP/USD (+100k GBP, -125k USD) and Long 100,000 EUR/GBP (+100k EUR, -85k GBP)
        # Net GBP exposure should be +100,000 - 85,000 = +15,000 GBP!
        exposures = compute_currency_exposures(
            {"GBP/USD": Decimal("100000"), "EUR/GBP": Decimal("100000")},
            quotes,
        )
        self.assertEqual(exposures["GBP"][0], Decimal("15000.00"))
        self.assertEqual(exposures["GBP"][1], Decimal("15000.00"))
        self.assertEqual(exposures["EUR"][0], Decimal("100000.00"))
        self.assertEqual(exposures["EUR"][1], Decimal("85000.00"))
        self.assertEqual(exposures["USD"][0], Decimal("-125000.00"))
        self.assertEqual(exposures["USD"][1], Decimal("-100000.00"))
        # Net sum of GBP equivalents across all currencies is zero (self-financing spot FX!)
        total_gbp_eq = sum((v[1] for v in exposures.values()), Decimal("0.00"))
        self.assertEqual(total_gbp_eq, Decimal("0.00"))

        # Direct GBP conversion check
        self.assertEqual(convert_amount_to_gbp(Decimal("1250"), "USD", quotes), Decimal("1000.00"))

    def test_validator_rejects_crossed_quotes_and_naive_timestamps(self) -> None:
        with self.assertRaises(ValueError):
            ensure_utc(datetime(2024, 1, 1, 12, 0))

        t1 = datetime(2024, 5, 1, 8, 0, tzinfo=timezone.utc)
        crossed = FXCandle(
            pair="GBP/USD",
            timestamp_utc=t1,
            bid_open=Decimal("1.26000"),
            bid_high=Decimal("1.26100"),
            bid_low=Decimal("1.25900"),
            bid_close=Decimal("1.26050"),
            ask_open=Decimal("1.25900"),  # bid > ask!
            ask_high=Decimal("1.26110"),
            ask_low=Decimal("1.25890"),
            ask_close=Decimal("1.26060"),
        )
        rep = validate_candles([crossed])
        self.assertFalse(rep.is_valid)
        self.assertTrue(any("crossed bid > ask" in e for e in rep.errors))


if __name__ == "__main__":
    unittest.main()
