"""Configuration loading and strict practice-only endpoint guardrails."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import urlparse

from oanda_engine.types import (
    AccountMode,
    ConfigurationError,
    LiveEndpointForbiddenError,
    SecretToken,
    to_decimal,
)

ALLOWED_PRACTICE_REST_HOSTS = frozenset({"api-fxpractice.oanda.com", "localhost", "127.0.0.1"})
ALLOWED_PRACTICE_STREAM_HOSTS = frozenset(
    {"stream-fxpractice.oanda.com", "localhost", "127.0.0.1"}
)
FORBIDDEN_LIVE_HOSTS = frozenset({"api-fxtrade.oanda.com", "stream-fxtrade.oanda.com"})


def validate_practice_url(url: str, *, stream: bool = False) -> str:
    """Ensure only OANDA v20 practice endpoints (or local mocks) are permitted."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host in FORBIDDEN_LIVE_HOSTS or "fxtrade" in host:
        raise LiveEndpointForbiddenError(
            f"Live OANDA endpoint {url!r} is strictly forbidden; practice-only mode enforced."
        )
    allowed = ALLOWED_PRACTICE_STREAM_HOSTS if stream else ALLOWED_PRACTICE_REST_HOSTS
    if host not in allowed:
        raise ConfigurationError(
            f"Unsupported {'stream' if stream else 'REST'} host {host!r}; allowed: {sorted(allowed)}"
        )
    if host not in ("localhost", "127.0.0.1") and parsed.scheme != "https":
        raise ConfigurationError(f"Practice endpoint must use HTTPS: {url!r}")
    return url.rstrip("/")


@dataclass(frozen=True)
class RiskLimits:
    max_instrument_notional_home: Decimal = Decimal("100000.00")
    max_total_gross_exposure_home: Decimal = Decimal("250000.00")
    max_net_currency_exposure_home: Decimal = Decimal("150000.00")
    max_order_units: Decimal = Decimal("200000")
    max_margin_utilization_pct: Decimal = Decimal("50.00")
    margin_closeout_warning_pct: Decimal = Decimal("40.00")
    margin_closeout_pct: Decimal = Decimal("50.00")
    max_quote_age_seconds: int = 15
    heartbeat_timeout_seconds: int = 10

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RiskLimits:
        return cls(
            max_instrument_notional_home=to_decimal(data.get("max_instrument_notional_home", "100000.00")),
            max_total_gross_exposure_home=to_decimal(data.get("max_total_gross_exposure_home", "250000.00")),
            max_net_currency_exposure_home=to_decimal(data.get("max_net_currency_exposure_home", "150000.00")),
            max_order_units=to_decimal(data.get("max_order_units", "200000")),
            max_margin_utilization_pct=to_decimal(data.get("max_margin_utilization_pct", "50.00")),
            margin_closeout_warning_pct=to_decimal(data.get("margin_closeout_warning_pct", "40.00")),
            margin_closeout_pct=to_decimal(data.get("margin_closeout_pct", "50.00")),
            max_quote_age_seconds=int(data.get("max_quote_age_seconds", 15)),
            heartbeat_timeout_seconds=int(data.get("heartbeat_timeout_seconds", 10)),
        )


@dataclass(frozen=True)
class ExecutionSettings:
    require_tradeable_quote: bool = True
    require_fresh_quote_after_recovery: bool = True
    block_orders_on_stream_disconnect: bool = True
    default_commission_per_million_home: Decimal = Decimal("0.00")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> ExecutionSettings:
        return cls(
            require_tradeable_quote=bool(data.get("require_tradeable_quote", True)),
            require_fresh_quote_after_recovery=bool(
                data.get("require_fresh_quote_after_recovery", True)
            ),
            block_orders_on_stream_disconnect=bool(
                data.get("block_orders_on_stream_disconnect", True)
            ),
            default_commission_per_million_home=to_decimal(
                data.get("default_commission_per_million_home", "0.00")
            ),
        )


@dataclass(frozen=True)
class FinancingSettings:
    rollover_hour_utc: int = 22
    day_count_basis: int = 365
    use_instrument_rates: bool = True
    fallback_long_rate: Decimal = Decimal("-0.0250")
    fallback_short_rate: Decimal = Decimal("-0.0150")

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> FinancingSettings:
        return cls(
            rollover_hour_utc=int(data.get("rollover_hour_utc", 22)),
            day_count_basis=int(data.get("day_count_basis", 365)),
            use_instrument_rates=bool(data.get("use_instrument_rates", True)),
            fallback_long_rate=to_decimal(data.get("fallback_long_rate", "-0.0250")),
            fallback_short_rate=to_decimal(data.get("fallback_short_rate", "-0.0150")),
        )


@dataclass(frozen=True)
class EngineConfig:
    config_version: str = "1.0.0"
    environment: str = "practice"
    transport: str = "fixture"
    rest_base_url: str = "https://api-fxpractice.oanda.com"
    stream_base_url: str = "https://stream-fxpractice.oanda.com"
    account_id: str = "101-004-0000000-001"
    home_currency: str = "GBP"
    account_mode: AccountMode = AccountMode.NETTING
    fixtures_dir: Path = Path("fixtures")
    api_token: SecretToken = field(default_factory=lambda: SecretToken(""))
    risk_limits: RiskLimits = field(default_factory=RiskLimits)
    execution: ExecutionSettings = field(default_factory=ExecutionSettings)
    financing: FinancingSettings = field(default_factory=FinancingSettings)

    def __post_init__(self) -> None:
        if self.environment.lower() != "practice":
            raise LiveEndpointForbiddenError(
                f"Only environment='practice' is permitted; got {self.environment!r}."
            )
        if self.transport not in ("fixture", "http"):
            raise ConfigurationError(f"Unsupported transport {self.transport!r}; use 'fixture' or 'http'.")
        validate_practice_url(self.rest_base_url, stream=False)
        validate_practice_url(self.stream_base_url, stream=True)
        if self.transport == "http" and not self.api_token.is_set():
            raise ConfigurationError(
                "OANDA_API_TOKEN must be provided via environment for 'http' practice transport."
            )

    @classmethod
    def load(
        cls,
        config_path: Optional[Path] = None,
        *,
        env: Optional[Mapping[str, str]] = None,
        base_dir: Optional[Path] = None,
    ) -> EngineConfig:
        env_map = os.environ if env is None else env
        data: dict[str, Any] = {}
        resolved_base = base_dir
        if config_path is not None:
            path = Path(config_path)
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
            if resolved_base is None:
                resolved_base = path.resolve().parent.parent
        if resolved_base is None:
            resolved_base = Path.cwd()

        environment = env_map.get("OANDA_ENV", data.get("environment", "practice"))
        transport = env_map.get("OANDA_TRANSPORT", data.get("transport", "fixture"))
        rest_base_url = env_map.get(
            "OANDA_REST_URL", data.get("rest_base_url", "https://api-fxpractice.oanda.com")
        )
        stream_base_url = env_map.get(
            "OANDA_STREAM_URL", data.get("stream_base_url", "https://stream-fxpractice.oanda.com")
        )
        account_id = env_map.get(
            "OANDA_ACCOUNT_ID", data.get("account_id", "101-004-0000000-001")
        )
        home_currency = str(data.get("home_currency", "GBP")).upper()
        account_mode = AccountMode(str(data.get("account_mode", "netting")).lower())
        raw_fixtures = data.get("fixtures_dir", "fixtures")
        fixtures_path = Path(raw_fixtures)
        if not fixtures_path.is_absolute():
            fixtures_path = (resolved_base / fixtures_path).resolve()

        token = SecretToken(env_map.get("OANDA_API_TOKEN", ""))
        return cls(
            config_version=str(data.get("config_version", "1.0.0")),
            environment=str(environment),
            transport=str(transport),
            rest_base_url=str(rest_base_url),
            stream_base_url=str(stream_base_url),
            account_id=str(account_id),
            home_currency=home_currency,
            account_mode=account_mode,
            fixtures_dir=fixtures_path,
            api_token=token,
            risk_limits=RiskLimits.from_dict(data.get("risk_limits", {})),
            execution=ExecutionSettings.from_dict(data.get("execution", {})),
            financing=FinancingSettings.from_dict(data.get("financing", {})),
        )

    def safe_summary(self) -> dict[str, Any]:
        """Return a log-safe dictionary with secrets omitted/redacted."""
        return {
            "config_version": self.config_version,
            "environment": self.environment,
            "transport": self.transport,
            "rest_base_url": self.rest_base_url,
            "stream_base_url": self.stream_base_url,
            "account_id": self.account_id,
            "home_currency": self.home_currency,
            "account_mode": self.account_mode.value,
            "api_token_configured": self.api_token.is_set(),
        }
