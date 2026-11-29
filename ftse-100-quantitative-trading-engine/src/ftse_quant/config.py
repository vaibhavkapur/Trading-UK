"""Configuration schema, safe loading, hashing, and secret redaction."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


SENSITIVE_KEY_MARKERS = ("secret", "token", "password", "api_key", "apikey", "credential", "private_key")


def _to_decimal(val: Any) -> Decimal:
    if isinstance(val, Decimal):
        return val
    return Decimal(str(val))


def _to_date(val: Optional[Any]) -> Optional[date]:
    if val is None or val == "":
        return None
    if isinstance(val, date):
        return val
    return date.fromisoformat(str(val))


@dataclass(frozen=True)
class CostConfig:
    """Configurable UK equity execution cost assumptions.

    Defaults model realistic UK large-cap equity execution:
    - Half-spread slippage: 5 bps (10 bps round-trip bid-ask spread)
    - Broker commission: 5 bps with GBP 5.00 minimum per order
    - UK Stamp Duty Reserve Tax (SDRT): 50 bps (0.50%) on qualifying UK equity buys
    - PTM (Panel on Takeovers and Mergers) levy: GBP 1.00 on trades > GBP 10,000
    """

    name: str = "uk_base"
    half_spread_bps: Decimal = Decimal("5.0")
    commission_bps: Decimal = Decimal("5.0")
    min_commission_gbp: Decimal = Decimal("5.00")
    sdrt_bps: Decimal = Decimal("50.0")
    ptm_levy_gbp: Decimal = Decimal("1.00")
    ptm_threshold_gbp: Decimal = Decimal("10000.00")

    @classmethod
    def zero_cost(cls) -> "CostConfig":
        return cls(
            name="zero_cost",
            half_spread_bps=Decimal("0"),
            commission_bps=Decimal("0"),
            min_commission_gbp=Decimal("0"),
            sdrt_bps=Decimal("0"),
            ptm_levy_gbp=Decimal("0"),
            ptm_threshold_gbp=Decimal("10000.00"),
        )

    @classmethod
    def high_cost(cls) -> "CostConfig":
        return cls(
            name="high_cost",
            half_spread_bps=Decimal("25.0"),
            commission_bps=Decimal("20.0"),
            min_commission_gbp=Decimal("15.00"),
            sdrt_bps=Decimal("50.0"),
            ptm_levy_gbp=Decimal("1.00"),
            ptm_threshold_gbp=Decimal("10000.00"),
        )

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "CostConfig":
        return cls(
            name=str(data.get("name", "uk_base")),
            half_spread_bps=_to_decimal(data.get("half_spread_bps", "5.0")),
            commission_bps=_to_decimal(data.get("commission_bps", "5.0")),
            min_commission_gbp=_to_decimal(data.get("min_commission_gbp", "5.00")),
            sdrt_bps=_to_decimal(data.get("sdrt_bps", "50.0")),
            ptm_levy_gbp=_to_decimal(data.get("ptm_levy_gbp", "1.00")),
            ptm_threshold_gbp=_to_decimal(data.get("ptm_threshold_gbp", "10000.00")),
        )


@dataclass(frozen=True)
class SignalConfig:
    """Lagged momentum and trend signal parameters."""

    strategy: str = "momentum_trend"  # momentum | trend | momentum_trend | equal_weight
    lookback_days: int = 126
    skip_days: int = 10
    fast_ma_days: int = 20
    slow_ma_days: int = 100
    vol_lookback_days: int = 20
    min_history_days: int = 130

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "SignalConfig":
        return cls(
            strategy=str(data.get("strategy", "momentum_trend")),
            lookback_days=int(data.get("lookback_days", 126)),
            skip_days=int(data.get("skip_days", 10)),
            fast_ma_days=int(data.get("fast_ma_days", 20)),
            slow_ma_days=int(data.get("slow_ma_days", 100)),
            vol_lookback_days=int(data.get("vol_lookback_days", 20)),
            min_history_days=int(data.get("min_history_days", 130)),
        )


@dataclass(frozen=True)
class PortfolioConfig:
    """Long-only portfolio construction parameters."""

    top_n: int = 8
    weighting: str = "inverse_vol"  # equal | inverse_vol
    rebalance_frequency: str = "monthly"  # monthly | weekly | quarterly
    max_single_weight: Decimal = Decimal("0.20")
    max_sector_weight: Decimal = Decimal("0.40")
    cash_buffer: Decimal = Decimal("0.02")
    min_trade_notional_gbp: Decimal = Decimal("250.00")
    exit_on_index_removal: bool = True

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PortfolioConfig":
        return cls(
            top_n=int(data.get("top_n", 8)),
            weighting=str(data.get("weighting", "inverse_vol")),
            rebalance_frequency=str(data.get("rebalance_frequency", "monthly")),
            max_single_weight=_to_decimal(data.get("max_single_weight", "0.20")),
            max_sector_weight=_to_decimal(data.get("max_sector_weight", "0.40")),
            cash_buffer=_to_decimal(data.get("cash_buffer", "0.02")),
            min_trade_notional_gbp=_to_decimal(data.get("min_trade_notional_gbp", "250.00")),
            exit_on_index_removal=bool(data.get("exit_on_index_removal", True)),
        )


@dataclass(frozen=True)
class RiskControlConfig:
    """Pre-trade and execution reliability guardrails."""

    max_stale_calendar_days: int = 5
    max_single_order_notional_gbp: Decimal = Decimal("250000.00")
    max_daily_turnover: Decimal = Decimal("2.00")
    max_single_position_weight: Decimal = Decimal("0.25")
    allow_shorting: bool = False
    require_reconciliation_on_retry: bool = True

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RiskControlConfig":
        return cls(
            max_stale_calendar_days=int(data.get("max_stale_calendar_days", 5)),
            max_single_order_notional_gbp=_to_decimal(
                data.get("max_single_order_notional_gbp", "250000.00")
            ),
            max_daily_turnover=_to_decimal(data.get("max_daily_turnover", "2.00")),
            max_single_position_weight=_to_decimal(
                data.get("max_single_position_weight", "0.25")
            ),
            allow_shorting=bool(data.get("allow_shorting", False)),
            require_reconciliation_on_retry=bool(
                data.get("require_reconciliation_on_retry", True)
            ),
        )


@dataclass(frozen=True)
class WalkForwardConfig:
    """Chronological train/validation/test and rolling walk-forward settings."""

    train_days: int = 252
    validation_days: int = 126
    test_days: int = 126
    step_days: int = 126
    expanding_train: bool = True
    candidate_lookbacks: Tuple[int, ...] = (63, 126, 189)
    candidate_top_n: Tuple[int, ...] = (6, 8, 10)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "WalkForwardConfig":
        return cls(
            train_days=int(data.get("train_days", 252)),
            validation_days=int(data.get("validation_days", 126)),
            test_days=int(data.get("test_days", 126)),
            step_days=int(data.get("step_days", 126)),
            expanding_train=bool(data.get("expanding_train", True)),
            candidate_lookbacks=tuple(int(x) for x in data.get("candidate_lookbacks", (63, 126, 189))),
            candidate_top_n=tuple(int(x) for x in data.get("candidate_top_n", (6, 8, 10))),
        )


@dataclass(frozen=True)
class BacktestConfig:
    """Top-level versioned configuration for an offline backtest run."""

    config_version: str = "1.0.0"
    index_name: str = "SYNTH_FTSE100"
    initial_capital_gbp: Decimal = Decimal("1000000.00")
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    mode: str = "offline_simulation"
    signal: SignalConfig = field(default_factory=SignalConfig)
    portfolio: PortfolioConfig = field(default_factory=PortfolioConfig)
    costs: CostConfig = field(default_factory=CostConfig)
    risk_controls: RiskControlConfig = field(default_factory=RiskControlConfig)
    walk_forward: WalkForwardConfig = field(default_factory=WalkForwardConfig)

    def to_serializable_dict(self) -> Dict[str, Any]:
        raw = asdict(self)
        return _normalize_json_types(raw)

    def config_hash(self) -> str:
        payload = json.dumps(self.to_serializable_dict(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "BacktestConfig":
        return cls(
            config_version=str(data.get("config_version", "1.0.0")),
            index_name=str(data.get("index_name", "SYNTH_FTSE100")),
            initial_capital_gbp=_to_decimal(data.get("initial_capital_gbp", "1000000.00")),
            start_date=_to_date(data.get("start_date")),
            end_date=_to_date(data.get("end_date")),
            mode=str(data.get("mode", "offline_simulation")),
            signal=SignalConfig.from_dict(data.get("signal", {})),
            portfolio=PortfolioConfig.from_dict(data.get("portfolio", {})),
            costs=CostConfig.from_dict(data.get("costs", {})),
            risk_controls=RiskControlConfig.from_dict(data.get("risk_controls", {})),
            walk_forward=WalkForwardConfig.from_dict(data.get("walk_forward", {})),
        )

    @classmethod
    def from_json_file(cls, path: Path) -> "BacktestConfig":
        with Path(path).open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError(f"Configuration file {path} must contain a JSON object.")
        env_mode = os.environ.get("FTSE_QUANT_MODE")
        if env_mode:
            data["mode"] = env_mode
        return cls.from_dict(data)


def _normalize_json_types(obj: Any) -> Any:
    if isinstance(obj, Decimal):
        return str(obj)
    if isinstance(obj, date):
        return obj.isoformat()
    if isinstance(obj, dict):
        return {str(k): _normalize_json_types(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_normalize_json_types(v) for v in obj]
    return obj


def redact_mapping(mapping: Dict[str, Any]) -> Dict[str, Any]:
    """Redact any potentially sensitive keys before logging or persisting manifests."""
    redacted: Dict[str, Any] = {}
    for key, value in mapping.items():
        lowered = str(key).lower()
        if any(marker in lowered for marker in SENSITIVE_KEY_MARKERS):
            redacted[key] = "***REDACTED***"
        elif isinstance(value, dict):
            redacted[key] = redact_mapping(value)
        else:
            redacted[key] = value
    return redacted
