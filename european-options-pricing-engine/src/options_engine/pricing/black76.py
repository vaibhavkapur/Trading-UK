"""Black-76 pricing and analytic Greeks for European options on futures."""

from __future__ import annotations

import math

from options_engine.math_utils import norm_cdf, norm_pdf
from options_engine.models import Greeks, OptionType
from options_engine.pricing.bsm import RawPricingOutput


def black76_no_arbitrage_bounds(
    futures_price: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    option_type: OptionType,
) -> tuple[float, float]:
    """Return exact European Black-76 no-arbitrage price bounds (lower, upper)."""
    if time_to_expiry <= 0.0:
        intrinsic = (
            max(futures_price - strike, 0.0)
            if option_type == OptionType.CALL
            else max(strike - futures_price, 0.0)
        )
        return intrinsic, intrinsic

    df = math.exp(-risk_free_rate * time_to_expiry)
    if option_type == OptionType.CALL:
        return df * max(futures_price - strike, 0.0), df * futures_price
    return df * max(strike - futures_price, 0.0), df * strike


def price_black76(
    futures_price: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    volatility: float,
    option_type: OptionType,
) -> RawPricingOutput:
    """Price a European futures option under Black-76.

    Note: In Black-76, the underlying futures price F is held independent of r,
    so rho = dV/dr = -T * V and theta = -dV/dT = -(F*e^{-rT}*phi(d1)*sigma)/(2*sqrt(T)) + r*V.
    """
    if futures_price <= 0.0:
        raise ValueError(f"futures_price must be > 0; got {futures_price}")
    if strike <= 0.0:
        raise ValueError(f"strike must be > 0; got {strike}")
    if time_to_expiry < 0.0:
        raise ValueError(f"time_to_expiry must be >= 0; got {time_to_expiry}")
    if volatility < 0.0:
        raise ValueError(f"volatility must be >= 0; got {volatility}")

    # Edge case 1: Expired / at expiry (T == 0)
    if time_to_expiry == 0.0:
        if option_type == OptionType.CALL:
            intrinsic = max(futures_price - strike, 0.0)
            delta = 1.0 if futures_price > strike else (0.0 if futures_price < strike else 0.5)
        else:
            intrinsic = max(strike - futures_price, 0.0)
            delta = -1.0 if futures_price < strike else (0.0 if futures_price > strike else -0.5)
        return RawPricingOutput(
            price=intrinsic,
            intrinsic_value=intrinsic,
            time_value=0.0,
            forward_price=futures_price,
            discount_factor=1.0,
            greeks=Greeks(delta=delta, gamma=0.0, vega=0.0, theta=0.0, rho=0.0, vanna=0.0, volga=0.0),
            d1=None,
            d2=None,
            is_expired=True,
        )

    df = math.exp(-risk_free_rate * time_to_expiry)
    intrinsic = (
        df * max(futures_price - strike, 0.0)
        if option_type == OptionType.CALL
        else df * max(strike - futures_price, 0.0)
    )

    # Edge case 2: Zero volatility
    if volatility == 0.0:
        price = intrinsic
        if option_type == OptionType.CALL:
            delta = df if futures_price > strike else (0.0 if futures_price < strike else 0.5 * df)
        else:
            delta = -df if futures_price < strike else (0.0 if futures_price > strike else -0.5 * df)
        theta = risk_free_rate * price
        rho = -time_to_expiry * price
        return RawPricingOutput(
            price=price,
            intrinsic_value=intrinsic,
            time_value=0.0,
            forward_price=futures_price,
            discount_factor=df,
            greeks=Greeks(delta=delta, gamma=0.0, vega=0.0, theta=theta, rho=rho, vanna=0.0, volga=0.0),
            d1=None,
            d2=None,
            is_expired=False,
        )

    # Standard case: T > 0 and sigma > 0
    sqrt_t = math.sqrt(time_to_expiry)
    vol_sqrt_t = volatility * sqrt_t
    d1 = (math.log(futures_price / strike) + 0.5 * volatility * volatility * time_to_expiry) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t

    pdf_d1 = norm_pdf(d1)
    if option_type == OptionType.CALL:
        cdf_d1 = norm_cdf(d1)
        cdf_d2 = norm_cdf(d2)
        price = df * (futures_price * cdf_d1 - strike * cdf_d2)
        delta = df * cdf_d1
    else:
        cdf_neg_d1 = norm_cdf(-d1)
        cdf_neg_d2 = norm_cdf(-d2)
        price = df * (strike * cdf_neg_d2 - futures_price * cdf_neg_d1)
        delta = -df * cdf_neg_d1

    price = max(price, 0.0)
    gamma = (df * pdf_d1) / (futures_price * vol_sqrt_t)
    vega = df * futures_price * pdf_d1 * sqrt_t
    theta = -(df * futures_price * pdf_d1 * volatility) / (2.0 * sqrt_t) + risk_free_rate * price
    rho = -time_to_expiry * price
    vanna = -df * pdf_d1 * (d2 / volatility)
    volga = vega * (d1 * d2 / volatility)
    time_value = max(price - intrinsic, 0.0)

    return RawPricingOutput(
        price=price,
        intrinsic_value=intrinsic,
        time_value=time_value,
        forward_price=futures_price,
        discount_factor=df,
        greeks=Greeks(
            delta=delta,
            gamma=gamma,
            vega=vega,
            theta=theta,
            rho=rho,
            vanna=vanna,
            volga=volga,
        ),
        d1=d1,
        d2=d2,
        is_expired=False,
    )
