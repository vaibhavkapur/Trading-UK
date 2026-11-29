"""Phase 1 tests: Decimal contracts, currency conversion, order lifecycle, and safety guardrails."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import unittest

from uk_broker_gateway.clock import ManualClock, format_utc, parse_utc
from uk_broker_gateway.config import load_config
from uk_broker_gateway.domain import (
    AccountType,
    AssetClass,
    BrokerId,
    CanonicalOrder,
    CurrencyCode,
    FxRateTable,
    Instrument,
    InvalidDecimalError,
    InvalidStateTransitionError,
    Money,
    OrderSide,
    OrderState,
    OrderType,
    Price,
    ProductClass,
    Quantity,
    SafetyGuardrailError,
    TimeInForce,
    assert_valid_transition,
    to_decimal,
)


class TestPhase1Contracts(unittest.TestCase):
    def test_decimal_forbids_float_and_bool(self) -> None:
        with self.assertRaises(InvalidDecimalError):
            to_decimal(12.34, field_name="price")  # type: ignore[arg-type]
        with self.assertRaises(InvalidDecimalError):
            to_decimal(True, field_name="quantity")  # type: ignore[arg-type]
        with self.assertRaises(InvalidDecimalError):
            to_decimal("NaN", field_name="price")
        self.assertEqual(to_decimal("2650.50"), Decimal("2650.50"))
        self.assertEqual(to_decimal(100), Decimal("100"))

    def test_money_gbx_to_gbp_and_rounding(self) -> None:
        # 2649.50 GBX == 26.495 GBP -> rounds to 26.50 GBP via ROUND_HALF_EVEN
        pence = Money.of("2649.50", CurrencyCode.GBX)
        pounds = pence.to_major_unit()
        self.assertEqual(pounds.currency, CurrencyCode.GBP)
        self.assertEqual(pounds.amount, Decimal("26.50"))

        # Exact half-even check: 0.005 -> 0.00, 0.015 -> 0.02
        self.assertEqual(Money.of("1.005", "GBP").amount, Decimal("1.00"))
        self.assertEqual(Money.of("1.015", "GBP").amount, Decimal("1.02"))

        # JPY has 0 decimal places
        self.assertEqual(Money.of("1500.6", "JPY").amount, Decimal("1501"))

        # Cannot add different currencies
        with self.assertRaises(InvalidDecimalError):
            _ = Money.of("10.00", "GBP") + Money.of("10.00", "USD")

    def test_price_and_quantity_tick_lot_validation(self) -> None:
        px = Price(Decimal("2650.50"), CurrencyCode.GBX)
        self.assertTrue(px.is_on_tick(Decimal("0.50")))
        self.assertFalse(px.is_on_tick(Decimal("2.00")))
        settle = px.to_settlement_price()
        self.assertEqual(settle.currency, CurrencyCode.GBP)
        self.assertEqual(settle.value, Decimal("26.505"))

        qty = Quantity.positive("12.5")
        self.assertTrue(qty.is_fractional)
        self.assertFalse(qty.is_multiple_of(Decimal("1")))
        self.assertTrue(qty.is_multiple_of(Decimal("0.5")))

        with self.assertRaises(InvalidDecimalError):
            Quantity.positive("0")
        with self.assertRaises(InvalidDecimalError):
            Quantity.positive("-5")

    def test_fx_rate_table_conversion(self) -> None:
        fx = FxRateTable(
            {CurrencyCode.GBP: Decimal("1"), CurrencyCode.USD: Decimal("0.80")},
            as_of_utc="2026-11-28T10:00:00Z",
        )
        gbp = fx.convert_money_to_gbp(Money.of("100.00", CurrencyCode.USD))
        self.assertEqual(gbp, Money.of("80.00", CurrencyCode.GBP))

    def test_utc_clock_rejects_naive_datetime(self) -> None:
        with self.assertRaises(ValueError):
            ManualClock(datetime(2026, 11, 28, 10, 0, 0))
        with self.assertRaises(ValueError):
            parse_utc("2026-11-28T10:00:00")
        dt = parse_utc("2026-11-28T10:00:00Z")
        self.assertEqual(format_utc(dt), "2026-11-28T10:00:00Z")

    def test_product_class_distinction(self) -> None:
        cash_eq = Instrument(
            canonical_symbol="SHEL.L",
            name="Shell plc",
            product_class=ProductClass.CASH_EQUITY,
            asset_class=AssetClass.EQUITY,
            quote_currency=CurrencyCode.GBX,
            settlement_currency=CurrencyCode.GBP,
            tick_size=Decimal("0.50"),
            lot_size=Decimal("1"),
            uk_stamp_duty_applicable=True,
        )
        cfd = Instrument(
            canonical_symbol="SHEL.CFD",
            name="Shell CFD",
            product_class=ProductClass.CFD,
            asset_class=AssetClass.CFD_EQUITY,
            quote_currency=CurrencyCode.GBX,
            settlement_currency=CurrencyCode.GBP,
            tick_size=Decimal("0.50"),
            lot_size=Decimal("1"),
            margin_rate=Decimal("0.20"),
            uk_stamp_duty_applicable=False,
        )
        self.assertFalse(cash_eq.is_leveraged)
        self.assertTrue(cfd.is_leveraged)
        self.assertEqual(
            cash_eq.notional_in_settlement(Decimal("100"), Decimal("2650.00")),
            Money.of("2650.00", CurrencyCode.GBP),
        )

    def test_order_lifecycle_state_transitions(self) -> None:
        now = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)
        order = CanonicalOrder(
            order_id="GW-TEST-1",
            client_id="c1",
            idempotency_key="k1",
            correlation_id="corr1",
            config_version="1.0",
            broker=BrokerId.IBKR,
            account_id="DU1",
            account_type=AccountType.MARGIN,
            canonical_symbol="SHEL.L",
            broker_native_instrument_id="26559801",
            product_class=ProductClass.CASH_EQUITY,
            asset_class=AssetClass.EQUITY,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            order_type=OrderType.LIMIT,
            time_in_force=TimeInForce.DAY,
            quote_currency=CurrencyCode.GBX,
            settlement_currency=CurrencyCode.GBP,
            state=OrderState.PENDING_VALIDATION,
            created_at_utc=now,
            updated_at_utc=now,
        )
        order.transition(OrderState.OUTBOX_PENDING, now, "validated")
        order.transition(OrderState.UNKNOWN, now, "transport timeout")
        order.transition(OrderState.FILLED, now, "reconciled filled")
        self.assertEqual(len(order.state_history), 3)

        # Terminal state cannot transition further
        with self.assertRaises(InvalidStateTransitionError):
            order.transition(OrderState.CANCELLED, now, "illegal")

        # Cannot jump directly from PENDING_VALIDATION to FILLED
        with self.assertRaises(InvalidStateTransitionError):
            assert_valid_transition(OrderState.PENDING_VALIDATION, OrderState.FILLED)

    def test_config_blocks_live_endpoints_and_live_flag(self) -> None:
        base_cfg = Path(__file__).resolve().parents[1] / "configs" / "offline_gateway.json"
        raw = json.loads(base_cfg.read_text(encoding="utf-8"))

        forbidden_cases = [
            ("allow_live_brokers", True, None),
            ("ibkr_live_port", False, ("ibkr", "http://127.0.0.1:7496")),
            ("t212_live", False, ("trading212", "https://live.trading212.com/api/v0")),
            ("ig_live", False, ("ig", "https://api.ig.com/gateway/deal")),
            ("saxo_live", False, ("saxo", "https://gateway.saxobank.com/openapi")),
            ("oanda_live", False, ("oanda", "https://api-fxtrade.oanda.com/v3")),
        ]
        for name, allow_live, override in forbidden_cases:
            with self.subTest(case=name):
                mutated = json.loads(json.dumps(raw))
                mutated["allow_live_brokers"] = allow_live
                if override is not None:
                    bname, ep = override
                    mutated["brokers"][bname]["endpoint"] = ep
                with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
                    json.dump(mutated, tf)
                    tf_path = Path(tf.name)
                try:
                    with self.assertRaises(SafetyGuardrailError):
                        load_config(tf_path)
                finally:
                    tf_path.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
