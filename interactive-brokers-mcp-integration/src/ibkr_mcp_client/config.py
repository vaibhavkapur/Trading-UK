"""Typed configuration loader with immutable tool allowlists and safety invariants."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Mapping, Optional, Tuple


class ConfigurationError(ValueError):
    """Raised when configuration violates safety or structural invariants."""


@dataclass(frozen=True)
class ToolAllowlistRule:
    """Explicit contract for an allowlisted read-only MCP tool."""

    name: str
    schema_version: str
    read_only: bool
    required_arguments: Tuple[str, ...]
    allowed_arguments: Tuple[str, ...]
    required_response_fields: Tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.read_only:
            raise ConfigurationError(
                f"Tool '{self.name}' is not read_only=true; write/execution tools are forbidden."
            )
        lowered = self.name.lower()
        for banned in ("order", "execute", "trade", "place", "cancel", "withdraw", "transfer"):
            if banned in lowered:
                raise ConfigurationError(
                    f"Tool '{self.name}' matches forbidden execution keyword '{banned}'."
                )
        if not set(self.required_arguments).issubset(set(self.allowed_arguments)):
            raise ConfigurationError(
                f"Tool '{self.name}' has required_arguments not in allowed_arguments."
            )


@dataclass(frozen=True)
class TransportConfig:
    endpoint_url: Optional[str]
    timeout_seconds: float
    allow_insecure_localhost: bool
    require_tls: bool


@dataclass(frozen=True)
class AuthConfig:
    required_scopes: Tuple[str, ...]
    forbidden_scopes: Tuple[str, ...]
    token_env_var: str
    session_ttl_seconds: int
    require_user_mediated_consent: bool


@dataclass(frozen=True)
class RiskPolicyConfig:
    max_single_name_weight: Decimal
    max_sector_weight: Decimal
    min_cash_weight: Decimal
    max_hhi: Decimal
    max_data_age_seconds: int
    max_single_order_notional_gbp: Decimal
    max_total_turnover_weight: Decimal
    paper_only: bool
    allow_live_orders: bool
    allow_model_approval: bool
    diversifier_symbol: str
    allowed_currencies: Tuple[str, ...]
    allowed_rebalance_symbols: Tuple[str, ...]

    def __post_init__(self) -> None:
        if not self.paper_only or self.allow_live_orders:
            raise ConfigurationError(
                "Live order execution is strictly prohibited; paper_only must be true and allow_live_orders must be false."
            )
        if self.allow_model_approval:
            raise ConfigurationError(
                "Model-controlled approval is prohibited; allow_model_approval must be false."
            )
        if self.max_data_age_seconds <= 0:
            raise ConfigurationError("max_data_age_seconds must be positive.")


@dataclass(frozen=True)
class FixtureConfig:
    portfolio_path: Path
    market_snapshots_path: Path
    research_path: Path


@dataclass(frozen=True)
class AppConfig:
    config_version: str
    mode: str
    base_currency: str
    timezone: str
    clock_override_utc: Optional[str]
    transport: TransportConfig
    auth: AuthConfig
    allowlisted_tools: Mapping[str, ToolAllowlistRule]
    risk_policy: RiskPolicyConfig
    fixtures: Optional[FixtureConfig]

    def __post_init__(self) -> None:
        if self.mode not in ("offline_mock", "official_readonly"):
            raise ConfigurationError(f"Unsupported mode '{self.mode}'.")
        if self.timezone != "UTC":
            raise ConfigurationError("All internal timestamp semantics must use UTC.")
        if not self.allowlisted_tools:
            raise ConfigurationError("At least one read-only tool must be allowlisted.")


def _parse_decimal(raw: Any, field_name: str) -> Decimal:
    try:
        return Decimal(str(raw))
    except Exception as exc:
        raise ConfigurationError(f"Invalid decimal for {field_name}: {raw!r}") from exc


def load_config(path: Path) -> AppConfig:
    """Load and validate an AppConfig from JSON, resolving relative fixture paths from repo root."""
    resolved = path.resolve()
    raw = json.loads(resolved.read_text(encoding="utf-8"))
    project_root = resolved.parent.parent

    transport_raw = raw.get("transport", {})
    transport = TransportConfig(
        endpoint_url=transport_raw.get("endpoint_url"),
        timeout_seconds=float(transport_raw.get("timeout_seconds", 10.0)),
        allow_insecure_localhost=bool(transport_raw.get("allow_insecure_localhost", False)),
        require_tls=bool(transport_raw.get("require_tls", True)),
    )

    auth_raw = raw.get("auth", {})
    auth = AuthConfig(
        required_scopes=tuple(auth_raw.get("required_scopes", ())),
        forbidden_scopes=tuple(auth_raw.get("forbidden_scopes", ())),
        token_env_var=str(auth_raw.get("token_env_var", "IBKR_MCP_ACCESS_TOKEN")),
        session_ttl_seconds=int(auth_raw.get("session_ttl_seconds", 900)),
        require_user_mediated_consent=bool(auth_raw.get("require_user_mediated_consent", True)),
    )

    allowlisted: dict[str, ToolAllowlistRule] = {}
    for tool_name, spec in raw.get("allowlisted_tools", {}).items():
        allowlisted[tool_name] = ToolAllowlistRule(
            name=tool_name,
            schema_version=str(spec["schema_version"]),
            read_only=bool(spec.get("read_only", False)),
            required_arguments=tuple(spec.get("required_arguments", ())),
            allowed_arguments=tuple(spec.get("allowed_arguments", ())),
            required_response_fields=tuple(spec.get("required_response_fields", ())),
        )

    rp = raw.get("risk_policy", {})
    risk_policy = RiskPolicyConfig(
        max_single_name_weight=_parse_decimal(rp["max_single_name_weight"], "max_single_name_weight"),
        max_sector_weight=_parse_decimal(rp["max_sector_weight"], "max_sector_weight"),
        min_cash_weight=_parse_decimal(rp["min_cash_weight"], "min_cash_weight"),
        max_hhi=_parse_decimal(rp["max_hhi"], "max_hhi"),
        max_data_age_seconds=int(rp["max_data_age_seconds"]),
        max_single_order_notional_gbp=_parse_decimal(
            rp["max_single_order_notional_gbp"], "max_single_order_notional_gbp"
        ),
        max_total_turnover_weight=_parse_decimal(
            rp["max_total_turnover_weight"], "max_total_turnover_weight"
        ),
        paper_only=bool(rp.get("paper_only", True)),
        allow_live_orders=bool(rp.get("allow_live_orders", False)),
        allow_model_approval=bool(rp.get("allow_model_approval", False)),
        diversifier_symbol=str(rp.get("diversifier_symbol", "VWRL.L")),
        allowed_currencies=tuple(rp.get("allowed_currencies", ("GBP",))),
        allowed_rebalance_symbols=tuple(rp.get("allowed_rebalance_symbols", ())),
    )

    fixtures_raw = raw.get("fixtures")
    fixtures: Optional[FixtureConfig] = None
    if fixtures_raw is not None:
        fixtures = FixtureConfig(
            portfolio_path=(project_root / fixtures_raw["portfolio_path"]).resolve(),
            market_snapshots_path=(project_root / fixtures_raw["market_snapshots_path"]).resolve(),
            research_path=(project_root / fixtures_raw["research_path"]).resolve(),
        )

    return AppConfig(
        config_version=str(raw["config_version"]),
        mode=str(raw["mode"]),
        base_currency=str(raw["base_currency"]),
        timezone=str(raw.get("timezone", "UTC")),
        clock_override_utc=raw.get("clock_override_utc"),
        transport=transport,
        auth=auth,
        allowlisted_tools=allowlisted,
        risk_policy=risk_policy,
        fixtures=fixtures,
    )
