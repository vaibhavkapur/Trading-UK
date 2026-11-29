"""Configuration loading with environment overrides and zero secret storage."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Dict, Optional, Tuple


DEFAULT_CONFIG_PATH = Path(__file__).resolve().parents[2] / "configs" / "default.json"


@dataclass(frozen=True)
class MoneyRoundingConfig:
    currency_decimals: Dict[str, int] = field(
        default_factory=lambda: {"GBP": 2, "EUR": 2, "USD": 2, "GBX": 2}
    )
    unit_price_decimals: int = 6
    rounding_mode: str = "ROUND_HALF_EVEN"


@dataclass(frozen=True)
class NumericalTolerances:
    price_abs_tol: float = 1e-9
    parity_abs_tol: float = 1e-8
    iv_price_tol: float = 1e-10
    iv_vol_tol: float = 1e-10
    iv_max_iterations: int = 100
    iv_min_vol: float = 1e-6
    iv_max_vol: float = 5.0
    fd_delta_rel_tol: float = 1e-4
    fd_gamma_rel_tol: float = 1e-3
    fd_vega_rel_tol: float = 1e-4
    fd_theta_rel_tol: float = 1e-3
    fd_rho_rel_tol: float = 1e-4
    arbitrage_tol: float = 1e-8
    quantlib_price_abs_tol: float = 1e-6
    quantlib_greek_abs_tol: float = 1e-5


@dataclass(frozen=True)
class DataControlsConfig:
    max_market_data_age_seconds: int = 86400
    enforce_stale_data_check: bool = True
    supported_exercise_styles: Tuple[str, ...] = ("EUROPEAN",)


@dataclass(frozen=True)
class PortfolioLimitsConfig:
    max_abs_net_delta_notional: Decimal = Decimal("25000000.00")
    max_abs_net_vega_per_1pct: Decimal = Decimal("250000.00")
    max_gross_notional: Decimal = Decimal("100000000.00")


@dataclass(frozen=True)
class FixturesConfig:
    option_chain: str = "fixtures/uk_eu_option_chain.json"
    vol_surface: str = "fixtures/vol_surface_ftse100.json"
    portfolio: str = "fixtures/portfolio_positions.json"
    benchmarks: str = "fixtures/quantlib_reference_benchmarks.json"


@dataclass(frozen=True)
class EngineConfig:
    config_version: str = "1.0.0"
    mode: str = "offline_simulation"
    timezone: str = "UTC"
    day_count_convention: str = "ACT/365F"
    money_rounding: MoneyRoundingConfig = field(default_factory=MoneyRoundingConfig)
    numerical_tolerances: NumericalTolerances = field(default_factory=NumericalTolerances)
    data_controls: DataControlsConfig = field(default_factory=DataControlsConfig)
    portfolio_limits: PortfolioLimitsConfig = field(default_factory=PortfolioLimitsConfig)
    fixtures: FixturesConfig = field(default_factory=FixturesConfig)
    base_dir: Path = field(default_factory=lambda: Path(__file__).resolve().parents[2])

    def resolve_fixture_path(self, key: str) -> Path:
        rel = getattr(self.fixtures, key)
        path = Path(rel)
        return path if path.is_absolute() else (self.base_dir / path)


def load_config(path: Optional[Path] = None) -> EngineConfig:
    """Load engine configuration from JSON file with safe environment overrides.

    Supported env overrides:
    - OPTIONS_ENGINE_CONFIG: path to JSON config file
    - OPTIONS_ENGINE_MODE: mode label (default: offline_simulation)
    - OPTIONS_ENGINE_MAX_DATA_AGE_SECONDS: integer stale-data threshold
    """
    env_path = os.environ.get("OPTIONS_ENGINE_CONFIG")
    cfg_path = Path(path) if path is not None else (Path(env_path) if env_path else DEFAULT_CONFIG_PATH)

    raw: Dict[str, object] = {}
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))

    mr = raw.get("money_rounding", {}) if isinstance(raw.get("money_rounding"), dict) else {}
    nt = raw.get("numerical_tolerances", {}) if isinstance(raw.get("numerical_tolerances"), dict) else {}
    dc = raw.get("data_controls", {}) if isinstance(raw.get("data_controls"), dict) else {}
    pl = raw.get("portfolio_limits", {}) if isinstance(raw.get("portfolio_limits"), dict) else {}
    fx = raw.get("fixtures", {}) if isinstance(raw.get("fixtures"), dict) else {}

    max_age = int(
        os.environ.get(
            "OPTIONS_ENGINE_MAX_DATA_AGE_SECONDS",
            str(dc.get("max_market_data_age_seconds", 86400)),
        )
    )
    mode = os.environ.get("OPTIONS_ENGINE_MODE", str(raw.get("mode", "offline_simulation")))

    return EngineConfig(
        config_version=str(raw.get("config_version", "1.0.0")),
        mode=mode,
        timezone=str(raw.get("timezone", "UTC")),
        day_count_convention=str(raw.get("day_count_convention", "ACT/365F")),
        money_rounding=MoneyRoundingConfig(
            currency_decimals=dict(
                mr.get("currency_decimals", {"GBP": 2, "EUR": 2, "USD": 2, "GBX": 2})
            ),
            unit_price_decimals=int(mr.get("unit_price_decimals", 6)),
            rounding_mode=str(mr.get("rounding_mode", "ROUND_HALF_EVEN")),
        ),
        numerical_tolerances=NumericalTolerances(
            price_abs_tol=float(nt.get("price_abs_tol", 1e-9)),
            parity_abs_tol=float(nt.get("parity_abs_tol", 1e-8)),
            iv_price_tol=float(nt.get("iv_price_tol", 1e-10)),
            iv_vol_tol=float(nt.get("iv_vol_tol", 1e-10)),
            iv_max_iterations=int(nt.get("iv_max_iterations", 100)),
            iv_min_vol=float(nt.get("iv_min_vol", 1e-6)),
            iv_max_vol=float(nt.get("iv_max_vol", 5.0)),
            fd_delta_rel_tol=float(nt.get("fd_delta_rel_tol", 1e-4)),
            fd_gamma_rel_tol=float(nt.get("fd_gamma_rel_tol", 1e-3)),
            fd_vega_rel_tol=float(nt.get("fd_vega_rel_tol", 1e-4)),
            fd_theta_rel_tol=float(nt.get("fd_theta_rel_tol", 1e-3)),
            fd_rho_rel_tol=float(nt.get("fd_rho_rel_tol", 1e-4)),
            arbitrage_tol=float(nt.get("arbitrage_tol", 1e-8)),
            quantlib_price_abs_tol=float(nt.get("quantlib_price_abs_tol", 1e-6)),
            quantlib_greek_abs_tol=float(nt.get("quantlib_greek_abs_tol", 1e-5)),
        ),
        data_controls=DataControlsConfig(
            max_market_data_age_seconds=max_age,
            enforce_stale_data_check=bool(dc.get("enforce_stale_data_check", True)),
            supported_exercise_styles=tuple(dc.get("supported_exercise_styles", ["EUROPEAN"])),
        ),
        portfolio_limits=PortfolioLimitsConfig(
            max_abs_net_delta_notional=Decimal(str(pl.get("max_abs_net_delta_notional", "25000000.00"))),
            max_abs_net_vega_per_1pct=Decimal(str(pl.get("max_abs_net_vega_per_1pct", "250000.00"))),
            max_gross_notional=Decimal(str(pl.get("max_gross_notional", "100000000.00"))),
        ),
        fixtures=FixturesConfig(
            option_chain=str(fx.get("option_chain", "fixtures/uk_eu_option_chain.json")),
            vol_surface=str(fx.get("vol_surface", "fixtures/vol_surface_ftse100.json")),
            portfolio=str(fx.get("portfolio", "fixtures/portfolio_positions.json")),
            benchmarks=str(fx.get("benchmarks", "fixtures/quantlib_reference_benchmarks.json")),
        ),
        base_dir=cfg_path.resolve().parent.parent if cfg_path.exists() else Path(__file__).resolve().parents[2],
    )
