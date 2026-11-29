"""Implied-volatility inversion with exact no-arbitrage bounds and safeguarded root finding."""

from __future__ import annotations

import math
from dataclasses import dataclass

from options_engine.models import OptionType, PricingModel
from options_engine.pricing.dispatcher import no_arbitrage_bounds, price_option
from options_engine.validation import (
    ImpliedVolConvergenceError,
    NoArbitrageViolationError,
    ValidationError,
)


@dataclass(frozen=True)
class RawImpliedVolOutput:
    implied_volatility: float
    model_price: float
    price_error: float
    iterations: int
    method: str
    lower_bound: float
    upper_bound: float


def _brent_solve(
    fn,
    a: float,
    b: float,
    fa: float,
    fb: float,
    price_tol: float,
    vol_tol: float,
    max_iterations: int,
) -> tuple[float, int]:
    """Brent-Dekker root finder on bracket [a, b] where fa * fb <= 0."""
    if abs(fa) < abs(fb):
        a, b = b, a
        fa, fb = fb, fa

    c = a
    fc = fa
    d = b - a
    mflag = True

    for iteration in range(1, max_iterations + 1):
        if abs(fb) <= price_tol or abs(b - a) <= vol_tol:
            return b, iteration

        if fa != fc and fb != fc:
            # Inverse quadratic interpolation
            s = (
                (a * fb * fc) / ((fa - fb) * (fa - fc))
                + (b * fa * fc) / ((fb - fa) * (fb - fc))
                + (c * fa * fb) / ((fc - fa) * (fc - fb))
            )
        else:
            # Secant step
            s = b - fb * (b - a) / (fb - fa)

        cond1 = not ((3.0 * a + b) / 4.0 < s < b or b < s < (3.0 * a + b) / 4.0)
        cond2 = mflag and abs(s - b) >= 0.5 * abs(b - c)
        cond3 = (not mflag) and abs(s - b) >= 0.5 * abs(c - d)
        cond4 = mflag and abs(b - c) < vol_tol
        cond5 = (not mflag) and abs(c - d) < vol_tol

        if cond1 or cond2 or cond3 or cond4 or cond5:
            s = 0.5 * (a + b)
            mflag = True
        else:
            mflag = False

        fs = fn(s)
        d = c
        c = b
        fc = fb

        if fa * fs < 0.0:
            b = s
            fb = fs
        else:
            a = s
            fa = fs

        if abs(fa) < abs(fb):
            a, b = b, a
            fa, fb = fb, fa

    raise ImpliedVolConvergenceError(
        f"Brent IV solver did not converge within {max_iterations} iterations "
        f"(last vol={b:.8f}, residual={fb:.3e})."
    )


def solve_implied_volatility(
    model: PricingModel,
    market_price: float,
    spot_or_forward: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    dividend_yield: float,
    option_type: OptionType,
    price_tol: float = 1e-10,
    vol_tol: float = 1e-10,
    max_iterations: int = 100,
    min_vol: float = 1e-6,
    max_vol: float = 5.0,
) -> RawImpliedVolOutput:
    """Invert European option price to implied volatility with strict no-arbitrage checks.

    Uses safeguarded Newton-Raphson with automatic fallback to Brent's method on a
    verified bracket whenever vega vanishes or Newton leaves the bracket.
    """
    if not math.isfinite(market_price) or market_price < 0.0:
        raise ValidationError(f"market_price must be finite and non-negative; got {market_price}.")
    if time_to_expiry <= 0.0:
        raise ValidationError(
            "Implied volatility is undefined for expired or at-expiry options (time_to_expiry <= 0)."
        )

    lower_bound, upper_bound = no_arbitrage_bounds(
        model=model,
        spot_or_forward=spot_or_forward,
        strike=strike,
        time_to_expiry=time_to_expiry,
        risk_free_rate=risk_free_rate,
        dividend_yield=dividend_yield,
        option_type=option_type,
    )

    if market_price < lower_bound - price_tol:
        raise NoArbitrageViolationError(
            f"Market price {market_price:.6f} is below European no-arbitrage lower bound "
            f"{lower_bound:.6f} (arbitrage violation)."
        )
    if market_price > upper_bound + price_tol:
        raise NoArbitrageViolationError(
            f"Market price {market_price:.6f} exceeds European no-arbitrage upper bound "
            f"{upper_bound:.6f} (arbitrage violation)."
        )
    if abs(market_price - lower_bound) <= price_tol:
        # Intrinsic-only price corresponds to zero volatility
        return RawImpliedVolOutput(
            implied_volatility=0.0,
            model_price=lower_bound,
            price_error=lower_bound - market_price,
            iterations=0,
            method="intrinsic_boundary",
            lower_bound=lower_bound,
            upper_bound=upper_bound,
        )
    if abs(market_price - upper_bound) <= price_tol:
        raise NoArbitrageViolationError(
            f"Market price {market_price:.6f} equals the asymptotic upper bound {upper_bound:.6f}; "
            f"implied volatility diverges to infinity."
        )

    def eval_price_and_vega(vol: float) -> tuple[float, float]:
        res = price_option(
            model=model,
            spot_or_forward=spot_or_forward,
            strike=strike,
            time_to_expiry=time_to_expiry,
            risk_free_rate=risk_free_rate,
            dividend_yield=dividend_yield,
            volatility=vol,
            option_type=option_type,
        )
        return res.price, res.greeks.vega

    def objective(vol: float) -> float:
        p, _ = eval_price_and_vega(vol)
        return p - market_price

    # Establish strict sign-change bracket [lo, hi]
    lo = min_vol
    hi = max_vol
    f_lo = objective(lo)
    if abs(f_lo) <= price_tol:
        return RawImpliedVolOutput(
            implied_volatility=lo,
            model_price=market_price + f_lo,
            price_error=f_lo,
            iterations=1,
            method="lower_vol_boundary",
            lower_bound=lower_bound,
            upper_bound=upper_bound,
        )
    if f_lo > 0.0:
        # Even at min_vol, model price exceeds market_price; shrink lower bracket toward 0
        lo = 0.0
        f_lo = lower_bound - market_price

    f_hi = objective(hi)
    # Expand upper bracket up to 15.0 (1500% vol) only if needed for extreme short-dated OTM options
    while f_hi < 0.0 and hi < 15.0:
        hi = min(hi * 2.0, 15.0)
        f_hi = objective(hi)

    if f_hi < 0.0:
        raise ImpliedVolConvergenceError(
            f"Market price {market_price:.6f} exceeds model price even at sigma={hi:.2f} "
            f"(model={market_price + f_hi:.6f})."
        )

    # Manaster-Koehler initial guess: sqrt(2 * |ln(F/K)| / T), clamped into (lo, hi)
    forward = (
        spot_or_forward
        if model == PricingModel.BLACK76
        else spot_or_forward * math.exp((risk_free_rate - dividend_yield) * time_to_expiry)
    )
    moneyness_term = abs(math.log(forward / strike))
    guess = math.sqrt(2.0 * moneyness_term / time_to_expiry) if moneyness_term > 1e-6 else 0.25
    sigma = min(max(guess, max(lo * 1.5, 0.05)), hi * 0.8)

    # Safeguarded Newton-Raphson with bracket tightening
    a, b = lo, hi
    fa, fb = f_lo, f_hi
    for iteration in range(1, max_iterations + 1):
        price, vega = eval_price_and_vega(sigma)
        diff = price - market_price

        if abs(diff) <= price_tol:
            return RawImpliedVolOutput(
                implied_volatility=sigma,
                model_price=price,
                price_error=diff,
                iterations=iteration,
                method="safeguarded_newton",
                lower_bound=lower_bound,
                upper_bound=upper_bound,
            )

        if diff < 0.0:
            a, fa = sigma, diff
        else:
            b, fb = sigma, diff

        if abs(b - a) <= vol_tol:
            mid = 0.5 * (a + b)
            mid_price, _ = eval_price_and_vega(mid)
            return RawImpliedVolOutput(
                implied_volatility=mid,
                model_price=mid_price,
                price_error=mid_price - market_price,
                iterations=iteration,
                method="safeguarded_newton",
                lower_bound=lower_bound,
                upper_bound=upper_bound,
            )

        if vega > 1e-12:
            candidate = sigma - diff / vega
            if a < candidate < b:
                sigma = candidate
                continue

        # Switch to Brent on the tightened bracket when Newton stalls or vega vanishes
        solved_vol, brent_iters = _brent_solve(
            fn=objective,
            a=a,
            b=b,
            fa=fa,
            fb=fb,
            price_tol=price_tol,
            vol_tol=vol_tol,
            max_iterations=max(max_iterations - iteration, 25),
        )
        final_price, _ = eval_price_and_vega(solved_vol)
        return RawImpliedVolOutput(
            implied_volatility=solved_vol,
            model_price=final_price,
            price_error=final_price - market_price,
            iterations=iteration + brent_iters,
            method="newton_brent_hybrid",
            lower_bound=lower_bound,
            upper_bound=upper_bound,
        )

    raise ImpliedVolConvergenceError(
        f"IV solver did not converge within {max_iterations} iterations for market_price={market_price:.6f}."
    )
