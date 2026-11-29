"""Engine configuration contract with explicit accounting conventions and limits."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_EVEN
from pathlib import Path
from typing import Any, Dict, Mapping

from portfolio_engine.errors import ValidationError
from portfolio_engine.money import (
    DEFAULT_CURRENCY_SCALES,
    ROUNDING_MODES,
    normalize_currency,
    to_decimal,
)


@dataclass(frozen=True)
class EngineConfig:
    """Versioned accounting configuration for a portfolio engine instance."""

    config_version: str = "1.0.0"
    portfolio_id: str = "UK-GLOBAL-DEMO-001"
    base_currency: str = "GBP"
    cost_basis_method: str = "FIFO"
    capitalize_trade_fees: bool = False
    allow_short_positions: bool = False
    rounding_mode: str = "ROUND_HALF_EVEN"
    internal_scale: int = 10
    reconciliation_tolerance_gbp: Decimal = Decimal("0.02")
    max_fx_staleness_hours: int = 72
    max_price_staleness_hours: int = 72
    currency_scales: Mapping[str, int] = field(
        default_factory=lambda: dict(DEFAULT_CURRENCY_SCALES)
    )
    mode: str = "offline_simulation"

    def __post_init__(self) -> None:
        base_ccy = normalize_currency(self.base_currency)
        object.__setattr__(self, "base_currency", base_ccy)

        method = self.cost_basis_method.upper()
        if method not in ("FIFO", "AVERAGE_COST"):
            raise ValidationError(
                f"cost_basis_method must be FIFO or AVERAGE_COST, got {self.cost_basis_method!r}"
            )
        object.__setattr__(self, "cost_basis_method", method)

        if self.rounding_mode not in ROUNDING_MODES:
            raise ValidationError(f"Unsupported rounding_mode: {self.rounding_mode!r}")

        if self.internal_scale < 4 or self.internal_scale > 18:
            raise ValidationError("internal_scale must be between 4 and 18")

        tol = to_decimal(self.reconciliation_tolerance_gbp, "reconciliation_tolerance_gbp")
        if tol < Decimal("0"):
            raise ValidationError("reconciliation_tolerance_gbp must be non-negative")
        object.__setattr__(self, "reconciliation_tolerance_gbp", tol)

        if self.max_fx_staleness_hours <= 0 or self.max_price_staleness_hours <= 0:
            raise ValidationError("Staleness limits must be strictly positive hours")

        normalized_scales: Dict[str, int] = dict(DEFAULT_CURRENCY_SCALES)
        for ccy, scale in self.currency_scales.items():
            if not isinstance(scale, int) or scale < 0 or scale > 8:
                raise ValidationError(f"Invalid scale {scale!r} for currency {ccy!r}")
            normalized_scales[normalize_currency(ccy)] = scale
        object.__setattr__(self, "currency_scales", normalized_scales)

    @property
    def decimal_rounding(self) -> str:
        """Return the decimal module rounding constant string."""
        return ROUNDING_MODES.get(self.rounding_mode, ROUND_HALF_EVEN)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EngineConfig":
        """Build an EngineConfig from a parsed JSON mapping."""
        return cls(
            config_version=str(data.get("config_version", "1.0.0")),
            portfolio_id=str(data.get("portfolio_id", "UK-GLOBAL-DEMO-001")),
            base_currency=str(data.get("base_currency", "GBP")),
            cost_basis_method=str(data.get("cost_basis_method", "FIFO")),
            capitalize_trade_fees=bool(data.get("capitalize_trade_fees", False)),
            allow_short_positions=bool(data.get("allow_short_positions", False)),
            rounding_mode=str(data.get("rounding_mode", "ROUND_HALF_EVEN")),
            internal_scale=int(data.get("internal_scale", 10)),
            reconciliation_tolerance_gbp=to_decimal(
                data.get("reconciliation_tolerance_gbp", "0.02"),
                "reconciliation_tolerance_gbp",
            ),
            max_fx_staleness_hours=int(data.get("max_fx_staleness_hours", 72)),
            max_price_staleness_hours=int(data.get("max_price_staleness_hours", 72)),
            currency_scales=dict(data.get("currency_scales", DEFAULT_CURRENCY_SCALES)),
            mode=str(data.get("mode", "offline_simulation")),
        )

    @classmethod
    def from_json_file(cls, path: Path) -> "EngineConfig":
        """Load configuration from a JSON file."""
        with Path(path).open("r", encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))

    def to_dict(self) -> Dict[str, Any]:
        """Serialize configuration for audit metadata."""
        return {
            "config_version": self.config_version,
            "portfolio_id": self.portfolio_id,
            "base_currency": self.base_currency,
            "cost_basis_method": self.cost_basis_method,
            "capitalize_trade_fees": self.capitalize_trade_fees,
            "allow_short_positions": self.allow_short_positions,
            "rounding_mode": self.rounding_mode,
            "internal_scale": self.internal_scale,
            "reconciliation_tolerance_gbp": str(self.reconciliation_tolerance_gbp),
            "max_fx_staleness_hours": self.max_fx_staleness_hours,
            "max_price_staleness_hours": self.max_price_staleness_hours,
            "currency_scales": dict(self.currency_scales),
            "mode": self.mode,
        }
