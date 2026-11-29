"""Configuration loader, validation, and deterministic version hashing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Tuple

from .models import LimitRule


@dataclass(frozen=True)
class DataQualityConfig:
    max_price_age_minutes: int
    max_fx_age_minutes: int
    min_return_observations: int
    block_report_on_missing_data: bool
    block_report_on_stale_data: bool


@dataclass(frozen=True)
class VarConfig:
    confidence_levels: Tuple[float, ...]
    horizon_days: int
    annualization_days: int
    ewma_lambda: float
    parametric_method: str
    historical_quantile_method: str
    numerical_tolerance: float


@dataclass(frozen=True)
class LiquidityConfig:
    max_adv_participation_rate: float
    stress_haircut_bps_per_dtl: float
    buckets_days: Tuple[int, ...]


@dataclass(frozen=True)
class BacktestConfig:
    confidence_level: float
    rolling_window_days: int
    kupiec_significance_level: float


@dataclass(frozen=True)
class RiskConfig:
    config_version: str
    config_hash: str
    fund_id: str
    fund_name: str
    base_currency: str
    valuation_timezone: str
    money_decimal_places: int
    rounding_mode: str
    data_quality: DataQualityConfig
    var_settings: VarConfig
    liquidity: LiquidityConfig
    backtest: BacktestConfig
    limits: Tuple[LimitRule, ...]


def load_config(path: Path) -> RiskConfig:
    """Load and validate a risk configuration JSON file."""
    raw_bytes = path.read_bytes()
    config_hash = hashlib.sha256(raw_bytes).hexdigest()[:16]
    data: Dict[str, Any] = json.loads(raw_bytes.decode("utf-8"))
    return parse_config_dict(data, config_hash=config_hash)


def parse_config_dict(data: Dict[str, Any], config_hash: str = "") -> RiskConfig:
    """Parse and validate a configuration dictionary."""
    if not config_hash:
        canonical = json.dumps(data, sort_keys=True).encode("utf-8")
        config_hash = hashlib.sha256(canonical).hexdigest()[:16]

    dq_raw = data["data_quality"]
    dq = DataQualityConfig(
        max_price_age_minutes=int(dq_raw["max_price_age_minutes"]),
        max_fx_age_minutes=int(dq_raw["max_fx_age_minutes"]),
        min_return_observations=int(dq_raw["min_return_observations"]),
        block_report_on_missing_data=bool(dq_raw["block_report_on_missing_data"]),
        block_report_on_stale_data=bool(dq_raw["block_report_on_stale_data"]),
    )

    var_raw = data["var_settings"]
    conf_levels = tuple(float(c) for c in var_raw["confidence_levels"])
    if not conf_levels or any(not (0.5 < c < 1.0) for c in conf_levels):
        raise ValueError("confidence_levels must contain values strictly between 0.5 and 1.0")
    horizon_days = int(var_raw["horizon_days"])
    if horizon_days < 1:
        raise ValueError("horizon_days must be >= 1")

    var_cfg = VarConfig(
        confidence_levels=conf_levels,
        horizon_days=horizon_days,
        annualization_days=int(var_raw["annualization_days"]),
        ewma_lambda=float(var_raw["ewma_lambda"]),
        parametric_method=str(var_raw["parametric_method"]),
        historical_quantile_method=str(var_raw["historical_quantile_method"]),
        numerical_tolerance=float(var_raw["numerical_tolerance"]),
    )

    liq_raw = data["liquidity"]
    liq_cfg = LiquidityConfig(
        max_adv_participation_rate=float(liq_raw["max_adv_participation_rate"]),
        stress_haircut_bps_per_dtl=float(liq_raw["stress_haircut_bps_per_dtl"]),
        buckets_days=tuple(sorted(int(d) for d in liq_raw["buckets_days"])),
    )
    if not (0.0 < liq_cfg.max_adv_participation_rate <= 1.0):
        raise ValueError("max_adv_participation_rate must be in (0, 1]")

    bt_raw = data["backtest"]
    bt_cfg = BacktestConfig(
        confidence_level=float(bt_raw["confidence_level"]),
        rolling_window_days=int(bt_raw["rolling_window_days"]),
        kupiec_significance_level=float(bt_raw["kupiec_significance_level"]),
    )

    limits = []
    for item in data["limits"]:
        soft = float(item["soft_threshold"])
        hard = float(item["hard_threshold"])
        if soft > hard:
            raise ValueError(f"Limit {item['limit_id']} soft_threshold exceeds hard_threshold")
        limits.append(
            LimitRule(
                limit_id=str(item["limit_id"]),
                name=str(item["name"]),
                metric=str(item["metric"]),
                unit=str(item["unit"]),
                soft_threshold=soft,
                hard_threshold=hard,
                escalation_owner=str(item["escalation_owner"]),
                sla_minutes=int(item["sla_minutes"]),
            )
        )

    return RiskConfig(
        config_version=str(data["config_version"]),
        config_hash=config_hash,
        fund_id=str(data["fund_id"]),
        fund_name=str(data["fund_name"]),
        base_currency=str(data["base_currency"]).upper(),
        valuation_timezone=str(data["valuation_timezone"]),
        money_decimal_places=int(data.get("money_decimal_places", 2)),
        rounding_mode=str(data.get("rounding_mode", "ROUND_HALF_EVEN")),
        data_quality=dq,
        var_settings=var_cfg,
        liquidity=liq_cfg,
        backtest=bt_cfg,
        limits=tuple(limits),
    )
