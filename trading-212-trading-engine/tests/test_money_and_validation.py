"""Tests for exact Decimal GBP/GBX conversion, fractional quantities, and order validation."""

from __future__ import annotations

import unittest
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from t212_engine.config import RiskLimits
from t212_engine.domain import (
    AccountCash,
    Instrument,
    OrderRequest,
    OrderSide,
    OrderType,
    Position,
    Quote,
    TimeValidity,
)
from t212_engine.errors import UnsupportedCapabilityError, ValidationError
from t212_engine.money import (
    CurrencyConverter,
    gbp_to_gbx,
    gbx_to_gbp,
    validate_order,
    validate_quantity,
)

NOW = datetime(2026, 11, 28, 10, 0, 0, tzinfo=timezone.utc)


def _make_instrument(
    *,
    ticker: str = "AZNl_EQ",
    currency: str = "GBX",
    min_qty: str = "0.001",
    max_qty: str = "10000",
    allow_fractional: bool = True,
) -> Instrument:
    return Instrument(
        ticker=ticker,
        instrument_type="STOCK",
        working_schedule_id=10,
        isin="GB0009895292",
        currency_code=currency,
        name="Test Equity",
        short_name=ticker.split("_")[0],
        min_trade_quantity=Decimal(min_qty),
        max_open_quantity=Decimal(max_qty),
        added_on=NOW,
        extended_hours=False,
        allow_fractional=allow_fractional,
    )


class MoneyAndValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.converter = CurrencyConverter(
            {"GBP": Decimal("1"), "GBX": Decimal("0.01"), "USD": Decimal("0.785")}
        )
        self.cash = AccountCash(
            free=Decimal("2000.00"),
            total=Decimal("5000.00"),
            ppl=Decimal("0.00"),
            result=Decimal("0.00"),
            invested=Decimal("3000.00"),
            pie_cash=Decimal("0.00"),
            blocked=Decimal("0.00"),
        )
        self.limits = RiskLimits(
            max_order_notional_gbp=Decimal("1500.00"),
            max_position_notional_gbp=Decimal("5000.00"),
            min_free_cash_buffer_gbp=Decimal("50.00"),
            allow_extended_hours=False,
        )

    def test_exact_decimal_gbp_gbx_conversion(self) -> None:
        self.assertEqual(gbx_to_gbp(Decimal("11550")), Decimal("115.5"))
        self.assertEqual(gbx_to_gbp(Decimal("123.45")), Decimal("1.2345"))
        self.assertEqual(gbp_to_gbx(Decimal("115.50")), Decimal("11550.00"))
        self.assertEqual(
            self.converter.convert(Decimal("11550"), from_currency="GBX", to_currency="GBP", quantize=True),
            Decimal("115.50"),
        )
        # Verify exactness (classic float bug 0.1 + 0.2 != 0.3 avoided)
        self.assertEqual(
            self.converter.convert(Decimal("10") + Decimal("20"), from_currency="GBX", to_currency="GBP"),
            Decimal("0.3"),
        )

    def test_fractional_and_whole_quantity_validation(self) -> None:
        azn = _make_instrument(ticker="AZNl_EQ", min_qty="0.001", allow_fractional=True)
        self.assertEqual(validate_quantity(Decimal("2.5"), azn), Decimal("2.5"))
        self.assertEqual(validate_quantity(Decimal("0.001"), azn), Decimal("0.001"))

        # Below minTradeQuantity
        with self.assertRaises(ValidationError):
            validate_quantity(Decimal("0.0005"), azn)

        # Too many decimal places (>6)
        with self.assertRaises(ValidationError):
            validate_quantity(Decimal("1.1234567"), azn)

        # Zero and negative rejected
        for bad in (Decimal("0"), Decimal("-1"), Decimal("NaN"), Decimal("Infinity")):
            with self.assertRaises(ValidationError):
                validate_quantity(bad, azn)

        # Whole-share-only instrument rejects fractional quantity
        hsba = _make_instrument(ticker="HSBAl_EQ", min_qty="1", allow_fractional=False)
        self.assertEqual(validate_quantity(Decimal("5"), hsba), Decimal("5"))
        with self.assertRaises(ValidationError):
            validate_quantity(Decimal("1.5"), hsba)

    def test_gbx_order_notional_conversion_and_cash_limits(self) -> None:
        azn = _make_instrument(ticker="AZNl_EQ", currency="GBX")
        quote = Quote(
            ticker="AZNl_EQ",
            currency="GBX",
            bid=Decimal("11545.00"),
            ask=Decimal("11555.00"),
            last=Decimal("11550.00"),
            timestamp=NOW,
        )
        req = OrderRequest(
            ticker="AZNl_EQ",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("2.5"),
        )
        validated = validate_order(
            req,
            instrument=azn,
            quote=quote,
            account_currency="GBP",
            cash=self.cash,
            current_position=None,
            converter=self.converter,
            risk_limits=self.limits,
        )
        # 2.5 * 11555 GBX = 28887.5 GBX = £288.875 -> ROUND_HALF_UP -> £288.88
        self.assertEqual(validated.estimated_notional_account, Decimal("288.88"))

    def test_rejects_short_sell_and_oversized_notional_and_unsupported_account(self) -> None:
        azn = _make_instrument(ticker="AZNl_EQ", currency="GBX")
        quote = Quote(
            ticker="AZNl_EQ",
            currency="GBX",
            bid=Decimal("11500.00"),
            ask=Decimal("11500.00"),
            last=Decimal("11500.00"),
            timestamp=NOW,
        )
        pos = Position(
            ticker="AZNl_EQ",
            quantity=Decimal("5"),
            average_price=Decimal("11200.00"),
            current_price=Decimal("11500.00"),
            ppl=Decimal("15.00"),
            fx_ppl=Decimal("0.00"),
            initial_fill_date=NOW,
            frontend="API",
            max_buy=Decimal("9995"),
            max_sell=Decimal("5"),
            pie_quantity=Decimal("0"),
        )

        # Short-sell (> held 5) rejected
        with self.assertRaises(ValidationError):
            validate_order(
                OrderRequest(
                    ticker="AZNl_EQ",
                    side=OrderSide.SELL,
                    order_type=OrderType.MARKET,
                    quantity=Decimal("6"),
                ),
                instrument=azn,
                quote=quote,
                account_currency="GBP",
                cash=self.cash,
                current_position=pos,
                converter=self.converter,
                risk_limits=self.limits,
            )

        # Exceeds max_order_notional_gbp (£1500) -> 20 * £115 = £2300 rejected
        with self.assertRaises(ValidationError):
            validate_order(
                OrderRequest(
                    ticker="AZNl_EQ",
                    side=OrderSide.BUY,
                    order_type=OrderType.LIMIT,
                    quantity=Decimal("20"),
                    limit_price=Decimal("11500.00"),
                    time_validity=TimeValidity.DAY,
                ),
                instrument=azn,
                quote=quote,
                account_currency="GBP",
                cash=self.cash,
                current_position=pos,
                converter=self.converter,
                risk_limits=self.limits,
            )

        # Unsupported CFD account type rejected
        with self.assertRaises(UnsupportedCapabilityError):
            validate_order(
                OrderRequest(
                    ticker="AZNl_EQ",
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=Decimal("1"),
                    account_type="CFD_DEMO",
                ),
                instrument=azn,
                quote=quote,
                account_currency="GBP",
                cash=self.cash,
                current_position=pos,
                converter=self.converter,
                risk_limits=self.limits,
            )


if __name__ == "__main__":
    unittest.main()
