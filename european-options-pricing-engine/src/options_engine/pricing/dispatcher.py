"""Pricing dispatcher separating spot/index BSM from futures Black-76."""

from __future__ import annotations

from options_engine.models import OptionType, PricingModel
from options_engine.pricing.black76 import black76_no_arbitrage_bounds, price_black76
from options_engine.pricing.bsm import RawPricingOutput, bsm_no_arbitrage_bounds, price_bsm


def price_option(
    model: PricingModel,
    spot_or_forward: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    dividend_yield: float,
    volatility: float,
    option_type: OptionType,
) -> RawPricingOutput:
    """Dispatch pricing to BSM or Black-76 explicitly."""
    if model == PricingModel.BSM:
        return price_bsm(
            spot=spot_or_forward,
            strike=strike,
            time_to_expiry=time_to_expiry,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            volatility=volatility,
            option_type=option_type,
        )
    if model == PricingModel.BLACK76:
        return price_black76(
            futures_price=spot_or_forward,
            strike=strike,
            time_to_expiry=time_to_expiry,
            risk_free_rate=risk_free_rate,
            volatility=volatility,
            option_type=option_type,
        )
    raise ValueError(f"Unsupported pricing model: {model}")


def no_arbitrage_bounds(
    model: PricingModel,
    spot_or_forward: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    dividend_yield: float,
    option_type: OptionType,
) -> tuple[float, float]:
    """Return exact no-arbitrage price bounds (lower, upper) for the chosen model."""
    if model == PricingModel.BSM:
        return bsm_no_arbitrage_bounds(
            spot=spot_or_forward,
            strike=strike,
            time_to_expiry=time_to_expiry,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            option_type=option_type,
        )
    if model == PricingModel.BLACK76:
        return black76_no_arbitrage_bounds(
            futures_price=spot_or_forward,
            strike=strike,
            time_to_expiry=time_to_expiry,
            risk_free_rate=risk_free_rate,
            option_type=option_type,
        )
    raise ValueError(f"Unsupported pricing model: {model}")
