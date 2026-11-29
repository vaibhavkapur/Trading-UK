"""Core domain models for European-exercise option contracts, market data, and pricing."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional


class ExerciseStyle(str, Enum):
    EUROPEAN = "EUROPEAN"
    AMERICAN = "AMERICAN"
    BERMUDAN = "BERMUDAN"


class OptionType(str, Enum):
    CALL = "CALL"
    PUT = "PUT"


class UnderlyingType(str, Enum):
    EQUITY_INDEX = "EQUITY_INDEX"
    EQUITY = "EQUITY"
    FUTURES = "FUTURES"


class PricingModel(str, Enum):
    BSM = "BSM"
    BLACK76 = "BLACK76"


class Currency(str, Enum):
    GBP = "GBP"
    EUR = "EUR"
    USD = "USD"
    GBX = "GBX"


class DayCountConvention(str, Enum):
    ACT_365F = "ACT/365F"
    ACT_360 = "ACT/360"
    ACT_365_25 = "ACT/365.25"

    @property
    def days_per_year(self) -> float:
        if self == DayCountConvention.ACT_365F:
            return 365.0
        if self == DayCountConvention.ACT_360:
            return 360.0
        return 365.25


@dataclass(frozen=True)
class MarketDataProvenance:
    """Metadata tracking source, timestamp, revision, licence and adjustment conventions."""

    source: str
    as_of: datetime
    revision: str
    licence: str
    adjustment_convention: str = "unadjusted_synthetic"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source": self.source,
            "as_of": self.as_of.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "revision": self.revision,
            "licence": self.licence,
            "adjustment_convention": self.adjustment_convention,
        }


@dataclass(frozen=True)
class ContractSpec:
    """Metadata describing a single option contract."""

    contract_id: str
    underlying: str
    underlying_type: UnderlyingType
    option_type: OptionType
    strike: Decimal
    expiry: datetime
    exercise_style: ExerciseStyle = ExerciseStyle.EUROPEAN
    currency: Currency = Currency.GBP
    multiplier: Decimal = Decimal("10")
    exchange: str = "ICE_EUROPE"
    day_count: DayCountConvention = DayCountConvention.ACT_365F

    def to_dict(self) -> Dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "underlying": self.underlying,
            "underlying_type": self.underlying_type.value,
            "option_type": self.option_type.value,
            "strike": str(self.strike),
            "expiry": self.expiry.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "exercise_style": self.exercise_style.value,
            "currency": self.currency.value,
            "multiplier": str(self.multiplier),
            "exchange": self.exchange,
            "day_count": self.day_count.value,
        }


@dataclass(frozen=True)
class MarketDataSnapshot:
    """Point-in-time market inputs for pricing an underlying."""

    underlying: str
    spot_or_forward: float
    risk_free_rate: float
    dividend_yield: float
    volatility: float
    provenance: MarketDataProvenance
    market_price: Optional[float] = None
    bid: Optional[float] = None
    ask: Optional[float] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "underlying": self.underlying,
            "spot_or_forward": self.spot_or_forward,
            "risk_free_rate": self.risk_free_rate,
            "dividend_yield": self.dividend_yield,
            "volatility": self.volatility,
            "market_price": self.market_price,
            "bid": self.bid,
            "ask": self.ask,
            "provenance": self.provenance.to_dict(),
        }


@dataclass(frozen=True)
class Greeks:
    """Analytic option sensitivities (per 1 unit of underlying/option contract)."""

    delta: float
    gamma: float
    vega: float          # dV / d(sigma) per 1.00 (100%) volatility change
    theta: float         # dV / dt annualized (per year, negative for long time decay)
    rho: float           # dV / dr per 1.00 (100%) rate change
    vanna: float = 0.0   # d(delta) / d(sigma)
    volga: float = 0.0   # d(vega) / d(sigma)

    @property
    def vega_per_1pct(self) -> float:
        return self.vega / 100.0

    @property
    def theta_per_day(self) -> float:
        return self.theta / 365.0

    @property
    def rho_per_1bp(self) -> float:
        return self.rho / 10000.0

    def to_dict(self) -> Dict[str, float]:
        return {
            "delta": self.delta,
            "gamma": self.gamma,
            "vega": self.vega,
            "vega_per_1pct": self.vega_per_1pct,
            "theta": self.theta,
            "theta_per_day": self.theta_per_day,
            "rho": self.rho,
            "rho_per_1bp": self.rho_per_1bp,
            "vanna": self.vanna,
            "volga": self.volga,
        }


@dataclass(frozen=True)
class PricingRequest:
    contract: ContractSpec
    market: MarketDataSnapshot
    valuation_time: Optional[datetime] = None
    model_override: Optional[PricingModel] = None
    correlation_id: Optional[str] = None


@dataclass(frozen=True)
class PricingResult:
    contract_id: str
    model: PricingModel
    currency: Currency
    unit_price: float
    unit_price_decimal: Decimal
    contract_value: Decimal
    intrinsic_value: float
    time_value: float
    time_to_expiry_years: float
    forward_price: float
    discount_factor: float
    greeks: Greeks
    d1: Optional[float]
    d2: Optional[float]
    is_expired: bool
    correlation_id: str
    config_version: str
    warnings: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "model": self.model.value,
            "currency": self.currency.value,
            "unit_price": self.unit_price,
            "unit_price_decimal": str(self.unit_price_decimal),
            "contract_value": str(self.contract_value),
            "intrinsic_value": self.intrinsic_value,
            "time_value": self.time_value,
            "time_to_expiry_years": self.time_to_expiry_years,
            "forward_price": self.forward_price,
            "discount_factor": self.discount_factor,
            "greeks": self.greeks.to_dict(),
            "d1": self.d1,
            "d2": self.d2,
            "is_expired": self.is_expired,
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "warnings": list(self.warnings),
        }


@dataclass(frozen=True)
class ImpliedVolResult:
    contract_id: str
    model: PricingModel
    market_price: float
    implied_volatility: float
    model_price: float
    price_error: float
    iterations: int
    method: str
    lower_bound: float
    upper_bound: float
    correlation_id: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "contract_id": self.contract_id,
            "model": self.model.value,
            "market_price": self.market_price,
            "implied_volatility": self.implied_volatility,
            "model_price": self.model_price,
            "price_error": self.price_error,
            "iterations": self.iterations,
            "method": self.method,
            "lower_bound": self.lower_bound,
            "upper_bound": self.upper_bound,
            "correlation_id": self.correlation_id,
        }


@dataclass(frozen=True)
class PortfolioPosition:
    """Signed option position: positive quantity = long, negative = short."""

    position_id: str
    contract: ContractSpec
    market: MarketDataSnapshot
    quantity: Decimal
    book: str = "UK_EU_INDEX_VOL"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "position_id": self.position_id,
            "book": self.book,
            "quantity": str(self.quantity),
            "contract": self.contract.to_dict(),
            "market": self.market.to_dict(),
        }


@dataclass(frozen=True)
class AuditRecord:
    """Structured audit trail linking inputs, config version, and outcomes."""

    correlation_id: str
    timestamp_utc: str
    operation: str
    config_version: str
    status: str
    inputs_summary: Dict[str, Any]
    outcome_summary: Dict[str, Any]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "timestamp_utc": self.timestamp_utc,
            "operation": self.operation,
            "config_version": self.config_version,
            "status": self.status,
            "inputs_summary": self.inputs_summary,
            "outcome_summary": self.outcome_summary,
        }
