"""Configuration contract, rounding policy, and deterministic fingerprinting."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP
import hashlib
import json
from pathlib import Path
from typing import Any, Dict, Mapping, Tuple

SUPPORTED_ROUNDING_MODES: Mapping[str, str] = {
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_HALF_UP": ROUND_HALF_UP,
}


@dataclass(frozen=True)
class MinorCurrencyScale:
    """Conversion rule from a minor quoting currency (e.g. GBX) to major currency (GBP)."""

    major_currency: str
    divisor: Decimal


@dataclass(frozen=True)
class TCAConfig:
    """Immutable configuration controlling TCA semantics, tolerances, and data-quality gates."""

    config_version: str = "1.0.0"
    environment: str = "offline_simulation"
    reporting_currency: str = "GBP"
    rounding_mode: str = "ROUND_HALF_EVEN"
    bps_precision: int = 4
    money_precision: int = 6
    price_precision: int = 6
    max_quote_age_seconds: int = 60
    max_fx_age_seconds: int = 3600
    min_vwap_trades: int = 3
    min_twap_quotes: int = 2
    min_bucket_sample_size: int = 3
    markout_horizons_seconds: Tuple[int, ...] = (60, 300)
    small_max_pct_adv: Decimal = Decimal("0.01")
    medium_max_pct_adv: Decimal = Decimal("0.05")
    wide_spread_bps: Decimal = Decimal("12.0")
    volatile_realized_vol_bps: Decimal = Decimal("25.0")
    illiquid_min_top_book_notional_gbp: Decimal = Decimal("25000")
    allow_overfill: bool = False
    overfill_tolerance_qty: Decimal = Decimal("0")
    deduplicate_child_fills: bool = True
    reject_duplicate_parent_fee_overlap: bool = True
    bps_abs_tolerance: Decimal = Decimal("0.0005")
    money_abs_tolerance: Decimal = Decimal("0.0001")
    minor_currency_scales: Dict[str, MinorCurrencyScale] = field(
        default_factory=lambda: {
            "GBX": MinorCurrencyScale(major_currency="GBP", divisor=Decimal("100")),
            "GBp": MinorCurrencyScale(major_currency="GBP", divisor=Decimal("100")),
        }
    )

    def __post_init__(self) -> None:
        if self.rounding_mode not in SUPPORTED_ROUNDING_MODES:
            raise ValueError(f"Unsupported rounding_mode: {self.rounding_mode}")
        if self.max_quote_age_seconds < 0:
            raise ValueError("max_quote_age_seconds must be non-negative")
        if self.max_fx_age_seconds < 0:
            raise ValueError("max_fx_age_seconds must be non-negative")
        if self.min_vwap_trades < 1 or self.min_twap_quotes < 1:
            raise ValueError("min_vwap_trades and min_twap_quotes must be >= 1")
        if self.min_bucket_sample_size < 1:
            raise ValueError("min_bucket_sample_size must be >= 1")
        if self.small_max_pct_adv <= Decimal("0") or self.medium_max_pct_adv <= self.small_max_pct_adv:
            raise ValueError("ADV bucket thresholds must be strictly increasing and positive")

    @property
    def decimal_rounding(self) -> str:
        return SUPPORTED_ROUNDING_MODES[self.rounding_mode]

    def quantize_bps(self, value: Decimal) -> Decimal:
        quantum = Decimal("1").scaleb(-self.bps_precision)
        return value.quantize(quantum, rounding=self.decimal_rounding)

    def quantize_money(self, value: Decimal) -> Decimal:
        quantum = Decimal("1").scaleb(-self.money_precision)
        return value.quantize(quantum, rounding=self.decimal_rounding)

    def quantize_price(self, value: Decimal) -> Decimal:
        quantum = Decimal("1").scaleb(-self.price_precision)
        return value.quantize(quantum, rounding=self.decimal_rounding)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "config_version": self.config_version,
            "environment": self.environment,
            "reporting_currency": self.reporting_currency,
            "rounding_mode": self.rounding_mode,
            "bps_precision": self.bps_precision,
            "money_precision": self.money_precision,
            "price_precision": self.price_precision,
            "max_quote_age_seconds": self.max_quote_age_seconds,
            "max_fx_age_seconds": self.max_fx_age_seconds,
            "min_vwap_trades": self.min_vwap_trades,
            "min_twap_quotes": self.min_twap_quotes,
            "min_bucket_sample_size": self.min_bucket_sample_size,
            "markout_horizons_seconds": list(self.markout_horizons_seconds),
            "order_size_adv_buckets": {
                "small_max_pct_adv": str(self.small_max_pct_adv),
                "medium_max_pct_adv": str(self.medium_max_pct_adv),
            },
            "market_regime_thresholds": {
                "wide_spread_bps": str(self.wide_spread_bps),
                "volatile_realized_vol_bps": str(self.volatile_realized_vol_bps),
                "illiquid_min_top_book_notional_gbp": str(self.illiquid_min_top_book_notional_gbp),
            },
            "reconciliation": {
                "allow_overfill": self.allow_overfill,
                "overfill_tolerance_qty": str(self.overfill_tolerance_qty),
                "deduplicate_child_fills": self.deduplicate_child_fills,
                "reject_duplicate_parent_fee_overlap": self.reject_duplicate_parent_fee_overlap,
            },
            "statistical_tolerances": {
                "bps_abs_tolerance": str(self.bps_abs_tolerance),
                "money_abs_tolerance": str(self.money_abs_tolerance),
            },
            "minor_currency_scales": {
                code: {
                    "major_currency": rule.major_currency,
                    "divisor": str(rule.divisor),
                }
                for code, rule in sorted(self.minor_currency_scales.items())
            },
        }

    def fingerprint(self) -> str:
        payload = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(payload).hexdigest()[:16]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "TCAConfig":
        adv = data.get("order_size_adv_buckets", {})
        regime = data.get("market_regime_thresholds", {})
        recon = data.get("reconciliation", {})
        tol = data.get("statistical_tolerances", {})
        minor_raw = data.get("minor_currency_scales", {})
        minor_scales = (
            {
                code: MinorCurrencyScale(
                    major_currency=str(spec["major_currency"]).upper(),
                    divisor=Decimal(str(spec["divisor"])),
                )
                for code, spec in minor_raw.items()
            }
            if minor_raw
            else {
                "GBX": MinorCurrencyScale(major_currency="GBP", divisor=Decimal("100")),
                "GBp": MinorCurrencyScale(major_currency="GBP", divisor=Decimal("100")),
            }
        )
        return cls(
            config_version=str(data.get("config_version", "1.0.0")),
            environment=str(data.get("environment", "offline_simulation")),
            reporting_currency=str(data.get("reporting_currency", "GBP")).upper(),
            rounding_mode=str(data.get("rounding_mode", "ROUND_HALF_EVEN")),
            bps_precision=int(data.get("bps_precision", 4)),
            money_precision=int(data.get("money_precision", 6)),
            price_precision=int(data.get("price_precision", 6)),
            max_quote_age_seconds=int(data.get("max_quote_age_seconds", 60)),
            max_fx_age_seconds=int(data.get("max_fx_age_seconds", 3600)),
            min_vwap_trades=int(data.get("min_vwap_trades", 3)),
            min_twap_quotes=int(data.get("min_twap_quotes", 2)),
            min_bucket_sample_size=int(data.get("min_bucket_sample_size", 3)),
            markout_horizons_seconds=tuple(int(x) for x in data.get("markout_horizons_seconds", [60, 300])),
            small_max_pct_adv=Decimal(str(adv.get("small_max_pct_adv", "0.01"))),
            medium_max_pct_adv=Decimal(str(adv.get("medium_max_pct_adv", "0.05"))),
            wide_spread_bps=Decimal(str(regime.get("wide_spread_bps", "12.0"))),
            volatile_realized_vol_bps=Decimal(str(regime.get("volatile_realized_vol_bps", "25.0"))),
            illiquid_min_top_book_notional_gbp=Decimal(str(regime.get("illiquid_min_top_book_notional_gbp", "25000"))),
            allow_overfill=bool(recon.get("allow_overfill", False)),
            overfill_tolerance_qty=Decimal(str(recon.get("overfill_tolerance_qty", "0"))),
            deduplicate_child_fills=bool(recon.get("deduplicate_child_fills", True)),
            reject_duplicate_parent_fee_overlap=bool(recon.get("reject_duplicate_parent_fee_overlap", True)),
            bps_abs_tolerance=Decimal(str(tol.get("bps_abs_tolerance", "0.0005"))),
            money_abs_tolerance=Decimal(str(tol.get("money_abs_tolerance", "0.0001"))),
            minor_currency_scales=minor_scales,
        )

    @classmethod
    def from_json_file(cls, path: Path) -> "TCAConfig":
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(raw)
