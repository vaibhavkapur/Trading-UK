from __future__ import annotations

from dataclasses import asdict, dataclass, field
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Mapping, Optional, Tuple


SECRET_KEY_PATTERNS = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|bearer|credential|private[_-]?key)",
    re.IGNORECASE,
)


def redact_secrets(payload: Any) -> Any:
    """Recursively redact any secret-like fields before logging or persisting."""
    if isinstance(payload, Mapping):
        sanitized: Dict[str, Any] = {}
        for k, v in payload.items():
            if SECRET_KEY_PATTERNS.search(str(k)):
                sanitized[str(k)] = "***REDACTED***"
            else:
                sanitized[str(k)] = redact_secrets(v)
        return sanitized
    if isinstance(payload, list):
        return [redact_secrets(item) for item in payload]
    if isinstance(payload, tuple):
        return [redact_secrets(item) for item in payload]
    if isinstance(payload, str):
        if payload.lower().startswith("bearer "):
            return "Bearer ***REDACTED***"
        return payload
    if isinstance(payload, Decimal):
        return str(payload)
    return payload


@dataclass(frozen=True)
class CostAssumptions:
    """Spread, slippage, and financing cost assumptions."""

    regime_name: str = "retail_base"
    spread_multiplier: Decimal = Decimal("1.0")
    rollover_spread_multiplier: Decimal = Decimal("2.2")
    off_hours_spread_multiplier: Decimal = Decimal("1.4")
    slippage_pips: Decimal = Decimal("0.2")
    enable_rollover: bool = True
    broker_financing_markup_bps: Decimal = Decimal("50")  # 0.50% annualized tom-next markup
    wednesday_triple_rollover: bool = True
    annual_policy_rates: Dict[str, Decimal] = field(
        default_factory=lambda: {
            "GBP": Decimal("0.0475"),
            "USD": Decimal("0.0500"),
            "EUR": Decimal("0.0325"),
            "JPY": Decimal("0.0025"),
        }
    )


@dataclass(frozen=True)
class RiskLimits:
    """Explicit operational, margin, exposure, and drawdown circuit-breaker limits."""

    max_quote_staleness_seconds: int = 14400  # 4 hours (1 bar)
    max_single_pair_notional_gbp: Decimal = Decimal("150000")
    max_gross_exposure_gbp: Decimal = Decimal("300000")
    max_net_currency_exposure_gbp: Decimal = Decimal("200000")
    min_free_margin_gbp: Decimal = Decimal("5000")
    stop_out_margin_level_pct: Decimal = Decimal("50")
    drawdown_circuit_breaker_pct: Decimal = Decimal("0.10")  # 10% peak-to-trough halt
    flatten_on_circuit_breaker: bool = False
    block_weekend_and_rollover_fills: bool = True
    reject_reference_rates: bool = True


@dataclass(frozen=True)
class StrategyConfig:
    """Parameters for lagged trend, mean-reversion, and volatility sizing."""

    trend_fast_window: int = 12
    trend_slow_window: int = 48
    trend_min_separation_bps: Decimal = Decimal("10")
    mr_window: int = 24
    mr_entry_z: Decimal = Decimal("1.65")
    mr_exit_z: Decimal = Decimal("0.25")
    vol_lookback_bars: int = 24
    target_annual_vol: Decimal = Decimal("0.10")  # 10% annualized vol target per pair
    bars_per_year: int = 1560  # ~6 4-hour trading bars/day * 260 weekdays
    max_pair_leverage: Decimal = Decimal("1.5")


@dataclass(frozen=True)
class EngineConfig:
    """Top-level configuration for offline backtesting and local FX simulation."""

    config_version: str = "1.0.0"
    mode: str = "offline_simulation"
    account_currency: str = "GBP"
    initial_cash_gbp: Decimal = Decimal("100000.00")
    pairs: Tuple[str, ...] = ("GBP/USD", "EUR/GBP", "GBP/JPY")
    fixture_dir: str = "fixtures/synth_gbp_fx"
    report_dir: str = "reports"
    seed: int = 42
    costs: CostAssumptions = field(default_factory=CostAssumptions)
    risk: RiskLimits = field(default_factory=RiskLimits)
    strategy: StrategyConfig = field(default_factory=StrategyConfig)

    def to_dict(self) -> Dict[str, Any]:
        return redact_secrets(asdict(self))

    def config_hash(self) -> str:
        encoded = json.dumps(self.to_dict(), sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()[:16]


def _dec(val: Any) -> Decimal:
    return Decimal(str(val))


def load_config(path: Path) -> EngineConfig:
    """Load an EngineConfig from a JSON configuration file."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    costs_raw = raw.get("costs", {})
    risk_raw = raw.get("risk", {})
    strat_raw = raw.get("strategy", {})

    policy_rates = {
        k.upper(): _dec(v)
        for k, v in costs_raw.get(
            "annual_policy_rates",
            {"GBP": "0.0475", "USD": "0.0500", "EUR": "0.0325", "JPY": "0.0025"},
        ).items()
    }

    costs = CostAssumptions(
        regime_name=str(costs_raw.get("regime_name", "retail_base")),
        spread_multiplier=_dec(costs_raw.get("spread_multiplier", "1.0")),
        rollover_spread_multiplier=_dec(costs_raw.get("rollover_spread_multiplier", "2.2")),
        off_hours_spread_multiplier=_dec(costs_raw.get("off_hours_spread_multiplier", "1.4")),
        slippage_pips=_dec(costs_raw.get("slippage_pips", "0.2")),
        enable_rollover=bool(costs_raw.get("enable_rollover", True)),
        broker_financing_markup_bps=_dec(costs_raw.get("broker_financing_markup_bps", "50")),
        wednesday_triple_rollover=bool(costs_raw.get("wednesday_triple_rollover", True)),
        annual_policy_rates=policy_rates,
    )

    risk = RiskLimits(
        max_quote_staleness_seconds=int(risk_raw.get("max_quote_staleness_seconds", 14400)),
        max_single_pair_notional_gbp=_dec(risk_raw.get("max_single_pair_notional_gbp", "150000")),
        max_gross_exposure_gbp=_dec(risk_raw.get("max_gross_exposure_gbp", "300000")),
        max_net_currency_exposure_gbp=_dec(risk_raw.get("max_net_currency_exposure_gbp", "200000")),
        min_free_margin_gbp=_dec(risk_raw.get("min_free_margin_gbp", "5000")),
        stop_out_margin_level_pct=_dec(risk_raw.get("stop_out_margin_level_pct", "50")),
        drawdown_circuit_breaker_pct=_dec(risk_raw.get("drawdown_circuit_breaker_pct", "0.10")),
        flatten_on_circuit_breaker=bool(risk_raw.get("flatten_on_circuit_breaker", False)),
        block_weekend_and_rollover_fills=bool(risk_raw.get("block_weekend_and_rollover_fills", True)),
        reject_reference_rates=bool(risk_raw.get("reject_reference_rates", True)),
    )

    strategy = StrategyConfig(
        trend_fast_window=int(strat_raw.get("trend_fast_window", 12)),
        trend_slow_window=int(strat_raw.get("trend_slow_window", 48)),
        trend_min_separation_bps=_dec(strat_raw.get("trend_min_separation_bps", "10")),
        mr_window=int(strat_raw.get("mr_window", 24)),
        mr_entry_z=_dec(strat_raw.get("mr_entry_z", "1.65")),
        mr_exit_z=_dec(strat_raw.get("mr_exit_z", "0.25")),
        vol_lookback_bars=int(strat_raw.get("vol_lookback_bars", 24)),
        target_annual_vol=_dec(strat_raw.get("target_annual_vol", "0.10")),
        bars_per_year=int(strat_raw.get("bars_per_year", 1560)),
        max_pair_leverage=_dec(strat_raw.get("max_pair_leverage", "1.5")),
    )

    return EngineConfig(
        config_version=str(raw.get("config_version", "1.0.0")),
        mode=str(raw.get("mode", "offline_simulation")),
        account_currency=str(raw.get("account_currency", "GBP")).upper(),
        initial_cash_gbp=_dec(raw.get("initial_cash_gbp", "100000.00")),
        pairs=tuple(raw.get("pairs", ["GBP/USD", "EUR/GBP", "GBP/JPY"])),
        fixture_dir=str(raw.get("fixture_dir", "fixtures/synth_gbp_fx")),
        report_dir=str(raw.get("report_dir", "reports")),
        seed=int(raw.get("seed", 42)),
        costs=costs,
        risk=risk,
        strategy=strategy,
    )
