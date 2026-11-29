"""Exact Decimal money conversion (GBP/GBX/FX) and Trading 212 quantity/order validation.

Rounding & Currency Semantics:
- GBP/USD/EUR account amounts are quantized to 2 decimal places (`0.01`) with `ROUND_HALF_UP`.
- GBX (pence sterling) to GBP conversion divides by exact `Decimal("100")` (`1 GBP = 100 GBX`).
- GBP to GBX conversion multiplies by exact `Decimal("100")`.
- Fractional share quantities are validated strictly in Decimal against `minTradeQuantity`,
  `maxOpenQuantity`, `allow_fractional`, and decimal scale precision.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Mapping, Optional

from t212_engine.capabilities import CapabilityMatrix, DEFAULT_CAPABILITIES
from t212_engine.config import RiskLimits
from t212_engine.domain import (
    AccountCash,
    Instrument,
    OrderRequest,
    OrderSide,
    OrderType,
    Position,
    Quote,
)
from t212_engine.errors import ValidationError

PENNIES_PER_POUND = Decimal("100")
MONEY_QUANT = Decimal("0.01")


def quantize_money(amount: Decimal, *, currency: str = "GBP") -> Decimal:
    """Round a monetary amount to minor-unit precision using explicit ROUND_HALF_UP."""
    _ = currency  # GBP, GBX, USD, EUR all use 2 decimal places for monetary display/settlement.
    return amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_UP)


def gbx_to_gbp(pence_amount: Decimal) -> Decimal:
    """Convert pence sterling (GBX) to pounds sterling (GBP) using exact Decimal division."""
    if not pence_amount.is_finite():
        raise ValidationError(f"GBX amount must be finite, got {pence_amount!r}")
    return pence_amount / PENNIES_PER_POUND


def gbp_to_gbx(pounds_amount: Decimal) -> Decimal:
    """Convert pounds sterling (GBP) to pence sterling (GBX) using exact Decimal multiplication."""
    if not pounds_amount.is_finite():
        raise ValidationError(f"GBP amount must be finite, got {pounds_amount!r}")
    return pounds_amount * PENNIES_PER_POUND


class CurrencyConverter:
    """Exact Decimal currency converter supporting GBP, GBX, and configured FX pairs."""

    def __init__(self, fx_rates_to_gbp: Mapping[str, Decimal]) -> None:
        self._rates_to_gbp: Dict[str, Decimal] = {
            "GBP": Decimal("1"),
            "GBX": Decimal("0.01"),
        }
        for code, rate in fx_rates_to_gbp.items():
            upper = code.upper()
            if rate <= 0 or not rate.is_finite():
                raise ValidationError(f"FX rate for {upper} must be positive and finite.")
            self._rates_to_gbp[upper] = rate

    def rate_to_gbp(self, currency: str) -> Decimal:
        code = currency.upper()
        if code not in self._rates_to_gbp:
            raise ValidationError(f"Unsupported currency {currency!r}; no FX rate configured.")
        return self._rates_to_gbp[code]

    def convert(
        self,
        amount: Decimal,
        *,
        from_currency: str,
        to_currency: str,
        quantize: bool = False,
    ) -> Decimal:
        src = from_currency.upper()
        dst = to_currency.upper()
        if not amount.is_finite():
            raise ValidationError(f"Amount must be finite, got {amount!r}")
        if src == dst:
            result = amount
        elif src == "GBX" and dst == "GBP":
            result = gbx_to_gbp(amount)
        elif src == "GBP" and dst == "GBX":
            result = gbp_to_gbx(amount)
        else:
            gbp_amount = amount * self.rate_to_gbp(src)
            result = gbp_amount / self.rate_to_gbp(dst)
        return quantize_money(result, currency=dst) if quantize else result


def validate_quantity(quantity: Decimal, instrument: Instrument) -> Decimal:
    """Validate order quantity against Trading 212 instrument fractional and size rules."""
    if not quantity.is_finite() or quantity <= 0:
        raise ValidationError(
            f"Order quantity must be strictly positive and finite, got {quantity!r}."
        )

    # Check fractional support
    is_whole = quantity == quantity.to_integral_value()
    if not instrument.allow_fractional and not is_whole:
        raise ValidationError(
            f"Instrument {instrument.ticker} ({instrument.short_name}) does not support fractional "
            f"quantities; got {quantity}."
        )

    # Check decimal scale precision
    normalized = quantity.normalize()
    exponent = normalized.as_tuple().exponent
    if isinstance(exponent, int) and exponent < 0:
        decimals = -exponent
        if decimals > instrument.quantity_decimals:
            raise ValidationError(
                f"Quantity {quantity} for {instrument.ticker} exceeds max decimal precision "
                f"({instrument.quantity_decimals})."
            )

    if quantity < instrument.min_trade_quantity:
        raise ValidationError(
            f"Quantity {quantity} for {instrument.ticker} is below minTradeQuantity "
            f"({instrument.min_trade_quantity})."
        )

    if quantity > instrument.max_open_quantity:
        raise ValidationError(
            f"Quantity {quantity} for {instrument.ticker} exceeds maxOpenQuantity "
            f"({instrument.max_open_quantity})."
        )

    return quantity


@dataclass(frozen=True)
class ValidatedOrder:
    """Validated order intent enriched with exact Decimal account-currency notional."""

    request: OrderRequest
    instrument: Instrument
    reference_price_native: Decimal
    estimated_notional_native: Decimal
    estimated_notional_account: Decimal
    account_currency: str


def validate_order(
    request: OrderRequest,
    *,
    instrument: Instrument,
    quote: Quote,
    account_currency: str,
    cash: AccountCash,
    current_position: Optional[Position],
    converter: CurrencyConverter,
    risk_limits: RiskLimits,
    capabilities: CapabilityMatrix = DEFAULT_CAPABILITIES,
) -> ValidatedOrder:
    """Run complete capability, instrument, quantity, price, and pre-trade risk validation."""
    capabilities.assert_account_type_supported(request.account_type)
    capabilities.assert_order_type_supported(request.order_type.value)
    capabilities.assert_time_validity_supported(request.time_validity.value)

    if request.extended_hours and (not risk_limits.allow_extended_hours or not instrument.extended_hours):
        raise ValidationError(
            f"Extended hours trading is disabled or unsupported for {instrument.ticker}."
        )

    validate_quantity(request.quantity, instrument)

    # Order type price field checks
    if request.order_type == OrderType.MARKET:
        if request.limit_price is not None or request.stop_price is not None:
            raise ValidationError("MARKET orders must not specify limit_price or stop_price.")
        ref_price = quote.ask if request.side == OrderSide.BUY else quote.bid
    elif request.order_type == OrderType.LIMIT:
        if request.limit_price is None or request.limit_price <= 0:
            raise ValidationError("LIMIT orders require a strictly positive limit_price.")
        if request.stop_price is not None:
            raise ValidationError("LIMIT orders must not specify stop_price.")
        ref_price = request.limit_price
    elif request.order_type == OrderType.STOP:
        if request.stop_price is None or request.stop_price <= 0:
            raise ValidationError("STOP orders require a strictly positive stop_price.")
        if request.limit_price is not None:
            raise ValidationError("STOP orders must not specify limit_price.")
        ref_price = request.stop_price
    elif request.order_type == OrderType.STOP_LIMIT:
        if (
            request.limit_price is None
            or request.limit_price <= 0
            or request.stop_price is None
            or request.stop_price <= 0
        ):
            raise ValidationError(
                "STOP_LIMIT orders require strictly positive stop_price and limit_price."
            )
        ref_price = request.limit_price
    else:  # pragma: no cover - guarded by capability matrix
        raise ValidationError(f"Unsupported order type: {request.order_type}")

    if quote.currency.upper() != instrument.currency_code.upper():
        raise ValidationError(
            f"Quote currency {quote.currency} does not match instrument currency "
            f"{instrument.currency_code} for {instrument.ticker}."
        )

    notional_native = request.quantity * ref_price
    notional_account = converter.convert(
        notional_native,
        from_currency=instrument.currency_code,
        to_currency=account_currency,
        quantize=True,
    )
    notional_gbp = converter.convert(
        notional_native,
        from_currency=instrument.currency_code,
        to_currency="GBP",
        quantize=True,
    )

    if notional_gbp > risk_limits.max_order_notional_gbp:
        raise ValidationError(
            f"Order notional £{notional_gbp} exceeds max_order_notional_gbp "
            f"(£{risk_limits.max_order_notional_gbp})."
        )

    held_qty = current_position.quantity if current_position is not None else Decimal("0")

    if request.side == OrderSide.SELL:
        # Retail Invest/ISA accounts are strictly long-only (no short selling).
        if request.quantity > held_qty:
            raise ValidationError(
                f"Cannot sell {request.quantity} of {instrument.ticker}: only {held_qty} held "
                "(short selling is unsupported)."
            )
    else:
        projected_qty = held_qty + request.quantity
        if projected_qty > instrument.max_open_quantity:
            raise ValidationError(
                f"Projected holding {projected_qty} exceeds maxOpenQuantity "
                f"({instrument.max_open_quantity}) for {instrument.ticker}."
            )
        projected_notional_gbp = converter.convert(
            projected_qty * ref_price,
            from_currency=instrument.currency_code,
            to_currency="GBP",
            quantize=True,
        )
        if projected_notional_gbp > risk_limits.max_position_notional_gbp:
            raise ValidationError(
                f"Projected position value £{projected_notional_gbp} exceeds "
                f"max_position_notional_gbp (£{risk_limits.max_position_notional_gbp})."
            )
        # Ensure free cash covers order notional plus configured safety buffer
        required_cash = notional_account + risk_limits.min_free_cash_buffer_gbp
        if cash.free < required_cash:
            raise ValidationError(
                f"Insufficient free cash ({cash.free} {account_currency}): order requires "
                f"{notional_account} plus safety buffer {risk_limits.min_free_cash_buffer_gbp}."
            )

    return ValidatedOrder(
        request=request,
        instrument=instrument,
        reference_price_native=ref_price,
        estimated_notional_native=notional_native,
        estimated_notional_account=notional_account,
        account_currency=account_currency,
    )
