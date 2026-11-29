"""Typed configuration loader with validation and deterministic fingerprinting."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal
import hashlib
import json
from pathlib import Path
from typing import Any, Dict


FORBIDDEN_SECRET_KEYS = frozenset({
    "api_key",
    "secret",
    "password",
    "token",
    "private_key",
    "broker_secret",
})


@dataclass(frozen=True)
class UniverseConfig:
    min_adv_gbp: Decimal
    max_spread_bps: Decimal
    min_price_gbp: Decimal
    max_stale_days: int
    require_index_member: bool


@dataclass(frozen=True)
class ResearchConfig:
    min_overlap_days: int
    coint_pvalue_threshold: float
    multiple_testing_method: str  # none, bonferroni, benjamini_hochberg
    fdr_alpha: float
    min_half_life_days: float
    max_half_life_days: float
    adf_max_lags: int
    rolling_window_days: int
    same_sector_only: bool
    numerical_tolerance: float


@dataclass(frozen=True)
class StrategyConfig:
    z_entry: float
    z_exit: float
    z_stop: float
    max_holding_days: int
    cooldown_days_after_stop: int
    cooldown_days_after_leg_risk: int
    target_pair_notional_gbp: Decimal


@dataclass(frozen=True)
class ExecutionConfig:
    execution_delay_bars: int
    max_adv_participation: Decimal
    commission_bps: Decimal
    stamp_duty_bps: Decimal
    apply_stamp_duty_on_long_buys: bool
    impact_bps_per_pct_adv: Decimal
    max_leg_imbalance_ratio: Decimal
    leg_risk_recovery_policy: str  # unwind_excess, retry_then_unwind
    max_recovery_retries: int


@dataclass(frozen=True)
class BorrowConfig:
    require_locate: bool
    max_borrow_fee_bps: Decimal
    day_count_basis: int


@dataclass(frozen=True)
class RiskConfig:
    max_pair_notional_gbp: Decimal
    max_gross_exposure_gbp: Decimal
    max_net_exposure_gbp: Decimal
    max_drawdown_pct: Decimal
    max_open_pairs: int


@dataclass(frozen=True)
class WalkForwardConfig:
    train_days: int
    test_days: int
    step_days: int


@dataclass(frozen=True)
class EngineConfig:
    config_version: str
    mode: str
    currency: str
    timezone: str
    initial_capital_gbp: Decimal
    fixtures_dir: str
    universe: UniverseConfig
    research: ResearchConfig
    strategy: StrategyConfig
    execution: ExecutionConfig
    borrow: BorrowConfig
    risk: RiskConfig
    walk_forward: WalkForwardConfig

    def fingerprint(self) -> str:
        """Deterministic SHA-256 hash of configuration contents."""
        canonical = json.dumps(asdict(self), default=str, sort_keys=True)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def _check_no_secrets(payload: Dict[str, Any], prefix: str = "") -> None:
    for key, value in payload.items():
        lowered = key.lower()
        if any(forbidden in lowered for forbidden in FORBIDDEN_SECRET_KEYS):
            raise ValueError(
                f"Secret-like key '{prefix}{key}' is forbidden in checked-in config files."
            )
        if isinstance(value, dict):
            _check_no_secrets(value, prefix=f"{prefix}{key}.")


def load_config(path: Path) -> EngineConfig:
    """Load and validate an EngineConfig JSON file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    _check_no_secrets(raw)

    mode = raw.get("mode", "offline_simulation")
    if mode not in {"offline_simulation", "read_only_research"}:
        raise ValueError(
            f"Unsupported mode '{mode}'. Live trading is disabled in this prototype."
        )

    u = raw["universe"]
    r = raw["research"]
    s = raw["strategy"]
    e = raw["execution"]
    b = raw["borrow"]
    k = raw["risk"]
    wf = raw["walk_forward"]

    cfg = EngineConfig(
        config_version=str(raw["config_version"]),
        mode=mode,
        currency=str(raw["currency"]),
        timezone=str(raw["timezone"]),
        initial_capital_gbp=Decimal(str(raw["initial_capital_gbp"])),
        fixtures_dir=str(raw["fixtures_dir"]),
        universe=UniverseConfig(
            min_adv_gbp=Decimal(str(u["min_adv_gbp"])),
            max_spread_bps=Decimal(str(u["max_spread_bps"])),
            min_price_gbp=Decimal(str(u["min_price_gbp"])),
            max_stale_days=int(u["max_stale_days"]),
            require_index_member=bool(u["require_index_member"]),
        ),
        research=ResearchConfig(
            min_overlap_days=int(r["min_overlap_days"]),
            coint_pvalue_threshold=float(r["coint_pvalue_threshold"]),
            multiple_testing_method=str(r["multiple_testing_method"]),
            fdr_alpha=float(r["fdr_alpha"]),
            min_half_life_days=float(r["min_half_life_days"]),
            max_half_life_days=float(r["max_half_life_days"]),
            adf_max_lags=int(r["adf_max_lags"]),
            rolling_window_days=int(r["rolling_window_days"]),
            same_sector_only=bool(r["same_sector_only"]),
            numerical_tolerance=float(r["numerical_tolerance"]),
        ),
        strategy=StrategyConfig(
            z_entry=float(s["z_entry"]),
            z_exit=float(s["z_exit"]),
            z_stop=float(s["z_stop"]),
            max_holding_days=int(s["max_holding_days"]),
            cooldown_days_after_stop=int(s["cooldown_days_after_stop"]),
            cooldown_days_after_leg_risk=int(s["cooldown_days_after_leg_risk"]),
            target_pair_notional_gbp=Decimal(str(s["target_pair_notional_gbp"])),
        ),
        execution=ExecutionConfig(
            execution_delay_bars=int(e["execution_delay_bars"]),
            max_adv_participation=Decimal(str(e["max_adv_participation"])),
            commission_bps=Decimal(str(e["commission_bps"])),
            stamp_duty_bps=Decimal(str(e["stamp_duty_bps"])),
            apply_stamp_duty_on_long_buys=bool(e["apply_stamp_duty_on_long_buys"]),
            impact_bps_per_pct_adv=Decimal(str(e["impact_bps_per_pct_adv"])),
            max_leg_imbalance_ratio=Decimal(str(e["max_leg_imbalance_ratio"])),
            leg_risk_recovery_policy=str(e["leg_risk_recovery_policy"]),
            max_recovery_retries=int(e["max_recovery_retries"]),
        ),
        borrow=BorrowConfig(
            require_locate=bool(b["require_locate"]),
            max_borrow_fee_bps=Decimal(str(b["max_borrow_fee_bps"])),
            day_count_basis=int(b["day_count_basis"]),
        ),
        risk=RiskConfig(
            max_pair_notional_gbp=Decimal(str(k["max_pair_notional_gbp"])),
            max_gross_exposure_gbp=Decimal(str(k["max_gross_exposure_gbp"])),
            max_net_exposure_gbp=Decimal(str(k["max_net_exposure_gbp"])),
            max_drawdown_pct=Decimal(str(k["max_drawdown_pct"])),
            max_open_pairs=int(k["max_open_pairs"]),
        ),
        walk_forward=WalkForwardConfig(
            train_days=int(wf["train_days"]),
            test_days=int(wf["test_days"]),
            step_days=int(wf["step_days"]),
        ),
    )

    if cfg.strategy.z_exit >= cfg.strategy.z_entry:
        raise ValueError("z_exit must be strictly less than z_entry.")
    if cfg.strategy.z_stop <= cfg.strategy.z_entry:
        raise ValueError("z_stop must be strictly greater than z_entry.")
    if cfg.execution.execution_delay_bars < 1:
        raise ValueError("execution_delay_bars must be >= 1 to avoid same-bar lookahead.")
    if cfg.research.multiple_testing_method not in {
        "none",
        "bonferroni",
        "benjamini_hochberg",
    }:
        raise ValueError(
            f"Unknown multiple_testing_method: {cfg.research.multiple_testing_method}"
        )

    return cfg
