"""Central finite-difference verification for analytic option Greeks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

from options_engine.config import NumericalTolerances
from options_engine.models import OptionType, PricingModel
from options_engine.pricing.dispatcher import price_option


@dataclass(frozen=True)
class FiniteDiffCheck:
    greek: str
    analytic: float
    numerical: float
    abs_error: float
    rel_error: float
    tolerance: float
    passed: bool

    def to_dict(self) -> Dict[str, object]:
        return {
            "greek": self.greek,
            "analytic": self.analytic,
            "numerical": self.numerical,
            "abs_error": self.abs_error,
            "rel_error": self.rel_error,
            "tolerance": self.tolerance,
            "passed": self.passed,
        }


@dataclass(frozen=True)
class FiniteDiffReport:
    model: PricingModel
    checks: Dict[str, FiniteDiffCheck]
    all_passed: bool

    def to_dict(self) -> Dict[str, object]:
        return {
            "model": self.model.value,
            "all_passed": self.all_passed,
            "checks": {k: v.to_dict() for k, v in self.checks.items()},
        }


def _make_check(name: str, analytic: float, numerical: float, rel_tol: float, abs_floor: float = 1e-6) -> FiniteDiffCheck:
    abs_err = abs(analytic - numerical)
    denom = max(abs(analytic), abs(numerical), 1.0)
    rel_err = abs_err / denom
    passed = abs_err <= max(abs_floor, rel_tol * denom)
    return FiniteDiffCheck(
        greek=name,
        analytic=analytic,
        numerical=numerical,
        abs_error=abs_err,
        rel_error=rel_err,
        tolerance=rel_tol,
        passed=passed,
    )


def verify_greeks_finite_difference(
    model: PricingModel,
    spot_or_forward: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    dividend_yield: float,
    volatility: float,
    option_type: OptionType,
    tolerances: NumericalTolerances | None = None,
) -> FiniteDiffReport:
    """Cross-check analytic Delta, Gamma, Vega, Theta, and Rho against central finite differences."""
    tols = tolerances or NumericalTolerances()
    base = price_option(
        model=model,
        spot_or_forward=spot_or_forward,
        strike=strike,
        time_to_expiry=time_to_expiry,
        risk_free_rate=risk_free_rate,
        dividend_yield=dividend_yield,
        volatility=volatility,
        option_type=option_type,
    )

    # Spot/Forward bumps for Delta & Gamma
    ds = max(spot_or_forward * 1e-4, 1e-4)
    p_up = price_option(model, spot_or_forward + ds, strike, time_to_expiry, risk_free_rate, dividend_yield, volatility, option_type).price
    p_dn = price_option(model, spot_or_forward - ds, strike, time_to_expiry, risk_free_rate, dividend_yield, volatility, option_type).price
    fd_delta = (p_up - p_dn) / (2.0 * ds)
    fd_gamma = (p_up - 2.0 * base.price + p_dn) / (ds * ds)

    # Volatility bump for Vega
    dv = max(min(volatility * 1e-3, 1e-4), 1e-5)
    if volatility > dv:
        v_up = price_option(model, spot_or_forward, strike, time_to_expiry, risk_free_rate, dividend_yield, volatility + dv, option_type).price
        v_dn = price_option(model, spot_or_forward, strike, time_to_expiry, risk_free_rate, dividend_yield, volatility - dv, option_type).price
        fd_vega = (v_up - v_dn) / (2.0 * dv)
    else:
        v_up = price_option(model, spot_or_forward, strike, time_to_expiry, risk_free_rate, dividend_yield, volatility + dv, option_type).price
        fd_vega = (v_up - base.price) / dv

    # Time bump for Theta = -dV/dT
    dt = min(1e-4, 0.25 * time_to_expiry) if time_to_expiry > 0 else 1e-5
    if time_to_expiry > dt:
        t_up = price_option(model, spot_or_forward, strike, time_to_expiry + dt, risk_free_rate, dividend_yield, volatility, option_type).price
        t_dn = price_option(model, spot_or_forward, strike, time_to_expiry - dt, risk_free_rate, dividend_yield, volatility, option_type).price
        fd_theta = -(t_up - t_dn) / (2.0 * dt)
    else:
        fd_theta = 0.0

    # Rate bump for Rho = dV/dr
    dr = 1e-4
    r_up = price_option(model, spot_or_forward, strike, time_to_expiry, risk_free_rate + dr, dividend_yield, volatility, option_type).price
    r_dn = price_option(model, spot_or_forward, strike, time_to_expiry, risk_free_rate - dr, dividend_yield, volatility, option_type).price
    fd_rho = (r_up - r_dn) / (2.0 * dr)

    checks = {
        "delta": _make_check("delta", base.greeks.delta, fd_delta, tols.fd_delta_rel_tol),
        "gamma": _make_check("gamma", base.greeks.gamma, fd_gamma, tols.fd_gamma_rel_tol),
        "vega": _make_check("vega", base.greeks.vega, fd_vega, tols.fd_vega_rel_tol),
        "theta": _make_check("theta", base.greeks.theta, fd_theta, tols.fd_theta_rel_tol),
        "rho": _make_check("rho", base.greeks.rho, fd_rho, tols.fd_rho_rel_tol),
    }

    return FiniteDiffReport(
        model=model,
        checks=checks,
        all_passed=all(c.passed for c in checks.values()),
    )
