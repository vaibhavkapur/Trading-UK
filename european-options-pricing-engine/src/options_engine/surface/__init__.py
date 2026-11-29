"""Volatility surface interpolation and static-arbitrage diagnostics."""

from options_engine.surface.arbitrage import (
    ArbitrageDiagnosticsReport,
    ArbitrageViolation,
    check_put_call_parity,
    diagnose_surface_arbitrage,
)
from options_engine.surface.vol_surface import (
    SurfaceInterpolationResult,
    VolatilitySlice,
    VolatilitySurface,
    build_synthetic_surface,
)

__all__ = [
    "VolatilitySlice",
    "VolatilitySurface",
    "SurfaceInterpolationResult",
    "build_synthetic_surface",
    "ArbitrageViolation",
    "ArbitrageDiagnosticsReport",
    "check_put_call_parity",
    "diagnose_surface_arbitrage",
]
