"""Interactive Brokers multi-asset trading engine (offline simulator default)."""

from ib_engine.config import EngineConfig, load_config
from ib_engine.engine import TradingEngine

__all__ = ["EngineConfig", "TradingEngine", "load_config"]
__version__ = "0.1.0"
