"""Configuration loader and strict live-endpoint safety guardrails."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .domain.exceptions import SafetyGuardrailError
from .domain.models import BrokerId
from .domain.money import CurrencyCode, to_decimal

# Hard-blocked live production broker endpoints / ports.
FORBIDDEN_LIVE_PATTERNS: List[str] = [
    ":7496",                      # IBKR Live TWS
    ":4001",                      # IBKR Live IB Gateway
    "live.trading212.com",        # Trading 212 Live REST
    "api.ig.com",                 # IG Live REST (demo is demo-api.ig.com)
    "api-fxtrade.oanda.com",      # OANDA Live REST (practice is api-fxpractice.oanda.com)
    "stream-fxtrade.oanda.com",   # OANDA Live Stream
    "gateway.saxobank.com/openapi",  # Saxo Live OpenAPI (sim is /sim/openapi)
]


@dataclass(frozen=True)
class RiskLimitsConfig:
    max_order_notional_gbp: Decimal
    max_order_quantity: Decimal
    max_quote_age_seconds: int
    price_collar_bps: int


@dataclass(frozen=True)
class CircuitBreakerConfig:
    failure_threshold: int
    recovery_timeout_seconds: int
    half_open_max_probes: int


@dataclass(frozen=True)
class ReconciliationConfig:
    cash_tolerance_gbp: Decimal
    quantity_tolerance: Decimal


@dataclass(frozen=True)
class BrokerEndpointConfig:
    broker: BrokerId
    enabled: bool
    mode: str  # "fixture" or "demo_bridge"
    endpoint: str
    account_id: str
    credential_ttl_seconds: int
    credential_env: Optional[str] = None


@dataclass(frozen=True)
class GatewayConfig:
    config_version: str
    environment: str
    allow_live_brokers: bool
    base_currency: CurrencyCode
    storage_backend: str
    sqlite_path: str
    risk_limits: RiskLimitsConfig
    circuit_breaker: CircuitBreakerConfig
    reconciliation: ReconciliationConfig
    brokers: Dict[BrokerId, BrokerEndpointConfig]
    fixtures_dir: Path

    def validate_safety(self) -> None:
        """Fail closed if any live broker setting or live endpoint is configured."""
        if self.allow_live_brokers:
            raise SafetyGuardrailError(
                "allow_live_brokers=true is prohibited in this engineering prototype."
            )
        if self.environment.lower() in {"prod", "production", "live"}:
            raise SafetyGuardrailError(
                f"Environment {self.environment!r} is prohibited; use offline_sim or demo_only."
            )
        for broker_id, bcfg in self.brokers.items():
            if bcfg.mode not in {"fixture", "demo_bridge"}:
                raise SafetyGuardrailError(
                    f"Unsupported broker mode {bcfg.mode!r} for {broker_id.value}; "
                    f"only 'fixture' and 'demo_bridge' are permitted."
                )
            lower_ep = bcfg.endpoint.lower()
            for pattern in FORBIDDEN_LIVE_PATTERNS:
                if pattern in lower_ep:
                    # Allow demo-api.ig.com while blocking api.ig.com
                    if pattern == "api.ig.com" and "demo-api.ig.com" in lower_ep:
                        continue
                    raise SafetyGuardrailError(
                        f"Live endpoint blocked for {broker_id.value}: {bcfg.endpoint!r} "
                        f"matches forbidden pattern {pattern!r}."
                    )


def load_config(config_path: Path) -> GatewayConfig:
    """Load and validate a gateway JSON configuration file."""
    path = Path(config_path).resolve()
    raw: Dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))

    # Resolve fixtures directory relative to project root (parent of configs/) or config file
    fixtures_raw = raw.get("fixtures_dir", "fixtures")
    candidate_root = path.parent.parent / fixtures_raw
    if candidate_root.exists():
        fixtures_dir = candidate_root.resolve()
    else:
        fixtures_dir = (path.parent / fixtures_raw).resolve()

    rl = raw["risk_limits"]
    cb = raw["circuit_breaker"]
    rc = raw["reconciliation"]
    st = raw["storage"]

    brokers: Dict[BrokerId, BrokerEndpointConfig] = {}
    for key, bdata in raw["brokers"].items():
        bid = BrokerId(key.lower())
        brokers[bid] = BrokerEndpointConfig(
            broker=bid,
            enabled=bool(bdata.get("enabled", True)),
            mode=str(bdata.get("mode", "fixture")),
            endpoint=str(bdata["endpoint"]),
            account_id=str(bdata["account_id"]),
            credential_ttl_seconds=int(bdata.get("credential_ttl_seconds", 3600)),
            credential_env=bdata.get("credential_env"),
        )

    cfg = GatewayConfig(
        config_version=str(raw["config_version"]),
        environment=str(raw["environment"]),
        allow_live_brokers=bool(raw.get("allow_live_brokers", False)),
        base_currency=CurrencyCode(str(raw.get("base_currency", "GBP")).upper()),
        storage_backend=str(st.get("backend", "sqlite")),
        sqlite_path=str(st.get("sqlite_path", ":memory:")),
        risk_limits=RiskLimitsConfig(
            max_order_notional_gbp=to_decimal(rl["max_order_notional_gbp"], field_name="max_order_notional_gbp"),
            max_order_quantity=to_decimal(rl["max_order_quantity"], field_name="max_order_quantity"),
            max_quote_age_seconds=int(rl["max_quote_age_seconds"]),
            price_collar_bps=int(rl["price_collar_bps"]),
        ),
        circuit_breaker=CircuitBreakerConfig(
            failure_threshold=int(cb["failure_threshold"]),
            recovery_timeout_seconds=int(cb["recovery_timeout_seconds"]),
            half_open_max_probes=int(cb["half_open_max_probes"]),
        ),
        reconciliation=ReconciliationConfig(
            cash_tolerance_gbp=to_decimal(rc["cash_tolerance_gbp"], field_name="cash_tolerance_gbp"),
            quantity_tolerance=to_decimal(rc["quantity_tolerance"], field_name="quantity_tolerance"),
        ),
        brokers=brokers,
        fixtures_dir=fixtures_dir,
    )
    cfg.validate_safety()
    return cfg
