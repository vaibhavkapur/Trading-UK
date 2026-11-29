"""Phase 1 & 3 tests: contract metadata, exercise-style controls, timezones, stale data, and audit logging."""

from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from options_engine.config import load_config
from options_engine.models import (
    ContractSpec,
    Currency,
    ExerciseStyle,
    MarketDataProvenance,
    MarketDataSnapshot,
    OptionType,
    PricingModel,
    PricingRequest,
    UnderlyingType,
)
from options_engine.service import PricingService
from options_engine.validation import (
    ModelMismatchError,
    StaleMarketDataError,
    UnsupportedExerciseStyleError,
    ValidationError,
)


class TestContractsAndValidation(unittest.TestCase):
    def setUp(self) -> None:
        self.config = load_config()
        self.service = PricingService(self.config)
        self.val_time = datetime(2026, 6, 15, 10, 0, 0, tzinfo=timezone.utc)
        self.prov = MarketDataProvenance(
            source="unit_test_synthetic",
            as_of=self.val_time - timedelta(minutes=5),
            revision="r1",
            licence="CC0-1.0",
        )
        self.ukx_contract = ContractSpec(
            contract_id="UKX_C8200",
            underlying="UKX",
            underlying_type=UnderlyingType.EQUITY_INDEX,
            option_type=OptionType.CALL,
            strike=Decimal("8200"),
            expiry=datetime(2026, 9, 18, 10, 15, 0, tzinfo=timezone.utc),
            exercise_style=ExerciseStyle.EUROPEAN,
            currency=Currency.GBP,
            multiplier=Decimal("10"),
        )
        self.ukx_market = MarketDataSnapshot(
            underlying="UKX",
            spot_or_forward=8200.0,
            risk_free_rate=0.045,
            dividend_yield=0.036,
            volatility=0.17,
            provenance=self.prov,
        )

    def test_rejects_american_and_bermudan_exercise_styles(self) -> None:
        for bad_style in (ExerciseStyle.AMERICAN, ExerciseStyle.BERMUDAN):
            bad_contract = replace(self.ukx_contract, exercise_style=bad_style)
            with self.assertRaises(UnsupportedExerciseStyleError) as ctx:
                self.service.price(
                    PricingRequest(contract=bad_contract, market=self.ukx_market, valuation_time=self.val_time)
                )
            self.assertEqual(ctx.exception.error_code, "UNSUPPORTED_EXERCISE_STYLE")

    def test_rejects_naive_expiry_or_valuation_timestamps(self) -> None:
        naive_contract = replace(self.ukx_contract, expiry=datetime(2026, 9, 18, 10, 15, 0))
        with self.assertRaises(ValidationError):
            self.service.price(
                PricingRequest(contract=naive_contract, market=self.ukx_market, valuation_time=self.val_time)
            )
        with self.assertRaises(ValidationError):
            self.service.price(
                PricingRequest(
                    contract=self.ukx_contract,
                    market=self.ukx_market,
                    valuation_time=datetime(2026, 6, 15, 10, 0, 0),
                )
            )

    def test_rejects_stale_market_data_and_recovers_on_refresh(self) -> None:
        stale_prov = replace(self.prov, as_of=self.val_time - timedelta(hours=36))
        stale_market = replace(self.ukx_market, provenance=stale_prov)
        with self.assertRaises(StaleMarketDataError) as ctx:
            self.service.price(
                PricingRequest(contract=self.ukx_contract, market=stale_market, valuation_time=self.val_time)
            )
        self.assertEqual(ctx.exception.error_code, "STALE_MARKET_DATA")

        # Recovery with fresh timestamp succeeds and records audit trail
        ok = self.service.price(
            PricingRequest(
                contract=self.ukx_contract,
                market=self.ukx_market,
                valuation_time=self.val_time,
                correlation_id="corr-recovery-01",
            )
        )
        self.assertEqual(ok.correlation_id, "corr-recovery-01")
        self.assertEqual(ok.config_version, self.config.config_version)
        self.assertEqual(len(self.service.audit_log), 2)
        self.assertEqual(self.service.audit_log[0].status, "ERROR")
        self.assertEqual(self.service.audit_log[1].status, "OK")

    def test_model_routing_and_mismatch_rejection(self) -> None:
        # Equity index defaults to BSM and rejects BLACK76 override
        res_bsm = self.service.price(
            PricingRequest(contract=self.ukx_contract, market=self.ukx_market, valuation_time=self.val_time)
        )
        self.assertEqual(res_bsm.model, PricingModel.BSM)
        with self.assertRaises(ModelMismatchError):
            self.service.price(
                PricingRequest(
                    contract=self.ukx_contract,
                    market=self.ukx_market,
                    valuation_time=self.val_time,
                    model_override=PricingModel.BLACK76,
                )
            )

        # Futures contract defaults to BLACK76 and rejects BSM override
        fut_contract = replace(self.ukx_contract, contract_id="Z_C8200", underlying="Z_SEP26", underlying_type=UnderlyingType.FUTURES)
        fut_market = replace(self.ukx_market, underlying="Z_SEP26", dividend_yield=0.0)
        res_b76 = self.service.price(
            PricingRequest(contract=fut_contract, market=fut_market, valuation_time=self.val_time)
        )
        self.assertEqual(res_b76.model, PricingModel.BLACK76)
        with self.assertRaises(ModelMismatchError):
            self.service.price(
                PricingRequest(
                    contract=fut_contract,
                    market=fut_market,
                    valuation_time=self.val_time,
                    model_override=PricingModel.BSM,
                )
            )

    def test_rejects_crossed_quote_and_underlying_mismatch(self) -> None:
        crossed = replace(self.ukx_market, bid=150.0, ask=145.0)
        with self.assertRaises(ValidationError):
            self.service.price(
                PricingRequest(contract=self.ukx_contract, market=crossed, valuation_time=self.val_time)
            )

        wrong_und = replace(self.ukx_market, underlying="SX5E")
        with self.assertRaises(ValidationError):
            self.service.price(
                PricingRequest(contract=self.ukx_contract, market=wrong_und, valuation_time=self.val_time)
            )

    def test_decimal_money_rounding_semantics(self) -> None:
        res = self.service.price(
            PricingRequest(contract=self.ukx_contract, market=self.ukx_market, valuation_time=self.val_time)
        )
        self.assertIsInstance(res.unit_price_decimal, Decimal)
        self.assertIsInstance(res.contract_value, Decimal)
        self.assertEqual(res.unit_price_decimal.as_tuple().exponent, -6)
        self.assertEqual(res.contract_value.as_tuple().exponent, -2)


if __name__ == "__main__":
    unittest.main()
