"""Domain validation, timezone/expiry checks, stale-data controls, and error hierarchy."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from decimal import Decimal
from typing import List, Optional, Tuple

from options_engine.config import EngineConfig
from options_engine.models import (
    ContractSpec,
    ExerciseStyle,
    MarketDataSnapshot,
    PricingModel,
    UnderlyingType,
)


class OptionsEngineError(Exception):
    """Base domain exception for the pricing engine."""

    error_code: str = "OPTIONS_ENGINE_ERROR"


class ValidationError(OptionsEngineError):
    error_code = "VALIDATION_ERROR"


class UnsupportedExerciseStyleError(ValidationError):
    error_code = "UNSUPPORTED_EXERCISE_STYLE"


class ModelMismatchError(ValidationError):
    error_code = "MODEL_MISMATCH"


class StaleMarketDataError(OptionsEngineError):
    error_code = "STALE_MARKET_DATA"


class NoArbitrageViolationError(OptionsEngineError):
    error_code = "NO_ARBITRAGE_VIOLATION"


class ImpliedVolConvergenceError(OptionsEngineError):
    error_code = "IV_CONVERGENCE_ERROR"


class RiskLimitBreachError(OptionsEngineError):
    error_code = "RISK_LIMIT_BREACH"


def ensure_utc(dt: datetime, field_name: str) -> datetime:
    """Require timezone-aware timestamps and normalize to UTC."""
    if dt.tzinfo is None or dt.tzinfo.utcoffset(dt) is None:
        raise ValidationError(
            f"{field_name} must be timezone-aware (UTC ISO-8601); received naive datetime '{dt.isoformat()}'."
        )
    return dt.astimezone(timezone.utc)


def parse_utc_timestamp(value: str, field_name: str = "timestamp") -> datetime:
    """Parse an ISO-8601 string into a UTC-aware datetime."""
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValidationError(f"Invalid ISO-8601 timestamp for {field_name}: '{value}'") from exc
    return ensure_utc(parsed, field_name)


def validate_contract(contract: ContractSpec, config: EngineConfig) -> None:
    """Validate contract metadata, exercise style, strike, multiplier, and expiry."""
    if not contract.contract_id or not contract.contract_id.strip():
        raise ValidationError("contract_id must be a non-empty string.")
    if not contract.underlying or not contract.underlying.strip():
        raise ValidationError("underlying must be a non-empty string.")

    supported = set(config.data_controls.supported_exercise_styles)
    if contract.exercise_style != ExerciseStyle.EUROPEAN or contract.exercise_style.value not in supported:
        raise UnsupportedExerciseStyleError(
            f"Unsupported exercise style '{contract.exercise_style.value}' for contract "
            f"'{contract.contract_id}'. Only EUROPEAN exercise is supported; American/Bermudan "
            f"options require early-exercise models (e.g. binomial/trinomial trees or LSM) and are rejected."
        )

    if not isinstance(contract.strike, Decimal) or contract.strike <= Decimal("0"):
        raise ValidationError(
            f"strike must be a positive Decimal for contract '{contract.contract_id}'; got {contract.strike}."
        )
    if not isinstance(contract.multiplier, Decimal) or contract.multiplier <= Decimal("0"):
        raise ValidationError(
            f"multiplier must be a positive Decimal for contract '{contract.contract_id}'; got {contract.multiplier}."
        )

    ensure_utc(contract.expiry, "contract.expiry")


def validate_market_data(
    contract: ContractSpec,
    market: MarketDataSnapshot,
    valuation_time: datetime,
    config: EngineConfig,
    require_volatility: bool = True,
) -> List[str]:
    """Validate market inputs, provenance, and stale-data limits. Returns non-fatal warnings."""
    warnings: List[str] = []
    val_utc = ensure_utc(valuation_time, "valuation_time")
    as_of_utc = ensure_utc(market.provenance.as_of, "market.provenance.as_of")

    if market.underlying != contract.underlying:
        raise ValidationError(
            f"Market data underlying '{market.underlying}' does not match contract underlying '{contract.underlying}'."
        )

    if not market.provenance.source or not market.provenance.licence:
        raise ValidationError("Market data provenance must include non-empty source and licence.")

    if not math.isfinite(market.spot_or_forward) or market.spot_or_forward <= 0.0:
        raise ValidationError(
            f"spot_or_forward must be finite and strictly positive; got {market.spot_or_forward}."
        )
    if not math.isfinite(market.risk_free_rate):
        raise ValidationError(f"risk_free_rate must be finite; got {market.risk_free_rate}.")
    if not math.isfinite(market.dividend_yield):
        raise ValidationError(f"dividend_yield must be finite; got {market.dividend_yield}.")
    if require_volatility:
        if not math.isfinite(market.volatility) or market.volatility < 0.0:
            raise ValidationError(
                f"volatility must be finite and non-negative; got {market.volatility}."
            )
        if market.volatility == 0.0:
            warnings.append("Zero volatility input: using deterministic discounted forward intrinsic.")

    if market.bid is not None and market.ask is not None and market.bid > market.ask:
        raise ValidationError(f"Crossed market quote: bid ({market.bid}) > ask ({market.ask}).")

    age_seconds = (val_utc - as_of_utc).total_seconds()
    if age_seconds < -300:
        raise ValidationError(
            f"Market data timestamp ({as_of_utc.isoformat()}) is in the future relative to "
            f"valuation_time ({val_utc.isoformat()})."
        )
    if config.data_controls.enforce_stale_data_check and age_seconds > config.data_controls.max_market_data_age_seconds:
        raise StaleMarketDataError(
            f"Market data for '{market.underlying}' is stale by {age_seconds:.1f}s "
            f"(max allowed {config.data_controls.max_market_data_age_seconds}s; "
            f"as_of={as_of_utc.isoformat()}, valuation_time={val_utc.isoformat()})."
        )

    return warnings


def resolve_pricing_model(
    contract: ContractSpec,
    model_override: Optional[PricingModel] = None,
) -> PricingModel:
    """Route equity/index options to BSM and futures options to Black-76."""
    expected = (
        PricingModel.BLACK76
        if contract.underlying_type == UnderlyingType.FUTURES
        else PricingModel.BSM
    )
    if model_override is not None and model_override != expected:
        raise ModelMismatchError(
            f"Model '{model_override.value}' is incompatible with underlying_type "
            f"'{contract.underlying_type.value}' on contract '{contract.contract_id}'. "
            f"Expected '{expected.value}'."
        )
    return expected


def compute_time_to_expiry(
    contract: ContractSpec,
    valuation_time: datetime,
) -> Tuple[float, bool, List[str]]:
    """Compute time to expiry in years under contract day-count convention.

    Returns (time_to_expiry_years, is_expired, warnings).
    Expired contracts (valuation_time >= expiry) return T = 0.0 and is_expired = True.
    """
    val_utc = ensure_utc(valuation_time, "valuation_time")
    exp_utc = ensure_utc(contract.expiry, "contract.expiry")
    delta_seconds = (exp_utc - val_utc).total_seconds()
    if delta_seconds <= 0.0:
        warnings = []
        if delta_seconds < 0.0:
            warnings.append(
                f"Contract '{contract.contract_id}' expired {-delta_seconds / 86400.0:.2f} days before valuation_time; returning expiry intrinsic value."
            )
        else:
            warnings.append(f"Contract '{contract.contract_id}' is at expiry (T=0); returning intrinsic value.")
        return 0.0, True, warnings

    days = delta_seconds / 86400.0
    t_years = days / contract.day_count.days_per_year
    return t_years, False, []
