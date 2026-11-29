"""European Options Pricing Engine.

Offline-first pricing, implied volatility, analytic Greeks, volatility surface
diagnostics, and portfolio scenario engine for European-exercise options.
"""

from options_engine.config import EngineConfig, load_config
from options_engine.models import (
    ContractSpec,
    Currency,
    DayCountConvention,
    ExerciseStyle,
    Greeks,
    MarketDataProvenance,
    MarketDataSnapshot,
    OptionType,
    PortfolioPosition,
    PricingModel,
    PricingRequest,
    PricingResult,
    UnderlyingType,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "EngineConfig",
    "load_config",
    "ContractSpec",
    "Currency",
    "DayCountConvention",
    "ExerciseStyle",
    "Greeks",
    "MarketDataProvenance",
    "MarketDataSnapshot",
    "OptionType",
    "PortfolioPosition",
    "PricingModel",
    "PricingRequest",
    "PricingResult",
    "UnderlyingType",
]
