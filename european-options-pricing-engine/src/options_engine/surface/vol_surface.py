"""Synthetic strike/expiry volatility surface with total-variance interpolation."""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from options_engine.models import MarketDataProvenance, PricingModel
from options_engine.validation import ValidationError


@dataclass(frozen=True)
class VolatilitySlice:
    """Implied volatility smile at a single expiry T (in years)."""

    expiry_years: float
    strikes: Tuple[float, ...]
    implied_vols: Tuple[float, ...]
    risk_free_rate: float
    dividend_yield: float

    def __post_init__(self) -> None:
        if self.expiry_years <= 0.0:
            raise ValidationError(f"Slice expiry_years must be > 0; got {self.expiry_years}.")
        if len(self.strikes) < 2 or len(self.strikes) != len(self.implied_vols):
            raise ValidationError("Slice requires at least 2 strikes with matching implied_vols length.")
        if any(k <= 0.0 for k in self.strikes):
            raise ValidationError("All surface strikes must be strictly positive.")
        if list(self.strikes) != sorted(self.strikes) or len(set(self.strikes)) != len(self.strikes):
            raise ValidationError("Slice strikes must be strictly increasing.")
        if any((not math.isfinite(v)) or v <= 0.0 for v in self.implied_vols):
            raise ValidationError("All slice implied volatilities must be finite and strictly positive.")

    def forward(self, spot: float, model: PricingModel) -> float:
        if model == PricingModel.BLACK76:
            return spot
        return spot * math.exp((self.risk_free_rate - self.dividend_yield) * self.expiry_years)


@dataclass(frozen=True)
class SurfaceInterpolationResult:
    strike: float
    expiry_years: float
    implied_volatility: float
    total_variance: float
    log_moneyness: float
    extrapolated_strike: bool
    extrapolated_expiry: bool

    def to_dict(self) -> Dict[str, object]:
        return {
            "strike": self.strike,
            "expiry_years": self.expiry_years,
            "implied_volatility": self.implied_volatility,
            "total_variance": self.total_variance,
            "log_moneyness": self.log_moneyness,
            "extrapolated_strike": self.extrapolated_strike,
            "extrapolated_expiry": self.extrapolated_expiry,
        }


class VolatilitySurface:
    """Strike × expiry implied volatility surface using total-variance interpolation.

    Interpolates total variance w(k, T) = sigma(k, T)^2 * T:
    - Across log-moneyness k = ln(K / F(T)) within each expiry slice: piecewise linear in w(k).
    - Across expiry T at constant log-moneyness k: linear in total variance w(k, T) vs T.
    Flat wing/expiry extrapolation is explicitly flagged in the result.
    """

    def __init__(
        self,
        underlying: str,
        spot: float,
        model: PricingModel,
        slices: Sequence[VolatilitySlice],
        provenance: Optional[MarketDataProvenance] = None,
    ) -> None:
        if spot <= 0.0:
            raise ValidationError(f"Surface spot must be > 0; got {spot}.")
        if len(slices) < 1:
            raise ValidationError("VolatilitySurface requires at least one expiry slice.")

        ordered = sorted(slices, key=lambda s: s.expiry_years)
        expiries = [s.expiry_years for s in ordered]
        if len(set(expiries)) != len(expiries):
            raise ValidationError("VolatilitySurface slices must have distinct expiry_years.")

        self.underlying = underlying
        self.spot = spot
        self.model = model
        self.slices: Tuple[VolatilitySlice, ...] = tuple(ordered)
        self.provenance = provenance

    @property
    def expiries(self) -> Tuple[float, ...]:
        return tuple(s.expiry_years for s in self.slices)

    def _slice_total_variance_at_log_moneyness(
        self, slc: VolatilitySlice, log_moneyness: float
    ) -> tuple[float, bool]:
        fwd = slc.forward(self.spot, self.model)
        ks = [math.log(k / fwd) for k in slc.strikes]
        ws = [(v * v) * slc.expiry_years for v in slc.implied_vols]

        if log_moneyness <= ks[0]:
            return ws[0], log_moneyness < ks[0] - 1e-12
        if log_moneyness >= ks[-1]:
            return ws[-1], log_moneyness > ks[-1] + 1e-12

        idx = bisect.bisect_right(ks, log_moneyness) - 1
        k0, k1 = ks[idx], ks[idx + 1]
        w0, w1 = ws[idx], ws[idx + 1]
        alpha = (log_moneyness - k0) / (k1 - k0)
        return w0 + alpha * (w1 - w0), False

    def interpolate_rate_and_div(self, expiry_years: float) -> tuple[float, float]:
        expiries = self.expiries
        if expiry_years <= expiries[0]:
            return self.slices[0].risk_free_rate, self.slices[0].dividend_yield
        if expiry_years >= expiries[-1]:
            return self.slices[-1].risk_free_rate, self.slices[-1].dividend_yield
        idx = bisect.bisect_right(expiries, expiry_years) - 1
        t0, t1 = expiries[idx], expiries[idx + 1]
        alpha = (expiry_years - t0) / (t1 - t0)
        r = self.slices[idx].risk_free_rate + alpha * (
            self.slices[idx + 1].risk_free_rate - self.slices[idx].risk_free_rate
        )
        q = self.slices[idx].dividend_yield + alpha * (
            self.slices[idx + 1].dividend_yield - self.slices[idx].dividend_yield
        )
        return r, q

    def implied_volatility(self, strike: float, expiry_years: float) -> SurfaceInterpolationResult:
        """Query interpolated implied volatility at arbitrary (strike, expiry_years)."""
        if strike <= 0.0:
            raise ValidationError(f"Query strike must be > 0; got {strike}.")
        if expiry_years <= 0.0:
            raise ValidationError(f"Query expiry_years must be > 0; got {expiry_years}.")

        r, q = self.interpolate_rate_and_div(expiry_years)
        fwd = self.spot if self.model == PricingModel.BLACK76 else self.spot * math.exp((r - q) * expiry_years)
        k = math.log(strike / fwd)

        expiries = self.expiries
        if expiry_years <= expiries[0]:
            w_ref, extrap_k = self._slice_total_variance_at_log_moneyness(self.slices[0], k)
            # Flat implied vol extrapolation below shortest expiry
            sigma = math.sqrt(w_ref / expiries[0])
            w = sigma * sigma * expiry_years
            return SurfaceInterpolationResult(
                strike=strike,
                expiry_years=expiry_years,
                implied_volatility=sigma,
                total_variance=w,
                log_moneyness=k,
                extrapolated_strike=extrap_k,
                extrapolated_expiry=expiry_years < expiries[0] - 1e-12,
            )

        if expiry_years >= expiries[-1]:
            w_ref, extrap_k = self._slice_total_variance_at_log_moneyness(self.slices[-1], k)
            sigma = math.sqrt(w_ref / expiries[-1])
            w = sigma * sigma * expiry_years
            return SurfaceInterpolationResult(
                strike=strike,
                expiry_years=expiry_years,
                implied_volatility=sigma,
                total_variance=w,
                log_moneyness=k,
                extrapolated_strike=extrap_k,
                extrapolated_expiry=expiry_years > expiries[-1] + 1e-12,
            )

        idx = bisect.bisect_right(expiries, expiry_years) - 1
        s0, s1 = self.slices[idx], self.slices[idx + 1]
        t0, t1 = s0.expiry_years, s1.expiry_years

        if abs(expiry_years - t0) <= 1e-12:
            w0, extrap0 = self._slice_total_variance_at_log_moneyness(s0, k)
            sigma = math.sqrt(max(w0, 1e-12) / t0)
            return SurfaceInterpolationResult(
                strike=strike,
                expiry_years=expiry_years,
                implied_volatility=sigma,
                total_variance=w0,
                log_moneyness=k,
                extrapolated_strike=extrap0,
                extrapolated_expiry=False,
            )

        if abs(expiry_years - t1) <= 1e-12:
            w1, extrap1 = self._slice_total_variance_at_log_moneyness(s1, k)
            sigma = math.sqrt(max(w1, 1e-12) / t1)
            return SurfaceInterpolationResult(
                strike=strike,
                expiry_years=expiry_years,
                implied_volatility=sigma,
                total_variance=w1,
                log_moneyness=k,
                extrapolated_strike=extrap1,
                extrapolated_expiry=False,
            )

        w0, extrap0 = self._slice_total_variance_at_log_moneyness(s0, k)
        w1, extrap1 = self._slice_total_variance_at_log_moneyness(s1, k)

        alpha = (expiry_years - t0) / (t1 - t0)
        w = max(w0 + alpha * (w1 - w0), 1e-12)
        sigma = math.sqrt(w / expiry_years)

        return SurfaceInterpolationResult(
            strike=strike,
            expiry_years=expiry_years,
            implied_volatility=sigma,
            total_variance=w,
            log_moneyness=k,
            extrapolated_strike=(extrap0 or extrap1),
            extrapolated_expiry=False,
        )

    def to_dict(self) -> Dict[str, object]:
        return {
            "underlying": self.underlying,
            "spot": self.spot,
            "model": self.model.value,
            "provenance": self.provenance.to_dict() if self.provenance else None,
            "slices": [
                {
                    "expiry_years": s.expiry_years,
                    "risk_free_rate": s.risk_free_rate,
                    "dividend_yield": s.dividend_yield,
                    "strikes": list(s.strikes),
                    "implied_vols": list(s.implied_vols),
                }
                for s in self.slices
            ],
        }


def build_synthetic_surface(
    underlying: str,
    spot: float,
    strikes: Sequence[float],
    expiries_years: Sequence[float],
    risk_free_rate: float = 0.045,
    dividend_yield: float = 0.035,
    atm_vol: float = 0.16,
    term_slope: float = 0.015,
    skew: float = -0.18,
    convexity: float = 0.12,
    model: PricingModel = PricingModel.BSM,
    provenance: Optional[MarketDataProvenance] = None,
) -> VolatilitySurface:
    """Build a smooth, arbitrage-free synthetic UK/EU equity index volatility surface.

    Uses a mild dampened log-moneyness skew with upward-sloping term structure so
    total implied variance increases monotonically with expiry and call prices remain convex.
    """
    slices: List[VolatilitySlice] = []
    ordered_strikes = tuple(sorted(float(k) for k in strikes))
    for t in sorted(float(e) for e in expiries_years):
        fwd = spot if model == PricingModel.BLACK76 else spot * math.exp((risk_free_rate - dividend_yield) * t)
        atm_t = atm_vol + term_slope * math.sqrt(t)
        # Dampen skew slightly with maturity to mimic listed index options (FTSE 100 / SX5E)
        skew_scale = 1.0 / (1.0 + 0.5 * math.sqrt(t))
        vols = []
        for k_strike in ordered_strikes:
            k_log = math.log(k_strike / fwd)
            vol = atm_t + (skew * skew_scale) * k_log + (convexity * skew_scale) * (k_log * k_log)
            vols.append(max(vol, 0.04))
        slices.append(
            VolatilitySlice(
                expiry_years=t,
                strikes=ordered_strikes,
                implied_vols=tuple(vols),
                risk_free_rate=risk_free_rate,
                dividend_yield=dividend_yield,
            )
        )

    return VolatilitySurface(
        underlying=underlying,
        spot=spot,
        model=model,
        slices=slices,
        provenance=provenance,
    )
