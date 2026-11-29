"""Exact-decimal domain models, UTC timestamp helpers, provenance records, and paper order proposals."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from enum import Enum
import hashlib
import json
from typing import Any, Dict, Mapping, Optional, Tuple

MONEY_QUANT = Decimal("0.01")
WEIGHT_QUANT = Decimal("0.0001")
FX_QUANT = Decimal("0.000001")
STAT_TOLERANCE = Decimal("0.000001")  # 1e-6 documented numerical tolerance


def parse_decimal(value: Any, field_name: str = "value") -> Decimal:
    """Parse an exact Decimal from string, int, or Decimal; reject imprecise floats."""
    if isinstance(value, bool):
        raise ValueError(f"Boolean is not valid for decimal field '{field_name}'.")
    if isinstance(value, float):
        raise ValueError(
            f"Floating-point value {value!r} rejected for exact monetary/quantity field '{field_name}'; pass string or Decimal."
        )
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError) as exc:
        raise ValueError(f"Invalid decimal for '{field_name}': {value!r}") from exc


def quantize_money(amount: Decimal) -> Decimal:
    return amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_EVEN)


def quantize_weight(weight: Decimal) -> Decimal:
    return weight.quantize(WEIGHT_QUANT, rounding=ROUND_HALF_EVEN)


def parse_utc_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp (must include timezone or 'Z')."""
    if not isinstance(value, str) or not value:
        raise ValueError(f"Invalid UTC timestamp: {value!r}")
    normalized = value[:-1] + "+00:00" if value.endswith("Z") else value
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp '{value}' is naive; explicit UTC offset is required.")
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_sha256(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class OrderIntentMode(str, Enum):
    """Execution intent mode. Only PAPER_PROPOSAL_ONLY is permitted in this project."""

    PAPER_PROPOSAL_ONLY = "PAPER_PROPOSAL_ONLY"


class ApprovalStatus(str, Enum):
    PENDING_HUMAN_REVIEW = "PENDING_HUMAN_REVIEW"
    REJECTED_BY_POLICY = "REJECTED_BY_POLICY"


@dataclass(frozen=True)
class ProvenanceCitation:
    """Immutable timestamped citation linking derived outputs back to a validated MCP tool call."""

    citation_id: str
    correlation_id: str
    config_version: str
    tool_name: str
    schema_version: str
    server_mode: str
    fetched_at_utc: str
    source_as_of_utc: str
    payload_sha256: str
    subject: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "citation_id": self.citation_id,
            "correlation_id": self.correlation_id,
            "config_version": self.config_version,
            "tool_name": self.tool_name,
            "schema_version": self.schema_version,
            "server_mode": self.server_mode,
            "fetched_at_utc": self.fetched_at_utc,
            "source_as_of_utc": self.source_as_of_utc,
            "payload_sha256": self.payload_sha256,
            "subject": self.subject,
        }


@dataclass(frozen=True)
class AccountSummary:
    account_id: str
    account_type: str
    base_currency: str
    net_liquidation: Decimal
    cash_balance: Decimal
    cash_balances_by_currency: Mapping[str, Decimal]
    as_of_utc: str
    citation: ProvenanceCitation


@dataclass(frozen=True)
class Position:
    symbol: str
    conid: str
    name: str
    exchange: str
    currency: str
    asset_class: str
    sector: str
    region: str
    quantity: Decimal
    average_cost: Decimal


@dataclass(frozen=True)
class MarketSnapshot:
    symbol: str
    currency: str
    last_price: Decimal
    bid: Decimal
    ask: Decimal
    volume: int
    as_of_utc: str


@dataclass(frozen=True)
class MarketSnapshotBundle:
    base_currency: str
    fx_rates_to_base: Mapping[str, Decimal]
    snapshots: Mapping[str, MarketSnapshot]
    as_of_utc: str
    citation: ProvenanceCitation


@dataclass(frozen=True)
class ResearchItem:
    symbol: str
    sector: str
    region: str
    pe_ratio: Decimal
    dividend_yield_pct: Decimal
    expense_ratio_pct: Decimal
    summary: str
    source: str
    as_of_utc: str
    citation: ProvenanceCitation


@dataclass(frozen=True)
class QuarantinedToolItem:
    symbol: str
    source: str
    reason: str
    matched_rules: Tuple[str, ...]
    excerpt_hash: str
    as_of_utc: str


@dataclass(frozen=True)
class HoldingValuation:
    symbol: str
    name: str
    asset_class: str
    sector: str
    region: str
    currency: str
    quantity: Decimal
    price_local: Decimal
    fx_rate_to_base: Decimal
    market_value_local: Decimal
    market_value_base: Decimal
    weight_of_nav: Decimal
    weight_of_invested: Decimal
    unrealized_pnl_base: Decimal
    price_as_of_utc: str


@dataclass(frozen=True)
class ConcentrationBreach:
    rule_id: str
    subject: str
    observed_value: Decimal
    limit_value: Decimal
    severity: str
    message: str


@dataclass(frozen=True)
class PortfolioAnalyticsReport:
    account_id: str
    base_currency: str
    evaluated_at_utc: str
    portfolio_as_of_utc: str
    market_as_of_utc: str
    nav_base: Decimal
    invested_value_base: Decimal
    cash_value_base: Decimal
    cash_weight: Decimal
    hhi_nav: Decimal
    hhi_invested: Decimal
    effective_holdings_nav: Decimal
    top1_weight: Decimal
    top3_weight: Decimal
    top5_weight: Decimal
    holdings: Tuple[HoldingValuation, ...]
    sector_weights: Mapping[str, Decimal]
    region_weights: Mapping[str, Decimal]
    currency_weights: Mapping[str, Decimal]
    breaches: Tuple[ConcentrationBreach, ...]
    citations: Tuple[ProvenanceCitation, ...]
    state_snapshot_hash: str


@dataclass(frozen=True)
class PaperOrderLeg:
    symbol: str
    side: str  # "SELL" or "BUY"
    quantity: Decimal
    currency: str
    reference_price_local: Decimal
    fx_rate_to_base: Decimal
    estimated_notional_base: Decimal
    rationale: str
    intent_mode: OrderIntentMode = OrderIntentMode.PAPER_PROPOSAL_ONLY

    def __post_init__(self) -> None:
        if self.side not in ("BUY", "SELL"):
            raise ValueError(f"Invalid order side: {self.side!r}")
        if self.quantity <= 0:
            raise ValueError(f"Order quantity must be positive, got {self.quantity}.")
        if self.intent_mode != OrderIntentMode.PAPER_PROPOSAL_ONLY:
            raise ValueError("Only PAPER_PROPOSAL_ONLY intent mode is permitted.")


@dataclass(frozen=True)
class PolicyCheckOutcome:
    check_id: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class PaperRebalanceProposal:
    proposal_id: str
    idempotency_key: str
    correlation_id: str
    config_version: str
    account_id: str
    base_currency: str
    created_at_utc: str
    intent_mode: OrderIntentMode
    approval_status: ApprovalStatus
    model_approved: bool
    reconciliation_snapshot_hash: str
    legs: Tuple[PaperOrderLeg, ...]
    total_sell_notional_base: Decimal
    total_buy_notional_base: Decimal
    estimated_turnover_weight: Decimal
    post_trade_weights: Mapping[str, Decimal]
    post_trade_sector_weights: Mapping[str, Decimal]
    post_trade_cash_weight: Decimal
    post_trade_hhi_nav: Decimal
    post_trade_breaches: Tuple[ConcentrationBreach, ...]
    policy_checks: Tuple[PolicyCheckOutcome, ...]
    policy_passed: bool
    citations: Tuple[ProvenanceCitation, ...]
    notes: Tuple[str, ...] = field(default_factory=tuple)

    def __post_init__(self) -> None:
        if self.intent_mode != OrderIntentMode.PAPER_PROPOSAL_ONLY:
            raise ValueError("Live order proposals are forbidden.")
        if self.model_approved:
            raise ValueError("Model-controlled approval is forbidden; human review is required.")
