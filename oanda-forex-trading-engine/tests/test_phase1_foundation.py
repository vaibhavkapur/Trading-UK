"""Phase 1 tests: practice guardrails, secrets, instrument pip math, signed units, FX conversion."""

from __future__ import annotations

import asyncio
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from oanda_engine.config import EngineConfig, validate_practice_url
from oanda_engine.conversion import FXConverter
from oanda_engine.instruments import InstrumentCatalog, signed_units_to_side
from oanda_engine.models import PriceQuote
from oanda_engine.transport import FixtureTransport
from oanda_engine.types import (
    ConfigurationError,
    ConversionError,
    LiveEndpointForbiddenError,
    OrderSide,
    SecretToken,
    to_decimal,
)

ROOT = Path(__file__).resolve().parent.parent


class TestPhase1Foundation(unittest.TestCase):
    def setUp(self) -> None:
        self.config = EngineConfig.load(ROOT / "configs" / "default_practice.json", base_dir=ROOT)
        self.transport = FixtureTransport(self.config)
        payload = asyncio.run(self.transport.get_instruments())
        self.catalog = InstrumentCatalog.from_v20_payload(payload)

    def test_practice_only_guardrails_reject_live_hosts_and_envs(self) -> None:
        with self.assertRaises(LiveEndpointForbiddenError):
            validate_practice_url("https://api-fxtrade.oanda.com", stream=False)
        with self.assertRaises(LiveEndpointForbiddenError):
            validate_practice_url("https://stream-fxtrade.oanda.com", stream=True)
        with self.assertRaises(LiveEndpointForbiddenError):
            EngineConfig(environment="live")
        with self.assertRaises(ConfigurationError):
            validate_practice_url("http://api-fxpractice.oanda.com", stream=False)
        with self.assertRaises(ConfigurationError):
            EngineConfig(transport="http", api_token=SecretToken(""))

    def test_secret_token_never_leaks_in_repr_str_or_summary(self) -> None:
        raw_secret = "oanda-practice-super-secret-token-12345"
        token = SecretToken(raw_secret)
        self.assertNotIn(raw_secret, repr(token))
        self.assertNotIn(raw_secret, str(token))
        self.assertEqual(token.reveal(), raw_secret)

        cfg = EngineConfig(transport="fixture", api_token=token)
        summary = cfg.safe_summary()
        self.assertNotIn(raw_secret, str(summary))
        self.assertTrue(summary["api_token_configured"])

    def test_signed_units_and_exact_decimal_enforcement(self) -> None:
        self.assertEqual(signed_units_to_side(Decimal("10000")), OrderSide.BUY)
        self.assertEqual(signed_units_to_side(Decimal("-10000")), OrderSide.SELL)
        with self.assertRaises(ValueError):
            signed_units_to_side(Decimal("0"))
        with self.assertRaises(TypeError):
            to_decimal(1.2742)  # type: ignore[arg-type]

    def test_instrument_pip_location_and_conversion_metadata(self) -> None:
        gbpusd = self.catalog.get("GBP_USD")
        usdjpy = self.catalog.get("USD_JPY")
        self.assertEqual(gbpusd.pip_location, -4)
        self.assertEqual(gbpusd.pip_size, Decimal("0.0001"))
        self.assertEqual(gbpusd.display_precision, 5)
        self.assertEqual(usdjpy.pip_location, -2)
        self.assertEqual(usdjpy.pip_size, Decimal("0.01"))
        self.assertEqual(usdjpy.display_precision, 3)

        # 43 pips on GBP_USD = 0.00430; 25 pips on USD_JPY = 0.250
        self.assertEqual(
            self.catalog.price_delta_to_pips("GBP_USD", Decimal("0.00430")),
            Decimal("43.00"),
        )
        self.assertEqual(
            self.catalog.pips_to_price_delta("GBP_USD", Decimal("43")),
            Decimal("0.00430"),
        )
        self.assertEqual(
            self.catalog.price_delta_to_pips("USD_JPY", Decimal("0.250")),
            Decimal("25.00"),
        )
        self.assertEqual(
            self.catalog.pip_value_quote("GBP_USD", Decimal("-25000")),
            Decimal("2.5000"),
        )
        self.assertEqual(
            self.catalog.pip_value_quote("USD_JPY", Decimal("10000")),
            Decimal("100.00"),
        )

        # Unit precision validation rejects fractional units when tradeUnitsPrecision == 0
        with self.assertRaises(ValueError):
            self.catalog.validate_units("GBP_USD", Decimal("100.5"))
        with self.assertRaises(ValueError):
            self.catalog.validate_units("GBP_USD", Decimal("0"))

    def test_fx_converter_direct_inverse_triangulated_and_missing_path(self) -> None:
        now = datetime(2026, 6, 10, 8, 0, tzinfo=timezone.utc)
        quotes = {
            "GBP_USD": PriceQuote("GBP_USD", now, Decimal("1.27400"), Decimal("1.27420"), Decimal("1.27385"), Decimal("1.27435"), True),
            "USD_JPY": PriceQuote("USD_JPY", now, Decimal("156.400"), Decimal("156.430"), Decimal("156.380"), Decimal("156.450"), True),
        }
        converter = FXConverter(quotes)

        # Direct: GBP -> USD
        usd_amt, direct_f = converter.convert(Decimal("1000"), "GBP", "USD", mode="mid")
        self.assertEqual(direct_f.convention, "direct")
        self.assertEqual(usd_amt, Decimal("1274.1000"))

        # Inverse: USD -> GBP
        gbp_amt, inv_f = converter.convert(Decimal("1274.10"), "USD", "GBP", mode="mid")
        self.assertEqual(inv_f.convention, "inverse")
        self.assertAlmostEqual(float(gbp_amt), 1000.0, places=3)

        # Triangulated: JPY -> USD -> GBP (since GBP_JPY is not in quotes)
        jpy_in_gbp, tri_f = converter.convert(Decimal("199290"), "JPY", "GBP", mode="mid")
        self.assertEqual(tri_f.convention, "triangulated")
        self.assertEqual(tri_f.path, ("USD_JPY", "GBP_USD"))
        self.assertGreater(jpy_in_gbp, Decimal("990"))
        self.assertLess(jpy_in_gbp, Decimal("1010"))

        # Positive vs negative P&L conversion uses bid/ask conservatively
        pos_gbp, _ = converter.convert_pnl(Decimal("100"), "USD", "GBP")
        neg_gbp, _ = converter.convert_pnl(Decimal("-100"), "USD", "GBP")
        self.assertLess(pos_gbp, abs(neg_gbp))

        # Missing currency path fails explicitly
        with self.assertRaises(ConversionError):
            converter.convert(Decimal("100"), "CHF", "GBP")


if __name__ == "__main__":
    unittest.main()
