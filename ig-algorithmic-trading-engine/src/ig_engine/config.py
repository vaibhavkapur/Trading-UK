"""Configuration loading, demo-only URL allowlist, and redacted credentials."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse

from .errors import EndpointNotAllowedError, LiveEndpointForbiddenError


FORBIDDEN_LIVE_HOSTS = frozenset(
    {
        "api.ig.com",
        "apd.marketdatasystems.com",
        "live-api.ig.com",
    }
)

DEFAULT_ALLOWED_DEMO_HOSTS = frozenset(
    {
        "demo-api.ig.com",
        "demo-apd.marketdatasystems.com",
        "localhost",
        "127.0.0.1",
    }
)


class DemoAllowlist:
    """Enforces a strict demo-only endpoint allowlist; blocks all live IG hosts."""

    def __init__(self, allowed_hosts: Tuple[str, ...] = ()) -> None:
        hosts = {h.strip().lower() for h in allowed_hosts if h.strip()} or set(
            DEFAULT_ALLOWED_DEMO_HOSTS
        )
        forbidden_overlap = hosts & FORBIDDEN_LIVE_HOSTS
        if forbidden_overlap:
            raise LiveEndpointForbiddenError(
                f"Live IG endpoints are permanently forbidden in allowlist: {sorted(forbidden_overlap)}"
            )
        self.allowed_hosts = frozenset(hosts)

    def validate_url(self, url: str) -> str:
        """Validate a REST or Lightstreamer URL against the demo-only policy."""
        parsed = urlparse(url)
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()

        if not host:
            raise EndpointNotAllowedError(f"URL is missing a host: {url!r}")

        if host in FORBIDDEN_LIVE_HOSTS or (
            host.endswith(".ig.com") and not host.startswith("demo-")
        ):
            raise LiveEndpointForbiddenError(
                f"Live IG endpoint blocked by safety policy: {url!r}"
            )

        if scheme == "mock":
            if host not in self.allowed_hosts:
                raise EndpointNotAllowedError(
                    f"Mock host {host!r} is not in demo allowlist {sorted(self.allowed_hosts)}"
                )
            return url

        if scheme not in {"https", "wss"}:
            if not (scheme in {"http", "ws"} and host in {"localhost", "127.0.0.1"}):
                raise EndpointNotAllowedError(
                    f"Non-TLS external endpoint blocked: {url!r}"
                )

        if host not in self.allowed_hosts:
            raise EndpointNotAllowedError(
                f"Endpoint host {host!r} is not in demo allowlist {sorted(self.allowed_hosts)}"
            )
        return url


@dataclass(frozen=True)
class DemoCredentials:
    """Credentials loaded strictly from environment variables and redacted on repr/str."""

    api_key: str
    identifier: str
    password: str

    def __repr__(self) -> str:
        return "DemoCredentials(api_key='***REDACTED***', identifier='***REDACTED***', password='***REDACTED***')"

    __str__ = __repr__

    @classmethod
    def from_env(cls, prefix: str = "IG_DEMO_") -> Optional["DemoCredentials"]:
        api_key = os.environ.get(f"{prefix}API_KEY", "").strip()
        identifier = os.environ.get(f"{prefix}IDENTIFIER", "").strip()
        password = os.environ.get(f"{prefix}PASSWORD", "").strip()
        if not (api_key and identifier and password):
            return None
        return cls(api_key=api_key, identifier=identifier, password=password)


@dataclass(frozen=True)
class SessionConfig:
    auth_mode: str = "oauth_v3"  # "oauth_v3" or "cst_v2"
    token_ttl_seconds: int = 60
    refresh_skew_seconds: int = 10


@dataclass(frozen=True)
class StreamingConfig:
    max_quote_age_seconds: int = 5
    reconnect_base_delay_seconds: float = 0.5
    reconnect_max_delay_seconds: float = 8.0
    max_reconnect_attempts: int = 5


@dataclass(frozen=True)
class RiskConfig:
    require_stop_loss: bool = True
    allow_close_on_edits_only: bool = True
    max_single_order_notional_gbp: Decimal = Decimal("250000.00")
    max_instrument_exposure_gbp: Decimal = Decimal("300000.00")
    max_total_gross_exposure_gbp: Decimal = Decimal("500000.00")
    max_risk_per_trade_gbp: Decimal = Decimal("1500.00")
    max_risk_per_trade_pct_equity: Decimal = Decimal("3.00")
    max_margin_utilization_pct: Decimal = Decimal("50.00")
    max_open_positions: int = 5


@dataclass(frozen=True)
class ConfirmationConfig:
    poll_timeout_seconds: float = 5.0
    poll_interval_seconds: float = 0.25
    max_poll_attempts: int = 5


@dataclass(frozen=True)
class StrategyConfig:
    name: str = "sma_crossover_v1"
    epic: str = "CS.D.GBPUSD.MINI.IP"
    fast_window: int = 3
    slow_window: int = 6
    order_size: Decimal = Decimal("2.0")
    stop_distance_points: Decimal = Decimal("25.0")
    limit_distance_points: Decimal = Decimal("50.0")
    guaranteed_stop: bool = False


@dataclass(frozen=True)
class EngineConfig:
    config_version: str
    environment: str
    account_currency: str
    base_url: str
    stream_url: str
    allowed_demo_hosts: Tuple[str, ...]
    session: SessionConfig
    streaming: StreamingConfig
    risk: RiskConfig
    confirmation: ConfirmationConfig
    strategy: StrategyConfig
    fx_rates_to_gbp: Dict[str, Decimal]

    def allowlist(self) -> DemoAllowlist:
        return DemoAllowlist(self.allowed_demo_hosts)

    def validate_endpoints(self) -> None:
        allowlist = self.allowlist()
        allowlist.validate_url(self.base_url)
        allowlist.validate_url(self.stream_url)


def load_config(path: Path) -> EngineConfig:
    """Load and validate an EngineConfig JSON file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    allowed = tuple(raw.get("allowed_demo_hosts", list(DEFAULT_ALLOWED_DEMO_HOSTS)))
    session_raw = raw.get("session", {})
    streaming_raw = raw.get("streaming", {})
    risk_raw = raw.get("risk", {})
    conf_raw = raw.get("confirmation", {})
    strat_raw = raw.get("strategy", {})
    fx_raw = raw.get("fx_rates_to_gbp", {"GBP": "1.000000", "USD": "0.785000", "EUR": "0.855000"})

    cfg = EngineConfig(
        config_version=str(raw["config_version"]),
        environment=str(raw.get("environment", "offline_mock")),
        account_currency=str(raw.get("account_currency", "GBP")),
        base_url=str(raw["base_url"]),
        stream_url=str(raw["stream_url"]),
        allowed_demo_hosts=allowed,
        session=SessionConfig(
            auth_mode=str(session_raw.get("auth_mode", "oauth_v3")),
            token_ttl_seconds=int(session_raw.get("token_ttl_seconds", 60)),
            refresh_skew_seconds=int(session_raw.get("refresh_skew_seconds", 10)),
        ),
        streaming=StreamingConfig(
            max_quote_age_seconds=int(streaming_raw.get("max_quote_age_seconds", 5)),
            reconnect_base_delay_seconds=float(streaming_raw.get("reconnect_base_delay_seconds", 0.5)),
            reconnect_max_delay_seconds=float(streaming_raw.get("reconnect_max_delay_seconds", 8.0)),
            max_reconnect_attempts=int(streaming_raw.get("max_reconnect_attempts", 5)),
        ),
        risk=RiskConfig(
            require_stop_loss=bool(risk_raw.get("require_stop_loss", True)),
            allow_close_on_edits_only=bool(risk_raw.get("allow_close_on_edits_only", True)),
            max_single_order_notional_gbp=Decimal(str(risk_raw.get("max_single_order_notional_gbp", "250000.00"))),
            max_instrument_exposure_gbp=Decimal(str(risk_raw.get("max_instrument_exposure_gbp", "300000.00"))),
            max_total_gross_exposure_gbp=Decimal(str(risk_raw.get("max_total_gross_exposure_gbp", "500000.00"))),
            max_risk_per_trade_gbp=Decimal(str(risk_raw.get("max_risk_per_trade_gbp", "1500.00"))),
            max_risk_per_trade_pct_equity=Decimal(str(risk_raw.get("max_risk_per_trade_pct_equity", "3.00"))),
            max_margin_utilization_pct=Decimal(str(risk_raw.get("max_margin_utilization_pct", "50.00"))),
            max_open_positions=int(risk_raw.get("max_open_positions", 5)),
        ),
        confirmation=ConfirmationConfig(
            poll_timeout_seconds=float(conf_raw.get("poll_timeout_seconds", 5.0)),
            poll_interval_seconds=float(conf_raw.get("poll_interval_seconds", 0.25)),
            max_poll_attempts=int(conf_raw.get("max_poll_attempts", 5)),
        ),
        strategy=StrategyConfig(
            name=str(strat_raw.get("name", "sma_crossover_v1")),
            epic=str(strat_raw.get("epic", "CS.D.GBPUSD.MINI.IP")),
            fast_window=int(strat_raw.get("fast_window", 3)),
            slow_window=int(strat_raw.get("slow_window", 6)),
            order_size=Decimal(str(strat_raw.get("order_size", "2.0"))),
            stop_distance_points=Decimal(str(strat_raw.get("stop_distance_points", "25.0"))),
            limit_distance_points=Decimal(str(strat_raw.get("limit_distance_points", "50.0"))),
            guaranteed_stop=bool(strat_raw.get("guaranteed_stop", False)),
        ),
        fx_rates_to_gbp={k.upper(): Decimal(str(v)) for k, v in fx_raw.items()},
    )
    cfg.validate_endpoints()
    return cfg
