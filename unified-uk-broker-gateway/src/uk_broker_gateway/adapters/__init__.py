"""Adapter implementations (five UK broker fixtures, optional sibling discovery, SQLite store)."""

from __future__ import annotations

from .brokers import (
    IBKRFixtureAdapter,
    IGFixtureAdapter,
    OandaFixtureAdapter,
    SaxoFixtureAdapter,
    Trading212FixtureAdapter,
    build_default_fixture_adapters,
)
from .engine_bridges import SiblingEngineProbe, discover_optional_sibling_engines
from .fixture_base import BaseFixtureBrokerAdapter
from .storage import GatewayStore, IdempotencyRecord, compute_payload_hash, redact_secrets

__all__ = [
    "BaseFixtureBrokerAdapter",
    "GatewayStore",
    "IBKRFixtureAdapter",
    "IGFixtureAdapter",
    "IdempotencyRecord",
    "OandaFixtureAdapter",
    "SaxoFixtureAdapter",
    "SiblingEngineProbe",
    "Trading212FixtureAdapter",
    "build_default_fixture_adapters",
    "compute_payload_hash",
    "discover_optional_sibling_engines",
    "redact_secrets",
]
