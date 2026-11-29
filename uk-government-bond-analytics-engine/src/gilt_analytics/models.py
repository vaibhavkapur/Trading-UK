"""Domain data contracts for UK gilts, cash flows, curves, portfolios, and audit logs."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class GiltType(str, Enum):
    CONVENTIONAL = "CONVENTIONAL"
    INDEX_LINKED = "INDEX_LINKED"
    FLOATING_RATE = "FLOATING_RATE"


class DayCountConvention(str, Enum):
    ACT_ACT_ICMA = "ACT/ACT_ICMA"
    ACT_365F = "ACT/365F"
    ACT_ACT_ISDA = "ACT/ACT_ISDA"


class CompoundingConvention(str, Enum):
    SEMI_ANNUAL = "SEMI_ANNUAL"
    ANNUAL = "ANNUAL"
    CONTINUOUS = "CONTINUOUS"


@dataclass(frozen=True)
class ProvenanceMetadata:
    dataset_id: str
    source: str
    as_of_utc: str
    revision: str
    licence: str
    adjustment_convention: str

    @property
    def as_of_datetime(self) -> datetime:
        ts = self.as_of_utc
        if ts.endswith("Z"):
            ts = ts[:-1] + "+00:00"
        return datetime.fromisoformat(ts)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ProvenanceMetadata":
        return cls(
            dataset_id=str(data["dataset_id"]),
            source=str(data["source"]),
            as_of_utc=str(data["as_of_utc"]),
            revision=str(data["revision"]),
            licence=str(data["licence"]),
            adjustment_convention=str(data["adjustment_convention"]),
        )


@dataclass(frozen=True)
class GiltSpec:
    """Reference contract for a UK Government Gilt."""

    isin: str
    short_name: str
    coupon_rate: Decimal
    issue_date: date
    maturity_date: date
    frequency: int = 2
    gilt_type: GiltType = GiltType.CONVENTIONAL
    currency: str = "GBP"
    day_count: DayCountConvention = DayCountConvention.ACT_ACT_ICMA
    first_coupon_date: Optional[date] = None
    redemption_value: Decimal = Decimal("100.00")
    ex_dividend_days: int = 7
    settlement_lag_days: int = 1
    market_clean_price: Optional[Decimal] = None
    amount_in_issue_gbp_m: Optional[Decimal] = None
    indexation_lag_months: Optional[int] = None
    inflation_index: Optional[str] = None

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "GiltSpec":
        first_cpn = data.get("first_coupon_date")
        mkt_px = data.get("market_clean_price")
        amt = data.get("amount_in_issue_gbp_m")
        return cls(
            isin=str(data["isin"]),
            short_name=str(data["short_name"]),
            coupon_rate=Decimal(str(data["coupon_rate"])),
            issue_date=date.fromisoformat(str(data["issue_date"])),
            maturity_date=date.fromisoformat(str(data["maturity_date"])),
            frequency=int(data.get("frequency", 2)),
            gilt_type=GiltType(str(data.get("gilt_type", "CONVENTIONAL"))),
            currency=str(data.get("currency", "GBP")),
            day_count=DayCountConvention(str(data.get("day_count", "ACT/ACT_ICMA"))),
            first_coupon_date=date.fromisoformat(str(first_cpn)) if first_cpn else None,
            redemption_value=Decimal(str(data.get("redemption_value", "100.00"))),
            ex_dividend_days=int(data.get("ex_dividend_days", 7)),
            settlement_lag_days=int(data.get("settlement_lag_days", 1)),
            market_clean_price=Decimal(str(mkt_px)) if mkt_px is not None else None,
            amount_in_issue_gbp_m=Decimal(str(amt)) if amt is not None else None,
            indexation_lag_months=int(data["indexation_lag_months"]) if data.get("indexation_lag_months") is not None else None,
            inflation_index=str(data["inflation_index"]) if data.get("inflation_index") is not None else None,
        )


@dataclass(frozen=True)
class CouponPeriod:
    """Single coupon accrual period with unadjusted and adjusted payment dates."""

    period_index: int
    accrual_start: date
    accrual_end: date
    payment_date: date
    ex_dividend_date: date
    coupon_amount_per_100: Decimal
    principal_amount_per_100: Decimal
    is_irregular: bool = False
    quasi_start: Optional[date] = None
    quasi_end: Optional[date] = None

    @property
    def total_cash_flow_per_100(self) -> Decimal:
        return self.coupon_amount_per_100 + self.principal_amount_per_100


@dataclass(frozen=True)
class AccruedInterestResult:
    """Accrued interest details at a given settlement date."""

    settlement_date: date
    accrual_start: date
    accrual_end: date
    ex_dividend_date: date
    is_ex_dividend: bool
    accrued_days: int
    period_days: int
    remaining_days: int
    accrued_per_100: Decimal
    accrued_fraction_of_period: float


@dataclass(frozen=True)
class GiltValuation:
    """Complete valuation and interest-rate risk metrics for a single gilt."""

    isin: str
    short_name: str
    trade_date: date
    settlement_date: date
    currency: str
    is_ex_dividend: bool
    ex_dividend_date: date
    next_coupon_date: date
    clean_price: Decimal
    accrued_interest: Decimal
    dirty_price: Decimal
    yield_to_maturity: float
    macaulay_duration: float
    modified_duration: float
    convexity: float
    dv01_per_100: Decimal
    fd_dv01_per_100: Decimal
    dv01_fd_rel_error: float
    remaining_cash_flows: int
    z_spread_bps: Optional[float] = None
    curve_clean_price: Optional[Decimal] = None
    curve_dirty_price: Optional[Decimal] = None


@dataclass(frozen=True)
class CurvePillar:
    tenor_label: str
    maturity_years: float
    zero_rate: float


@dataclass(frozen=True)
class BootstrapInstrument:
    instrument_id: str
    instrument_type: str  # "TREASURY_BILL" or "CONVENTIONAL_GILT"
    maturity_date: date
    simple_yield: Optional[float] = None
    isin: Optional[str] = None
    coupon_rate: Optional[Decimal] = None
    frequency: int = 2
    issue_date: Optional[date] = None
    clean_price: Optional[Decimal] = None


@dataclass(frozen=True)
class PortfolioPosition:
    position_id: str
    isin: str
    nominal_gbp: Decimal
    book: str = "DEFAULT"

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PortfolioPosition":
        return cls(
            position_id=str(data["position_id"]),
            isin=str(data["isin"]),
            nominal_gbp=Decimal(str(data["nominal_gbp"])),
            book=str(data.get("book", "DEFAULT")),
        )


@dataclass(frozen=True)
class PositionValuation:
    position: PortfolioPosition
    valuation: GiltValuation
    clean_market_value_gbp: Decimal
    accrued_value_gbp: Decimal
    dirty_market_value_gbp: Decimal
    dv01_gbp: Decimal
    convexity_gbp: Decimal
    key_rate_dv01_gbp: Dict[str, Decimal] = field(default_factory=dict)
    weight: float = 0.0


@dataclass(frozen=True)
class PortfolioRiskSummary:
    portfolio_id: str
    trade_date: date
    settlement_date: date
    currency: str
    total_nominal_gbp: Decimal
    total_clean_value_gbp: Decimal
    total_accrued_value_gbp: Decimal
    total_dirty_value_gbp: Decimal
    weighted_ytm: float
    weighted_modified_duration: float
    weighted_convexity: float
    total_dv01_gbp: Decimal
    key_rate_dv01_gbp: Dict[str, Decimal]
    positions: Tuple[PositionValuation, ...]
    limit_breaches: Tuple[str, ...] = ()


@dataclass(frozen=True)
class ScenarioOutcome:
    scenario_name: str
    description: str
    shifts_bps: Dict[str, float]
    base_dirty_value_gbp: Decimal
    stressed_dirty_value_gbp: Decimal
    pnl_gbp: Decimal
    pnl_pct: float
    taylor_approx_pnl_gbp: Decimal
    unexplained_residual_gbp: Decimal
    position_pnls_gbp: Dict[str, Decimal] = field(default_factory=dict)


@dataclass(frozen=True)
class AuditEnvelope:
    correlation_id: str
    config_version: str
    timestamp_utc: str
    operation: str
    status: str
    provenance: Dict[str, Any]
    payload: Dict[str, Any]
