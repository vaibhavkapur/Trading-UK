"""Deterministic JSON loading, UTC timestamp parsing, and canonical hashing."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, List, Mapping, Tuple

from portfolio_agent.models import (
    BenchmarkSpec,
    ConstraintConfig,
    DataQualityConfig,
    FxQuote,
    GovernanceConfig,
    MarketDataSnapshot,
    OptimizerConfig,
    PolicyConfig,
    PortfolioSnapshot,
    Position,
    PriceQuote,
    RiskModel,
    RoundingPolicy,
    ScenarioSpec,
    ToleranceConfig,
    to_serializable,
)

ROUNDING_MODES = {
    "ROUND_HALF_EVEN": ROUND_HALF_EVEN,
    "ROUND_HALF_UP": ROUND_HALF_UP,
}


def quantize_decimal(value: Decimal, dp: int, mode: str = "ROUND_HALF_EVEN") -> Decimal:
    """Round a Decimal to ``dp`` decimal places using the configured rounding mode."""
    quant = Decimal("1") if dp == 0 else Decimal("1." + ("0" * dp))
    return value.quantize(quant, rounding=ROUNDING_MODES.get(mode, ROUND_HALF_EVEN))


def parse_utc_timestamp(ts: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string strictly requiring timezone info."""
    if not ts or not isinstance(ts, str):
        raise ValueError("Timestamp must be a non-empty ISO-8601 string.")
    normalized = ts.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp '{ts}' is missing explicit timezone information (UTC required).")
    return dt.astimezone(timezone.utc)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def compute_input_digest(payload: Mapping[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest of canonicalized input data."""
    canonical = json.dumps(
        to_serializable(payload),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_json(path: Path) -> Dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object in {path}")
    return data


def parse_policy_config(raw: Mapping[str, Any]) -> PolicyConfig:
    r_raw = raw.get("rounding", {})
    t_raw = raw.get("tolerances", {})
    dq_raw = raw.get("data_quality", {})
    c_raw = raw.get("constraints", {})
    o_raw = raw.get("optimizer", {})
    g_raw = raw.get("governance", {})

    rounding = RoundingPolicy(
        money_dp=int(r_raw.get("money_dp", 2)),
        weight_dp=int(r_raw.get("weight_dp", 4)),
        quantity_dp=int(r_raw.get("quantity_dp", 4)),
        mode=str(r_raw.get("mode", "ROUND_HALF_EVEN")),
    )
    tolerances = ToleranceConfig(
        weight_sum_tolerance=Decimal(str(t_raw.get("weight_sum_tolerance", "0.0001"))),
        constraint_tolerance=Decimal(str(t_raw.get("constraint_tolerance", "0.0001"))),
        optimizer_convergence_tol=float(t_raw.get("optimizer_convergence_tol", 1e-9)),
    )
    data_quality = DataQualityConfig(
        max_price_age_hours=float(dq_raw.get("max_price_age_hours", 24.0)),
        max_fx_age_hours=float(dq_raw.get("max_fx_age_hours", 24.0)),
        block_on_missing_price=bool(dq_raw.get("block_on_missing_price", True)),
        block_on_missing_fx=bool(dq_raw.get("block_on_missing_fx", True)),
        block_on_stale_data=bool(dq_raw.get("block_on_stale_data", True)),
    )
    constraints = ConstraintConfig(
        long_only=bool(c_raw.get("long_only", True)),
        min_asset_weight=Decimal(str(c_raw.get("min_asset_weight", "0.0000"))),
        max_single_asset_weight=Decimal(str(c_raw.get("max_single_asset_weight", "0.2500"))),
        min_cash_weight=Decimal(str(c_raw.get("min_cash_weight", "0.0300"))),
        max_cash_weight=Decimal(str(c_raw.get("max_cash_weight", "0.1500"))),
        max_non_gbp_exposure=Decimal(str(c_raw.get("max_non_gbp_exposure", "0.4800"))),
        asset_class_caps={
            str(k): Decimal(str(v)) for k, v in c_raw.get("asset_class_caps", {}).items()
        },
        sector_caps={
            str(k): Decimal(str(v)) for k, v in c_raw.get("sector_caps", {}).items()
        },
        max_one_way_turnover=Decimal(str(c_raw.get("max_one_way_turnover", "0.2200"))),
    )
    optimizer = OptimizerConfig(
        risk_aversion=float(o_raw.get("risk_aversion", 2.0)),
        tracking_error_weight=float(o_raw.get("tracking_error_weight", 8.0)),
        expected_return_weight=float(o_raw.get("expected_return_weight", 0.4)),
        default_commission_bps=float(o_raw.get("default_commission_bps", 5.0)),
        uk_sdrt_bps=float(o_raw.get("uk_sdrt_bps", 50.0)),
        min_trade_weight_delta=Decimal(str(o_raw.get("min_trade_weight_delta", "0.0050"))),
        min_trade_gbp=Decimal(str(o_raw.get("min_trade_gbp", "250.00"))),
        no_trade_drift_band=Decimal(str(o_raw.get("no_trade_drift_band", "0.0150"))),
        min_net_utility_gain_bps=float(o_raw.get("min_net_utility_gain_bps", 5.0)),
        max_iterations=int(o_raw.get("max_iterations", 2000)),
    )
    governance = GovernanceConfig(
        execution_mode=str(g_raw.get("execution_mode", "OFFLINE_SIMULATION_READ_ONLY")),
        require_human_approval=bool(g_raw.get("require_human_approval", True)),
        allow_model_approval=False,  # Hard-enforced safety invariant: no model-controlled approval.
        llm_provider=str(g_raw.get("llm_provider", "deterministic")),
    )

    return PolicyConfig(
        config_version=str(raw.get("config_version", "1.0.0")),
        policy_name=str(raw.get("policy_name", "default-policy")),
        base_currency=str(raw.get("base_currency", "GBP")).upper(),
        rounding=rounding,
        tolerances=tolerances,
        data_quality=data_quality,
        constraints=constraints,
        optimizer=optimizer,
        governance=governance,
    )


def parse_portfolio(raw: Mapping[str, Any]) -> PortfolioSnapshot:
    positions: List[Position] = []
    seen_tickers = set()
    for item in raw.get("positions", []):
        ticker = str(item["ticker"]).strip().upper()
        if ticker in seen_tickers:
            raise ValueError(f"Duplicate position ticker '{ticker}' in portfolio snapshot.")
        seen_tickers.add(ticker)
        qty = Decimal(str(item["quantity"]))
        positions.append(
            Position(
                ticker=ticker,
                name=str(item["name"]),
                asset_class=str(item["asset_class"]).strip().lower(),
                sector=str(item["sector"]).strip().lower(),
                currency=str(item["currency"]).strip().upper(),
                quantity=qty,
                uk_stamp_duty_applicable=bool(item.get("uk_stamp_duty_applicable", False)),
            )
        )
    if not positions:
        raise ValueError("Portfolio snapshot must contain at least one position.")
    as_of_utc = str(raw["as_of_utc"])
    parse_utc_timestamp(as_of_utc)
    return PortfolioSnapshot(
        portfolio_id=str(raw["portfolio_id"]),
        portfolio_name=str(raw.get("portfolio_name", raw["portfolio_id"])),
        base_currency=str(raw.get("base_currency", "GBP")).upper(),
        as_of_utc=as_of_utc,
        positions=tuple(positions),
    )


def parse_market_data(raw: Mapping[str, Any]) -> MarketDataSnapshot:
    as_of_utc = str(raw["as_of_utc"])
    parse_utc_timestamp(as_of_utc)

    fx_rates: Dict[str, FxQuote] = {}
    for ccy, entry in raw.get("fx_rates_to_gbp", {}).items():
        ccy_upper = str(ccy).strip().upper()
        fx_rates[ccy_upper] = FxQuote(
            currency=ccy_upper,
            rate_to_gbp=Decimal(str(entry["rate"])),
            timestamp_utc=str(entry["timestamp_utc"]),
            source=str(entry.get("source", "unknown")),
        )

    prices: Dict[str, PriceQuote] = {}
    for ticker, entry in raw.get("prices", {}).items():
        t_upper = str(ticker).strip().upper()
        prices[t_upper] = PriceQuote(
            ticker=t_upper,
            price=Decimal(str(entry["price"])),
            currency=str(entry["currency"]).strip().upper(),
            bid_ask_spread_bps=float(entry.get("bid_ask_spread_bps", 5.0)),
            timestamp_utc=str(entry["timestamp_utc"]),
            source=str(entry.get("source", "unknown")),
        )

    b_raw = raw["benchmark"]
    benchmark = BenchmarkSpec(
        benchmark_id=str(b_raw["benchmark_id"]),
        benchmark_name=str(b_raw.get("benchmark_name", b_raw["benchmark_id"])),
        weights={
            str(k).strip().upper(): Decimal(str(v))
            for k, v in b_raw.get("weights", {}).items()
        },
    )

    rm_raw = raw["risk_model"]
    risk_model = RiskModel(
        model_id=str(rm_raw["model_id"]),
        horizon_years=float(rm_raw.get("horizon_years", 1.0)),
        expected_returns={
            str(k).strip().upper(): float(v)
            for k, v in rm_raw.get("expected_returns", {}).items()
        },
        volatilities={
            str(k).strip().upper(): float(v)
            for k, v in rm_raw.get("volatilities", {}).items()
        },
        return_uncertainty_se={
            str(k).strip().upper(): float(v)
            for k, v in rm_raw.get("return_uncertainty_se", {}).items()
        },
        correlations={
            str(k1).strip().upper(): {
                str(k2).strip().upper(): float(val) for k2, val in row.items()
            }
            for k1, row in rm_raw.get("correlations", {}).items()
        },
    )

    return MarketDataSnapshot(
        market_data_id=str(raw["market_data_id"]),
        base_currency=str(raw.get("base_currency", "GBP")).upper(),
        as_of_utc=as_of_utc,
        fx_rates_to_gbp=fx_rates,
        prices=prices,
        benchmark=benchmark,
        risk_model=risk_model,
    )


def parse_scenarios(raw: Mapping[str, Any]) -> Tuple[ScenarioSpec, ...]:
    specs: List[ScenarioSpec] = []
    for item in raw.get("scenarios", []):
        specs.append(
            ScenarioSpec(
                scenario_id=str(item["scenario_id"]),
                name=str(item["name"]),
                description=str(item.get("description", "")),
                asset_return_shocks={
                    str(k).strip().upper(): float(v)
                    for k, v in item.get("asset_return_shocks", {}).items()
                },
                fx_shocks_to_gbp={
                    str(k).strip().upper(): float(v)
                    for k, v in item.get("fx_shocks_to_gbp", {}).items()
                },
            )
        )
    return tuple(specs)


def load_policy_file(path: Path) -> PolicyConfig:
    return parse_policy_config(load_json(path))


def load_portfolio_file(path: Path) -> PortfolioSnapshot:
    return parse_portfolio(load_json(path))


def load_market_data_file(path: Path) -> MarketDataSnapshot:
    return parse_market_data(load_json(path))


def load_scenarios_file(path: Path) -> Tuple[ScenarioSpec, ...]:
    return parse_scenarios(load_json(path))
