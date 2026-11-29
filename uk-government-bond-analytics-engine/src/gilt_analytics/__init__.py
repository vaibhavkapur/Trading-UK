"""UK Government Bond Analytics Engine — offline-first conventional gilt pricing & curve risk."""

from gilt_analytics.config import EngineConfig, load_config
from gilt_analytics.service import GiltAnalyticsService

__all__ = [
    "EngineConfig",
    "GiltAnalyticsService",
    "load_config",
]
__version__ = "0.1.0"
