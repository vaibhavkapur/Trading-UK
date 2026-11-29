"""Configuration loading and strict SIM-only endpoint guardrails."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Tuple
from urllib.parse import urlparse

from saxo_engine.domain.exceptions import LiveEndpointForbiddenError
from saxo_engine.domain.models import AssetType
from saxo_engine.domain.money import to_decimal

ALLOWED_SIM_HOSTS = {
    "gateway.saxobank.com",
    "streaming.saxobank.com",
    "sim.logonvalidation.net",
    "localhost",
    "127.0.0.1",
}

FORBIDDEN_LIVE_HOSTS = {
    "live.logonvalidation.net",
    "live.saxobank.com",
}


def validate_sim_only_url(url: str, *, field_name: str) -> str:
    """Enforce strictly SIM-only or local mock endpoints; reject live Saxo endpoints."""
    parsed = urlparse(url.strip())
    if parsed.scheme not in {"https", "wss", "http", "ws"}:
        raise LiveEndpointForbiddenError(
            f"{field_name} has unsupported scheme {parsed.scheme!r}: {url}"
        )
    host = (parsed.hostname or "").lower()
    if not host:
        raise LiveEndpointForbiddenError(f"{field_name} is missing a host: {url}")

    if host in FORBIDDEN_LIVE_HOSTS or "live" in host:
        raise LiveEndpointForbiddenError(
            f"{field_name} targets forbidden LIVE host {host!r}; only SIM endpoints are permitted"
        )

    if host in {"localhost", "127.0.0.1"}:
        return url

    if host == "sim.logonvalidation.net":
        return url

    if host in {"gateway.saxobank.com", "streaming.saxobank.com"}:
        # Saxo OpenAPI SIM paths MUST start with /sim/openapi
        if not parsed.path.startswith("/sim/openapi"):
            raise LiveEndpointForbiddenError(
                f"{field_name} targets {host}{parsed.path} without '/sim/openapi' prefix; "
                "live Saxo endpoints are strictly prohibited"
            )
        return url

    raise LiveEndpointForbiddenError(
        f"{field_name} host {host!r} is not in the SIM allowlist ({sorted(ALLOWED_SIM_HOSTS)})"
    )


@dataclass(frozen=True)
class EndpointsConfig:
    rest_base_url: str
    streaming_ws_url: str
    token_url: str

    def __post_init__(self) -> None:
        validate_sim_only_url(self.rest_base_url, field_name="endpoints.rest_base_url")
        validate_sim_only_url(self.streaming_ws_url, field_name="endpoints.streaming_ws_url")
        validate_sim_only_url(self.token_url, field_name="endpoints.token_url")


@dataclass(frozen=True)
class AuthConfig:
    refresh_lead_seconds: int = 120
    auto_refresh: bool = True


@dataclass(frozen=True)
class StreamingConfig:
    heartbeat_interval_seconds: int = 15
    max_reconnect_attempts: int = 5
    initial_backoff_seconds: float = 0.25
    max_backoff_seconds: float = 5.0
    allow_fixture_fallback: bool = True


@dataclass(frozen=True)
class RiskControlsConfig:
    max_quote_age_seconds: int = 30
    max_single_order_notional_gbp: Decimal = Decimal("250000.00")
    max_position_notional_gbp: Decimal = Decimal("500000.00")
    require_reconciliation_before_retry: bool = True
    cash_reconciliation_tolerance: Decimal = Decimal("0.01")
    quantity_reconciliation_tolerance: Decimal = Decimal("0.0001")


@dataclass(frozen=True)
class SimCapabilitiesConfig:
    enabled_asset_types: Tuple[AssetType, ...]
    disabled_asset_types: Tuple[AssetType, ...]
    fixture_fallback_asset_types: Tuple[AssetType, ...]


@dataclass(frozen=True)
class EngineConfig:
    config_version: str
    environment: str
    transport_mode: str
    endpoints: EndpointsConfig
    auth: AuthConfig
    streaming: StreamingConfig
    risk_controls: RiskControlsConfig
    sim_capabilities: SimCapabilitiesConfig
    base_currency: str
    timezone: str
    fixtures_dir: Path

    def __post_init__(self) -> None:
        if self.environment.upper() != "SIM":
            raise LiveEndpointForbiddenError(
                f"environment must be 'SIM', got {self.environment!r}; live trading is disabled"
            )
        if self.transport_mode not in {"local_mock", "sim_http"}:
            raise ValueError(
                f"transport_mode must be 'local_mock' or 'sim_http', got {self.transport_mode!r}"
            )
        if self.timezone != "UTC":
            raise ValueError(f"timezone must be 'UTC', got {self.timezone!r}")

    @classmethod
    def from_dict(cls, raw: Dict[str, Any], *, base_dir: Path) -> "EngineConfig":
        env_override = os.getenv("SAXO_ENVIRONMENT")
        environment = env_override if env_override else str(raw.get("environment", "SIM"))

        mode_override = os.getenv("SAXO_MODE")
        transport_mode = mode_override if mode_override else str(raw.get("transport_mode", "local_mock"))

        ep = raw.get("endpoints", {})
        endpoints = EndpointsConfig(
            rest_base_url=os.getenv("SAXO_REST_BASE_URL", ep.get("rest_base_url", "")),
            streaming_ws_url=os.getenv("SAXO_STREAM_WS_URL", ep.get("streaming_ws_url", "")),
            token_url=os.getenv("SAXO_AUTH_TOKEN_URL", ep.get("token_url", "")),
        )

        auth_raw = raw.get("auth", {})
        auth = AuthConfig(
            refresh_lead_seconds=int(auth_raw.get("refresh_lead_seconds", 120)),
            auto_refresh=bool(auth_raw.get("auto_refresh", True)),
        )

        stream_raw = raw.get("streaming", {})
        streaming = StreamingConfig(
            heartbeat_interval_seconds=int(stream_raw.get("heartbeat_interval_seconds", 15)),
            max_reconnect_attempts=int(stream_raw.get("max_reconnect_attempts", 5)),
            initial_backoff_seconds=float(stream_raw.get("initial_backoff_seconds", 0.25)),
            max_backoff_seconds=float(stream_raw.get("max_backoff_seconds", 5.0)),
            allow_fixture_fallback=bool(stream_raw.get("allow_fixture_fallback", True)),
        )

        risk_raw = raw.get("risk_controls", {})
        risk = RiskControlsConfig(
            max_quote_age_seconds=int(risk_raw.get("max_quote_age_seconds", 30)),
            max_single_order_notional_gbp=to_decimal(
                risk_raw.get("max_single_order_notional_gbp", "250000.00"),
                field_name="max_single_order_notional_gbp",
            ),
            max_position_notional_gbp=to_decimal(
                risk_raw.get("max_position_notional_gbp", "500000.00"),
                field_name="max_position_notional_gbp",
            ),
            require_reconciliation_before_retry=bool(
                risk_raw.get("require_reconciliation_before_retry", True)
            ),
            cash_reconciliation_tolerance=to_decimal(
                risk_raw.get("cash_reconciliation_tolerance", "0.01"),
                field_name="cash_reconciliation_tolerance",
            ),
            quantity_reconciliation_tolerance=to_decimal(
                risk_raw.get("quantity_reconciliation_tolerance", "0.0001"),
                field_name="quantity_reconciliation_tolerance",
            ),
        )

        cap_raw = raw.get("sim_capabilities", {})
        capabilities = SimCapabilitiesConfig(
            enabled_asset_types=tuple(AssetType.parse(a) for a in cap_raw.get("enabled_asset_types", [])),
            disabled_asset_types=tuple(AssetType.parse(a) for a in cap_raw.get("disabled_asset_types", [])),
            fixture_fallback_asset_types=tuple(
                AssetType.parse(a) for a in cap_raw.get("fixture_fallback_asset_types", [])
            ),
        )

        reporting = raw.get("reporting", {})
        fixtures_rel = raw.get("fixtures_dir", "fixtures")
        fixtures_path = Path(fixtures_rel)
        if not fixtures_path.is_absolute():
            fixtures_path = (base_dir / fixtures_path).resolve()

        return cls(
            config_version=str(raw.get("config_version", "1.0.0")),
            environment=environment,
            transport_mode=transport_mode,
            endpoints=endpoints,
            auth=auth,
            streaming=streaming,
            risk_controls=risk,
            sim_capabilities=capabilities,
            base_currency=str(reporting.get("base_currency", "GBP")),
            timezone=str(reporting.get("timezone", "UTC")),
            fixtures_dir=fixtures_path,
        )

    @classmethod
    def from_file(cls, path: Path) -> "EngineConfig":
        resolved = path.resolve()
        raw = json.loads(resolved.read_text(encoding="utf-8"))
        # Resolve relative fixtures_dir against project root (parent of configs/ if inside configs/)
        base_dir = resolved.parent.parent if resolved.parent.name == "configs" else resolved.parent
        return cls.from_dict(raw, base_dir=base_dir)
