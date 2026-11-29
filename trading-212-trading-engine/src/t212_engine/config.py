"""Typed configuration loading with demo-only safety guardrails."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Dict, Mapping, Optional

from t212_engine.domain import to_decimal
from t212_engine.errors import ValidationError
from t212_engine.security import validate_demo_base_url


@dataclass(frozen=True)
class RiskLimits:
    max_order_notional_gbp: Decimal = Decimal("5000.00")
    max_position_notional_gbp: Decimal = Decimal("15000.00")
    min_free_cash_buffer_gbp: Decimal = Decimal("50.00")
    allow_extended_hours: bool = False


@dataclass(frozen=True)
class PollingConfig:
    cash_interval_seconds: float = 2.0
    portfolio_interval_seconds: float = 5.0
    orders_interval_seconds: float = 5.0
    max_consecutive_errors: int = 3
    error_backoff_base_seconds: float = 1.0
    error_backoff_max_seconds: float = 30.0


@dataclass(frozen=True)
class EngineConfig:
    config_version: str = "2026.11.0-offline"
    mode: str = "offline"
    base_url: str = "https://demo.trading212.com"
    fixtures_dir: Path = Path("fixtures")
    database_path: str = ":memory:"
    http_timeout_seconds: float = 10.0
    max_rate_limit_retries: int = 3
    max_retry_wait_seconds: float = 60.0
    max_quote_age_seconds: int = 60
    instrument_cache_ttl_seconds: int = 3600
    reconciliation_tolerance_gbp: Decimal = Decimal("0.02")
    risk_limits: RiskLimits = field(default_factory=RiskLimits)
    fx_rates_to_gbp: Dict[str, Decimal] = field(
        default_factory=lambda: {
            "GBP": Decimal("1.000000"),
            "GBX": Decimal("0.010000"),
            "USD": Decimal("0.785000"),
            "EUR": Decimal("0.855000"),
        }
    )
    polling: PollingConfig = field(default_factory=PollingConfig)

    def __post_init__(self) -> None:
        normalized_mode = self.mode.strip().lower()
        if normalized_mode not in {"offline", "demo"}:
            raise ValidationError(
                f"Unsupported mode {self.mode!r}. Only 'offline' and 'demo' are permitted."
            )
        object.__setattr__(self, "mode", normalized_mode)
        object.__setattr__(self, "base_url", validate_demo_base_url(self.base_url))
        if self.max_rate_limit_retries < 0 or self.max_rate_limit_retries > 10:
            raise ValidationError("max_rate_limit_retries must be bounded between 0 and 10.")
        if self.max_retry_wait_seconds <= 0:
            raise ValidationError("max_retry_wait_seconds must be positive.")

    @classmethod
    def from_file(
        cls,
        path: Path,
        *,
        env: Optional[Mapping[str, str]] = None,
    ) -> "EngineConfig":
        raw = json.loads(path.read_text(encoding="utf-8"))
        base_dir = path.parent.parent if path.parent.name == "configs" else path.parent
        fixtures_raw = Path(raw.get("fixtures_dir", "fixtures"))
        fixtures_dir = fixtures_raw if fixtures_raw.is_absolute() else (base_dir / fixtures_raw).resolve()

        source_env = env if env is not None else os.environ
        mode = source_env.get("T212_MODE", raw.get("mode", "offline"))
        base_url = source_env.get("T212_BASE_URL", raw.get("base_url", "https://demo.trading212.com"))
        db_path = source_env.get("T212_DB_PATH") or raw.get("database_path", ":memory:")

        risk_raw = raw.get("risk_limits", {})
        risk = RiskLimits(
            max_order_notional_gbp=to_decimal(
                risk_raw.get("max_order_notional_gbp", "5000.00"),
                field_name="max_order_notional_gbp",
            ),
            max_position_notional_gbp=to_decimal(
                risk_raw.get("max_position_notional_gbp", "15000.00"),
                field_name="max_position_notional_gbp",
            ),
            min_free_cash_buffer_gbp=to_decimal(
                risk_raw.get("min_free_cash_buffer_gbp", "50.00"),
                field_name="min_free_cash_buffer_gbp",
            ),
            allow_extended_hours=bool(risk_raw.get("allow_extended_hours", False)),
        )

        poll_raw = raw.get("polling", {})
        polling = PollingConfig(
            cash_interval_seconds=float(poll_raw.get("cash_interval_seconds", 2.0)),
            portfolio_interval_seconds=float(poll_raw.get("portfolio_interval_seconds", 5.0)),
            orders_interval_seconds=float(poll_raw.get("orders_interval_seconds", 5.0)),
            max_consecutive_errors=int(poll_raw.get("max_consecutive_errors", 3)),
            error_backoff_base_seconds=float(poll_raw.get("error_backoff_base_seconds", 1.0)),
            error_backoff_max_seconds=float(poll_raw.get("error_backoff_max_seconds", 30.0)),
        )

        fx_raw = raw.get("fx_rates_to_gbp", {"GBP": "1", "GBX": "0.01", "USD": "0.785", "EUR": "0.855"})
        fx_rates = {
            str(k).upper(): to_decimal(v, field_name=f"fx_rates_to_gbp.{k}")
            for k, v in fx_raw.items()
        }

        return cls(
            config_version=str(raw.get("config_version", "2026.11.0-offline")),
            mode=mode,
            base_url=base_url,
            fixtures_dir=fixtures_dir,
            database_path=str(db_path),
            http_timeout_seconds=float(raw.get("http_timeout_seconds", 10.0)),
            max_rate_limit_retries=int(raw.get("max_rate_limit_retries", 3)),
            max_retry_wait_seconds=float(raw.get("max_retry_wait_seconds", 60.0)),
            max_quote_age_seconds=int(raw.get("max_quote_age_seconds", 60)),
            instrument_cache_ttl_seconds=int(raw.get("instrument_cache_ttl_seconds", 3600)),
            reconciliation_tolerance_gbp=to_decimal(
                raw.get("reconciliation_tolerance_gbp", "0.02"),
                field_name="reconciliation_tolerance_gbp",
            ),
            risk_limits=risk,
            fx_rates_to_gbp=fx_rates,
            polling=polling,
        )
