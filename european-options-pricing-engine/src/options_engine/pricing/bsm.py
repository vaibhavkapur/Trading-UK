"""Black-Scholes-Merton (BSM) pricing and analytic Greeks for European equity/index options."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from options_engine.math_utils import norm_cdf, norm_pdf
from options_engine.models import Greeks, OptionType


@dataclass(frozen=True)
class RawPricingOutput:
    price: float
    intrinsic_value: float
    time_value: float
    forward_price: float
    discount_factor: float
    greeks: Greeks
    d1: Optional[float]
    d2: Optional[float]
    is_expired: bool


def bsm_no_arbitrage_bounds(
    spot: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    dividend_yield: float,
    option_type: OptionType,
) -> tuple[float, float]:
    """Return exact European BSM no-arbitrage price bounds (lower, upper)."""
    if time_to_expiry <= 0.0:
        intrinsic = max(spot - strike, 0.0) if option_type == OptionType.CALL else max(strike - spot, 0.0)
        return intrinsic, intrinsic

    df_r = math.exp(-risk_free_rate * time_to_expiry)
    df_q = math.exp(-dividend_yield * time_to_expiry)
    disc_spot = spot * df_q
    disc_strike = strike * df_r

    if option_type == OptionType.CALL:
        return max(disc_spot - disc_strike, 0.0), disc_spot
    return max(disc_strike - disc_spot, 0.0), disc_strike


def price_bsm(
    spot: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    dividend_yield: float,
    volatility: float,
    option_type: OptionType,
) -> RawPricingOutput:
    """Price a European option under Black-Scholes-Merton with continuous dividend yield.

    Edge cases:
    - T <= 0: returns exact expiry payoff (max(S-K, 0) or max(K-S, 0)), step delta, zero higher Greeks.
    - T > 0, sigma == 0: returns deterministic discounted forward payoff with analytic delta/theta/rho.
    """
    if spot <= 0.0:
        raise ValueError(f"spot must be > 0; got {spot}")
    if strike <= 0.0:
        raise ValueError(f"strike must be > 0; got {strike}")
    if time_to_expiry < 0.0:
        raise ValueError(f"time_to_expiry must be >= 0; got {time_to_expiry}")
    if volatility < 0.0:
        raise ValueError(f"volatility must be >= 0; got {volatility}")

    # Edge case 1: Expired / at expiry (T == 0)
    if time_to_expiry == 0.0:
        if option_type == OptionType.CALL:
            intrinsic = max(spot - strike, 0.0)
            delta = 1.0 if spot > strike else (0.0 if spot < strike else 0.5)
        else:
            intrinsic = max(strike - spot, 0.0)
            delta = -1.0 if spot < strike else (0.0 if spot > strike else -0.5)
        return RawPricingOutput(
            price=intrinsic,
            intrinsic_value=intrinsic,
            time_value=0.0,
            forward_price=spot,
            discount_factor=1.0,
            greeks=Greeks(delta=delta, gamma=0.0, vega=0.0, theta=0.0, rho=0.0, vanna=0.0, volga=0.0),
            d1=None,
            d2=None,
            is_expired=True,
        )

    df_r = math.exp(-risk_free_rate * time_to_expiry)
    df_q = math.exp(-dividend_yield * time_to_expiry)
    forward = spot * math.exp((risk_free_rate - dividend_yield) * time_to_expiry)
    disc_spot = spot * df_q
    disc_strike = strike * df_r

    if option_type == OptionType.CALL:
        intrinsic = max(disc_spot - disc_strike, 0.0)
    else:
        intrinsic = max(disc_strike - disc_spot, 0.0)

    # Edge case 2: Zero volatility (deterministic forward)
    if volatility == 0.0:
        price = intrinsic
        if option_type == OptionType.CALL:
            if forward > strike:
                delta = df_q
                theta = dividend_yield * disc_spot - risk_free_rate * disc_strike
                rho = time_to_expiry * disc_strike
            elif forward < strike:
                delta = 0.0
                theta = 0.0
                rho = 0.0
            else:
                delta = 0.5 * df_q
                theta = 0.5 * (dividend_yield * disc_spot - risk_free_rate * disc_strike)
                rho = 0.5 * time_to_expiry * disc_strike
        else:
            if forward < strike:
                delta = -df_q
                theta = risk_free_rate * disc_strike - dividend_yield * disc_spot
                rho = -time_to_expiry * disc_strike
            elif forward > strike:
                delta = 0.0
                theta = 0.0
                rho = 0.0
            else:
                delta = -0.5 * df_q
                theta = 0.5 * (risk_free_rate * disc_strike - dividend_yield * disc_spot)
                rho = -0.5 * time_to_expiry * disc_strike

        return RawPricingOutput(
            price=price,
            intrinsic_value=intrinsic,
            time_value=0.0,
            forward_price=forward,
            discount_factor=df_r,
            greeks=Greeks(delta=delta, gamma=0.0, vega=0.0, theta=theta, rho=rho, vanna=0.0, volga=0.0),
            d1=None,
            d2=None,
            is_expired=False,
        )

    # Standard case: T > 0 and sigma > 0
    sqrt_t = math.sqrt(time_to_expiry)
    vol_sqrt_t = volatility * sqrt_t
    d1 = (math.log(spot / strike) + (risk_free_rate - dividend_yield + 0.5 * volatility * volatility) * time_to_expiry) / vol_sqrt_t
    d2 = d1 - vol_sqrt_t

    pdf_d1 = norm_pdf(d1)
    gamma = (df_q * pdf_d1) / (spot * vol_sqrt_t)
    vega = disc_spot * pdf_d1 * sqrt_t
    vanna = -df_q * pdf_d1 * (d2 / volatility)
    volga = vega * (d1 * d2 / volatility)
    common_theta = -(disc_spot * pdf_d1 * volatility) / (2.0 * sqrt_t)

    if option_type == OptionType.CALL:
        cdf_d1 = norm_cdf(d1)
        cdf_d2 = norm_cdf(d2)
        price = disc_spot * cdf_d1 - disc_strike * cdf_d2
        delta = df_q * cdf_d1
        theta = common_theta - risk_free_rate * disc_strike * cdf_d2 + dividend_yield * disc_spot * cdf_d1
        rho = time_to_expiry * disc_strike * cdf_d2
    else:
        cdf_neg_d1 = norm_cdf(-d1)
        cdf_neg_d2 = norm_cdf(-d2)
        price = disc_strike * cdf_neg_d2 - disc_spot * cdf_neg_d1
        delta = -df_q * cdf_neg_d1
        theta = common_theta + risk_free_rate * disc_strike * cdf_neg_d2 - dividend_yield * disc_spot * cdf_neg_d1
        rho = -time_to_expiry * disc_strike * cdf_neg_d2

    # Numerical floor against tiny negative rounding dust in extreme deep OTM tails
    price = max(price, 0.0)
    time_value = max(price - intrinsic, 0.0)

    return RawPricingOutput(
        price=price,
        intrinsic_value=intrinsic,
        time_value=time_value,
        forward_price=forward,
        discount_factor=df_r,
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
