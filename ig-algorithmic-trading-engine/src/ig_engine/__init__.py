"""IG Algorithmic Trading Engine (Demo-Only Offline Prototype)."""

from .config import DemoAllowlist, EngineConfig, load_config
from .errors import (
    AuthenticationError,
    ConfirmationError,
    EndpointNotAllowedError,
    EngineError,
    InstrumentNotFoundError,
    LiveEndpointForbiddenError,
    RiskRejectionError,
    StreamUnavailableError,
)

__all__ = [
    "AuthenticationError",
    "ConfirmationError",
    "DemoAllowlist",
    "EndpointNotAllowedError",
    "EngineConfig",
    "EngineError",
    "InstrumentNotFoundError",
    "LiveEndpointForbiddenError",
    "RiskRejectionError",
    "StreamUnavailableError",
    "load_config",
]
