"""Configuration loading and strongly typed engine settings."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
import json
from pathlib import Path
from typing import Dict, List, Optional


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "configs" / "default.json"


@dataclass(frozen=True)
class RoundingConfig:
    money_dp: int = 2
    price_per_100_dp: int = 6
    accrued_per_100_dp: int = 6
    yield_dp: int = 8
    rounding_mode: str = "ROUND_HALF_UP"


@dataclass(frozen=True)
class NumericalTolerances:
    ytm_solver_tol: float = 1e-12
    price_roundtrip_tol: float = 1e-6
    accrued_tol: float = 1e-6
    dv01_fd_rel_tol: float = 5e-4
    dv01_bump_bps: float = 0.5
    key_rate_bump_bps: float = 1.0
    bootstrap_tol: float = 1e-11
    quantlib_price_tol: float = 1e-5
    quantlib_yield_tol: float = 1e-7


@dataclass(frozen=True)
class ControlsConfig:
    max_market_data_age_hours: float = 72.0
    allow_index_linked_gilts: bool = False
    portfolio_max_dv01_gbp: Decimal = Decimal("25000.00")
    portfolio_max_25bp_loss_gbp: Decimal = Decimal("650000.00")
    max_single_gilt_weight: float = 0.60


@dataclass(frozen=True)
class CurveConfig:
    default_interpolation: str = "cubic_spline_zero"
    key_rate_pillars_years: tuple = (2.0, 5.0, 10.0, 20.0, 30.0)


@dataclass(frozen=True)
class EngineConfig:
    config_version: str = "1.0.0"
    mode: str = "offline_simulation"
    currency: str = "GBP"
    timezone: str = "UTC"
    settlement_lag_business_days: int = 1
    ex_dividend_business_days: int = 7
    default_day_count: str = "ACT/ACT_ICMA"
    default_compounding_frequency: int = 2
    price_quote_basis: Decimal = Decimal("100.00")
    rounding: RoundingConfig = field(default_factory=RoundingConfig)
    numerical_tolerances: NumericalTolerances = field(default_factory=NumericalTolerances)
    controls: ControlsConfig = field(default_factory=ControlsConfig)
    curve: CurveConfig = field(default_factory=CurveConfig)
    fixtures: Dict[str, str] = field(default_factory=dict)
    base_dir: Path = PROJECT_ROOT

    def resolve_fixture(self, key: str) -> Path:
        rel = self.fixtures[key]
        path = Path(rel)
        return path if path.is_absolute() else (self.base_dir / path)


def load_config(path: Optional[Path] = None) -> EngineConfig:
    """Load engine configuration from a JSON file."""
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    with cfg_path.open("r", encoding="utf-8") as f:
        raw = json.load(f)

    base_dir = cfg_path.resolve().parents[1] if cfg_path.parent.name == "configs" else PROJECT_ROOT

    r_raw = raw.get("rounding", {})
    t_raw = raw.get("numerical_tolerances", {})
    c_raw = raw.get("controls", {})
    cv_raw = raw.get("curve", {})

    return EngineConfig(
        config_version=raw.get("config_version", "1.0.0"),
        mode=raw.get("mode", "offline_simulation"),
        currency=raw.get("currency", "GBP"),
        timezone=raw.get("timezone", "UTC"),
        settlement_lag_business_days=int(raw.get("settlement_lag_business_days", 1)),
        ex_dividend_business_days=int(raw.get("ex_dividend_business_days", 7)),
        default_day_count=raw.get("default_day_count", "ACT/ACT_ICMA"),
        default_compounding_frequency=int(raw.get("default_compounding_frequency", 2)),
        price_quote_basis=Decimal(str(raw.get("price_quote_basis", "100.00"))),
        rounding=RoundingConfig(
            money_dp=int(r_raw.get("money_dp", 2)),
            price_per_100_dp=int(r_raw.get("price_per_100_dp", 6)),
            accrued_per_100_dp=int(r_raw.get("accrued_per_100_dp", 6)),
            yield_dp=int(r_raw.get("yield_dp", 8)),
            rounding_mode=str(r_raw.get("rounding_mode", "ROUND_HALF_UP")),
        ),
        numerical_tolerances=NumericalTolerances(
            ytm_solver_tol=float(t_raw.get("ytm_solver_tol", 1e-12)),
            price_roundtrip_tol=float(t_raw.get("price_roundtrip_tol", 1e-6)),
            accrued_tol=float(t_raw.get("accrued_tol", 1e-6)),
            dv01_fd_rel_tol=float(t_raw.get("dv01_fd_rel_tol", 5e-4)),
            dv01_bump_bps=float(t_raw.get("dv01_bump_bps", 0.5)),
            key_rate_bump_bps=float(t_raw.get("key_rate_bump_bps", 1.0)),
            bootstrap_tol=float(t_raw.get("bootstrap_tol", 1e-11)),
            quantlib_price_tol=float(t_raw.get("quantlib_price_tol", 1e-5)),
            quantlib_yield_tol=float(t_raw.get("quantlib_yield_tol", 1e-7)),
        ),
        controls=ControlsConfig(
            max_market_data_age_hours=float(c_raw.get("max_market_data_age_hours", 72.0)),
            allow_index_linked_gilts=bool(c_raw.get("allow_index_linked_gilts", False)),
            portfolio_max_dv01_gbp=Decimal(str(c_raw.get("portfolio_max_dv01_gbp", "25000.00"))),
            portfolio_max_25bp_loss_gbp=Decimal(str(c_raw.get("portfolio_max_25bp_loss_gbp", "650000.00"))),
            max_single_gilt_weight=float(c_raw.get("max_single_gilt_weight", 0.60)),
        ),
        curve=CurveConfig(
            default_interpolation=str(cv_raw.get("default_interpolation", "cubic_spline_zero")),
            key_rate_pillars_years=tuple(float(x) for x in cv_raw.get("key_rate_pillars_years", [2.0, 5.0, 10.0, 20.0, 30.0])),
        ),
        fixtures=dict(raw.get("fixtures", {})),
        base_dir=base_dir,
    )
