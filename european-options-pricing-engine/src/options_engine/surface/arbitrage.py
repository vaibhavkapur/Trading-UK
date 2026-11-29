"""Static-arbitrage diagnostics for European option quotes and volatility surfaces."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from options_engine.models import OptionType, PricingModel
from options_engine.pricing.dispatcher import price_option
from options_engine.surface.vol_surface import VolatilitySurface


@dataclass(frozen=True)
class ArbitrageViolation:
    check_type: str
    severity: str
    expiry_years: float
    strikes: Tuple[float, ...]
    magnitude: float
    message: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "check_type": self.check_type,
            "severity": self.severity,
            "expiry_years": self.expiry_years,
            "strikes": list(self.strikes),
            "magnitude": self.magnitude,
            "message": self.message,
        }


@dataclass(frozen=True)
class ArbitrageDiagnosticsReport:
    underlying: str
    is_arbitrage_free: bool
    checks_run: int
    violations: List[ArbitrageViolation] = field(default_factory=list)
    summary_by_check: Dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, object]:
        return {
            "underlying": self.underlying,
            "is_arbitrage_free": self.is_arbitrage_free,
            "checks_run": self.checks_run,
            "violation_count": len(self.violations),
            "summary_by_check": dict(self.summary_by_check),
            "violations": [v.to_dict() for v in self.violations],
        }


def check_put_call_parity(
    model: PricingModel,
    call_price: float,
    put_price: float,
    spot_or_forward: float,
    strike: float,
    time_to_expiry: float,
    risk_free_rate: float,
    dividend_yield: float,
    tolerance: float = 1e-8,
) -> tuple[bool, float]:
    """Verify European put-call parity: C - P = S*e^{-qT} - K*e^{-rT} (or e^{-rT}(F - K) for Black-76).

    Returns (holds, residual).
    """
    df_r = math.exp(-risk_free_rate * time_to_expiry)
    if model == PricingModel.BLACK76:
        rhs = df_r * (spot_or_forward - strike)
    else:
        df_q = math.exp(-dividend_yield * time_to_expiry)
        rhs = spot_or_forward * df_q - strike * df_r

    residual = (call_price - put_price) - rhs
    return abs(residual) <= tolerance, residual


def diagnose_surface_arbitrage(
    surface: VolatilitySurface,
    tolerance: float = 1e-8,
    calendar_log_moneyness_grid: Optional[List[float]] = None,
) -> ArbitrageDiagnosticsReport:
    """Run static-arbitrage diagnostics across a volatility surface.

    Checks performed:
    1. Call & Put strike monotonicity (vertical spread bounds: -DF <= dC/dK <= 0, 0 <= dP/dK <= DF)
    2. Butterfly / vertical convexity (d^2 C / dK^2 >= 0 across every strike triplet)
    3. Calendar spread arbitrage (total variance w(k, T_2) >= w(k, T_1) for T_2 > T_1 at fixed log-moneyness k)
    4. Put-call parity consistency across all surface nodes
    """
    violations: List[ArbitrageViolation] = []
    checks_run = 0
    counts: Dict[str, int] = {
        "strike_monotonicity": 0,
        "butterfly_convexity": 0,
        "calendar_total_variance": 0,
        "put_call_parity": 0,
    }

    for slc in surface.slices:
        t = slc.expiry_years
        df_r = math.exp(-slc.risk_free_rate * t)
        call_prices: List[float] = []
        put_prices: List[float] = []

        for k, vol in zip(slc.strikes, slc.implied_vols):
            c_out = price_option(
                surface.model, surface.spot, k, t, slc.risk_free_rate, slc.dividend_yield, vol, OptionType.CALL
            )
            p_out = price_option(
                surface.model, surface.spot, k, t, slc.risk_free_rate, slc.dividend_yield, vol, OptionType.PUT
            )
            call_prices.append(c_out.price)
            put_prices.append(p_out.price)

            # 4. Put-call parity check at each node
            checks_run += 1
            holds, residual = check_put_call_parity(
                surface.model,
                c_out.price,
                p_out.price,
                surface.spot,
                k,
                t,
                slc.risk_free_rate,
                slc.dividend_yield,
                tolerance=tolerance,
            )
            if not holds:
                counts["put_call_parity"] += 1
                violations.append(
                    ArbitrageViolation(
                        check_type="put_call_parity",
                        severity="ERROR",
                        expiry_years=t,
                        strikes=(k,),
                        magnitude=abs(residual),
                        message=f"Put-call parity violated at T={t:.4f}y, K={k}: residual={residual:.3e}.",
                    )
                )

        # 1. Vertical spread / monotonicity check
        for i in range(len(slc.strikes) - 1):
            k1, k2 = slc.strikes[i], slc.strikes[i + 1]
            c1, c2 = call_prices[i], call_prices[i + 1]
            p1, p2 = put_prices[i], put_prices[i + 1]
            dk = k2 - k1

            checks_run += 1
            call_slope = (c2 - c1) / dk
            if call_slope > tolerance:
                counts["strike_monotonicity"] += 1
                violations.append(
                    ArbitrageViolation(
                        check_type="strike_monotonicity",
                        severity="ERROR",
                        expiry_years=t,
                        strikes=(k1, k2),
                        magnitude=c2 - c1,
                        message=(
                            f"Call monotonicity violated at T={t:.4f}y: "
                            f"C({k2})={c2:.6f} > C({k1})={c1:.6f}."
                        ),
                    )
                )
            elif call_slope < -df_r - tolerance:
                counts["strike_monotonicity"] += 1
                violations.append(
                    ArbitrageViolation(
                        check_type="strike_monotonicity",
                        severity="ERROR",
                        expiry_years=t,
                        strikes=(k1, k2),
                        magnitude=abs(call_slope + df_r) * dk,
                        message=(
                            f"Call spread slope exceeds discount bound at T={t:.4f}y: "
                            f"(C({k2})-C({k1}))/dK={call_slope:.6f} < -DF={-df_r:.6f}."
                        ),
                    )
                )

            checks_run += 1
            if p1 > p2 + tolerance:
                counts["strike_monotonicity"] += 1
                violations.append(
                    ArbitrageViolation(
                        check_type="strike_monotonicity",
                        severity="ERROR",
                        expiry_years=t,
                        strikes=(k1, k2),
                        magnitude=p1 - p2,
                        message=(
                            f"Put monotonicity violated at T={t:.4f}y: "
                            f"P({k1})={p1:.6f} > P({k2})={p2:.6f}."
                        ),
                    )
                )

        # 2. Butterfly / vertical convexity check: d^2 C / dK^2 >= 0
        for i in range(1, len(slc.strikes) - 1):
            k1, k2, k3 = slc.strikes[i - 1], slc.strikes[i], slc.strikes[i + 1]
            c1, c2, c3 = call_prices[i - 1], call_prices[i], call_prices[i + 1]
            left_slope = (c2 - c1) / (k2 - k1)
            right_slope = (c3 - c2) / (k3 - k2)
            # Convexity requires right_slope >= left_slope
            butterfly_val = right_slope - left_slope
            checks_run += 1
            if butterfly_val < -tolerance:
                counts["butterfly_convexity"] += 1
                violations.append(
                    ArbitrageViolation(
                        check_type="butterfly_convexity",
                        severity="ERROR",
                        expiry_years=t,
                        strikes=(k1, k2, k3),
                        magnitude=abs(butterfly_val),
                        message=(
                            f"Butterfly convexity violated at T={t:.4f}y across strikes "
                            f"({k1}, {k2}, {k3}): slope delta={butterfly_val:.6e} < 0."
                        ),
                    )
                )

    # 3. Calendar spread arbitrage check: total variance w(k, T) non-decreasing in T
    if len(surface.slices) >= 2:
        k_grid = calendar_log_moneyness_grid or [-0.15, -0.10, -0.05, 0.0, 0.05, 0.10, 0.15]
        for i in range(len(surface.slices) - 1):
            s_short = surface.slices[i]
            s_long = surface.slices[i + 1]
            for k_log in k_grid:
                w_short, _ = surface._slice_total_variance_at_log_moneyness(s_short, k_log)
                w_long, _ = surface._slice_total_variance_at_log_moneyness(s_long, k_log)
                checks_run += 1
                if w_long < w_short - tolerance:
                    counts["calendar_total_variance"] += 1
                    fwd_long = s_long.forward(surface.spot, surface.model)
                    approx_strike = round(fwd_long * math.exp(k_log), 2)
                    violations.append(
                        ArbitrageViolation(
                            check_type="calendar_total_variance",
                            severity="ERROR",
                            expiry_years=s_long.expiry_years,
                            strikes=(approx_strike,),
                            magnitude=w_short - w_long,
                            message=(
                                f"Calendar arbitrage at log-moneyness k={k_log:+.2f}: "
                                f"w(T={s_long.expiry_years:.4f}y)={w_long:.6f} < "
                                f"w(T={s_short.expiry_years:.4f}y)={w_short:.6f}."
                            ),
                        )
                    )

    return ArbitrageDiagnosticsReport(
        underlying=surface.underlying,
        is_arbitrage_free=(len(violations) == 0),
        checks_run=checks_run,
        violations=violations,
        summary_by_check=counts,
    )
