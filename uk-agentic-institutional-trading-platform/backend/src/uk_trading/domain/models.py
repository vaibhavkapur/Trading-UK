"""Shared domain contracts (schema version 1).

These pydantic models are the single source of truth for the JSON Schemas
published under ``contracts/schemas``. Monetary amounts and quantities are
``Decimal`` and serialise as strings across every language boundary; floats
appear only in analytics payloads with documented tolerances.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from uk_trading.domain.hashing import canonical_hash

SCHEMA_VERSION = "1.0.0"


class Contract(BaseModel):
    """Immutable, strict base for every shared contract."""

    model_config = ConfigDict(frozen=True, extra="forbid", validate_assignment=True)

    def canonical_hash(self) -> str:
        return canonical_hash(self)

    @field_validator("*", mode="before")
    @classmethod
    def _reject_naive_datetimes(cls, value: Any) -> Any:
        if isinstance(value, datetime) and value.tzinfo is None:
            raise ValueError("naive datetime; timestamps must be UTC-aware")
        return value

    @field_validator("*", mode="after")
    @classmethod
    def _normalise_utc(cls, value: Any) -> Any:
        if isinstance(value, datetime):
            return value.astimezone(timezone.utc)
        return value


# --------------------------------------------------------------------------
# Enumerations
# --------------------------------------------------------------------------


class Mode(str, Enum):
    OFFLINE_SIMULATION = "OFFLINE_SIMULATION"


class AssetClass(str, Enum):
    EQUITY = "EQUITY"
    ETF = "ETF"
    GILT = "GILT"
    FX = "FX"
    OPTION = "OPTION"
    METAL_FORWARD = "METAL_FORWARD"
    CFD = "CFD"
    SPREAD_BET = "SPREAD_BET"
    CASH = "CASH"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class OrderStatus(str, Enum):
    PENDING_SUBMIT = "PENDING_SUBMIT"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    UNKNOWN = "UNKNOWN"


class WorkflowState(str, Enum):
    RESEARCHING = "RESEARCHING"
    PROPOSED = "PROPOSED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    APPROVED = "APPROVED"
    SUBMITTED = "SUBMITTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    UNKNOWN = "UNKNOWN"
    RECONCILED = "RECONCILED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    FAILED = "FAILED"


class IntegrationStatus(str, Enum):
    PLANNED = "planned"
    FIXTURE_VERIFIED = "fixture-verified"
    DEMO_VERIFIED = "demo-verified"
    BLOCKED = "blocked"
    UNSUPPORTED = "unsupported"


class DataQuality(str, Enum):
    OK = "OK"
    STALE = "STALE"
    INDICATIVE = "INDICATIVE"
    MISSING = "MISSING"


class PolicyResult(str, Enum):
    PASS = "PASS"
    DENY = "DENY"


class ApprovalDecision(str, Enum):
    APPROVE = "APPROVE"
    REJECT = "REJECT"


class Role(str, Enum):
    RESEARCHER = "researcher"
    TRADER = "trader"
    APPROVER = "approver"
    RISK_ADMIN = "risk_admin"
    REVIEWER = "reviewer"
    AGENT = "agent"
    EXECUTION_SERVICE = "execution_service"


class CaseStatus(str, Enum):
    OPEN = "OPEN"
    UNDER_REVIEW = "UNDER_REVIEW"
    CLOSED_NO_ACTION = "CLOSED_NO_ACTION"
    ESCALATED = "ESCALATED"


# --------------------------------------------------------------------------
# Reference and market data
# --------------------------------------------------------------------------


class Provenance(Contract):
    source_id: str
    synthetic: bool = True
    dataset_hash: Optional[str] = None
    note: Optional[str] = None


class Instrument(Contract):
    instrument_id: str
    symbol: str
    name: str
    asset_class: AssetClass
    venue_ids: Dict[str, str] = Field(default_factory=dict, description="venue or broker id -> product id")
    quote_unit: str = Field(description="unit prices are quoted in, e.g. GBX, GBP, USD, or a pair like GBP/USD")
    settlement_currency: str
    tick_size: Decimal
    lot_size: Decimal
    multiplier: Decimal = Decimal("1")
    expiry: Optional[date] = None
    calendar: str = "XLON-SYNTHETIC-2026"
    provenance: Provenance

    @model_validator(mode="after")
    def _positive_sizes(self) -> "Instrument":
        if self.tick_size <= 0 or self.lot_size <= 0 or self.multiplier <= 0:
            raise ValueError("tick_size, lot_size and multiplier must be positive")
        return self


class Quote(Contract):
    instrument_id: str
    bid: Optional[Decimal] = None
    ask: Optional[Decimal] = None
    last: Optional[Decimal] = None
    quote_unit: str
    source_time: datetime
    received_time: datetime
    as_of: datetime
    quality: DataQuality = DataQuality.OK
    source_id: str
    executable: bool = False

    @model_validator(mode="after")
    def _not_crossed(self) -> "Quote":
        if self.bid is not None and self.ask is not None and self.bid > self.ask:
            raise ValueError("crossed quote: bid > ask")
        return self

    @property
    def mid(self) -> Optional[Decimal]:
        if self.bid is None or self.ask is None:
            return None
        return (self.bid + self.ask) / Decimal("2")


class FXRate(Contract):
    base: str
    quote: str
    bid: Optional[Decimal] = None
    ask: Optional[Decimal] = None
    mid: Decimal = Field(description="units of quote currency per one unit of base currency")
    timestamp: datetime
    source_id: str
    triangulation_path: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _valid(self) -> "FXRate":
        if self.base == self.quote:
            raise ValueError("FX rate must have distinct currencies")
        if self.mid <= 0:
            raise ValueError("FX mid must be positive")
        return self


class MarketSnapshot(Contract):
    snapshot_id: str
    as_of: datetime
    quotes: List[Quote]
    fx_rates: List[FXRate]
    snapshot_hash: str
    provenance: Provenance


class BrokerCapabilities(Contract):
    broker_id: str
    account_alias: str
    mode: Mode = Mode.OFFLINE_SIMULATION
    asset_classes: List[AssetClass]
    venues: List[str]
    order_types: List[OrderType]
    supports_partial_fills: bool = True
    supports_streaming: bool = False
    constraints: Dict[str, str] = Field(default_factory=dict)
    unsupported: List[str] = Field(default_factory=list, description="explicitly unsupported capabilities")
    verification_status: IntegrationStatus = IntegrationStatus.FIXTURE_VERIFIED


# --------------------------------------------------------------------------
# Research
# --------------------------------------------------------------------------


class ResearchEvidence(Contract):
    evidence_id: str
    source_ref: str
    effective_time: datetime
    availability_time: datetime
    retrieval_time: datetime
    checksum: str
    claims: List[str]
    limitations: List[str] = Field(default_factory=list)
    kind: str = Field(default="observed", description="observed | assumption | interpretation")
    payload: Dict[str, Any] = Field(default_factory=dict)


class StrategyRun(Contract):
    run_id: str
    strategy: str
    project: str
    universe: List[str]
    dataset_hash: str
    code_revision: str
    parameters: Dict[str, Any]
    seed: int
    train_start: Optional[date] = None
    train_end: Optional[date] = None
    test_start: Optional[date] = None
    test_end: Optional[date] = None
    cost_model: Dict[str, Any] = Field(default_factory=dict)
    results: Dict[str, Any]
    assumptions: List[str] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)
    fingerprint: str


class TradeIntent(Contract):
    intent_id: str
    user_id: str
    account_id: str
    portfolio_id: str
    objective: str
    allowed_asset_classes: List[AssetClass]
    constraints: Dict[str, Any] = Field(default_factory=dict)
    horizon: str = "1D"
    snapshot_id: str
    correlation_id: str


# --------------------------------------------------------------------------
# Proposal, policy, approval
# --------------------------------------------------------------------------


class OrderLeg(Contract):
    leg_id: str
    instrument_id: str
    side: Side
    quantity: Decimal
    order_type: OrderType
    limit_price: Optional[Decimal] = None
    quote_unit: str
    settlement_currency: str

    @model_validator(mode="after")
    def _valid(self) -> "OrderLeg":
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if self.order_type == OrderType.LIMIT and (self.limit_price is None or self.limit_price <= 0):
            raise ValueError("limit orders require a positive limit_price")
        return self


class RoutingEnvelope(Contract):
    eligible_venues: List[str]
    eligible_brokers: List[str]
    max_quantity: Decimal
    max_notional_base: Decimal
    max_cost_base: Decimal
    limit_price_bound: Optional[Decimal] = None
    expires_at: datetime


class OrderProposal(Contract):
    proposal_id: str
    version: int = 1
    account_id: str
    portfolio_id: str
    proposer_id: str
    created_at: datetime
    expires_at: datetime
    snapshot_id: str
    snapshot_hash: str
    legs: List[OrderLeg]
    evidence_ids: List[str]
    estimated_notional_base: Decimal
    estimated_costs_base: Decimal
    policy_version: str
    routing_envelope: RoutingEnvelope
    rationale: str
    assumptions: List[str] = Field(default_factory=list)
    correlation_id: str
    mode: Mode = Mode.OFFLINE_SIMULATION

    @model_validator(mode="after")
    def _has_legs(self) -> "OrderProposal":
        if not self.legs:
            raise ValueError("a proposal needs at least one leg")
        return self

    def proposal_hash(self) -> str:
        """Canonical hash over every term; any change invalidates approvals."""
        return canonical_hash(self)


class RuleFinding(Contract):
    rule_id: str
    passed: bool
    reason_code: str
    message: str
    observed: Optional[str] = None
    limit: Optional[str] = None


class PolicyDecision(Contract):
    decision_id: str
    proposal_id: str
    proposal_hash: str
    result: PolicyResult
    findings: List[RuleFinding]
    reason_codes: List[str]
    policy_version: str
    input_versions: Dict[str, str]
    reservation_ids: List[str] = Field(default_factory=list)
    decided_at: datetime
    expires_at: datetime
    reviewer_requirements: List[str] = Field(default_factory=lambda: ["independent-approver"])
    stage: str = Field(default="proposal", description="proposal | pre-submission")


class Approval(Contract):
    approval_id: str
    proposal_id: str
    proposal_hash: str
    approver_id: str
    approver_role: Role
    decision: ApprovalDecision
    nonce: str
    decided_at: datetime
    expires_at: datetime
    note: Optional[str] = None

    @model_validator(mode="after")
    def _human_only(self) -> "Approval":
        if self.approver_role in (Role.AGENT, Role.EXECUTION_SERVICE):
            raise ValueError("approvals are never model- or service-generated")
        return self


# --------------------------------------------------------------------------
# Orders and execution
# --------------------------------------------------------------------------


class Order(Contract):
    order_id: str
    client_order_id: str
    proposal_id: str
    leg_id: str
    parent_order_id: Optional[str] = None
    account_id: str
    portfolio_id: str
    broker_id: str
    venue_id: str
    instrument_id: str
    side: Side
    quantity: Decimal
    order_type: OrderType
    limit_price: Optional[Decimal] = None
    quote_unit: str
    settlement_currency: str
    status: OrderStatus = OrderStatus.PENDING_SUBMIT
    filled_quantity: Decimal = Decimal("0")
    version: int = 1
    reconciled: bool = False
    created_at: datetime
    correlation_id: str

    @property
    def remaining_quantity(self) -> Decimal:
        return self.quantity - self.filled_quantity


class ExecutionReport(Contract):
    exec_id: str
    order_id: str
    client_order_id: str
    broker_id: str
    venue_id: str
    sequence: int
    exec_type: str = Field(description="NEW | PARTIAL_FILL | FILL | CANCELLED | REJECTED")
    last_quantity: Decimal = Decimal("0")
    last_price: Optional[Decimal] = None
    cumulative_quantity: Decimal = Decimal("0")
    leaves_quantity: Decimal = Decimal("0")
    quote_unit: str
    fee_amount: Decimal = Decimal("0")
    fee_currency: str
    settlement_currency: str
    executed_at: datetime
    reject_reason: Optional[str] = None
    source: str = Field(description="adapter/sibling that produced the raw report")


class Fill(Contract):
    fill_id: str
    exec_id: str
    order_id: str
    instrument_id: str
    side: Side
    quantity: Decimal
    price: Decimal
    quote_unit: str
    gross_amount: Decimal = Field(description="in settlement currency")
    fee_amount: Decimal
    fee_currency: str
    settlement_currency: str
    executed_at: datetime
    venue_id: str
    broker_id: str


class Posting(Contract):
    account: str
    currency: str
    amount: Decimal = Field(description="signed: debit positive, credit negative")


class JournalEntry(Contract):
    entry_id: str
    posting_id: str = Field(description="unique idempotency key, e.g. fill:<fill_id>")
    effective_time: datetime
    description: str
    postings: List[Posting]
    fill_ref: Optional[str] = None
    valuation: Dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _balanced_per_currency(self) -> "JournalEntry":
        totals: Dict[str, Decimal] = {}
        for posting in self.postings:
            totals[posting.currency] = totals.get(posting.currency, Decimal("0")) + posting.amount
        unbalanced = {ccy: str(total) for ccy, total in totals.items() if total != 0}
        if unbalanced:
            raise ValueError(f"journal entry does not balance per currency: {unbalanced}")
        return self


class Position(Contract):
    instrument_id: str
    asset_class: AssetClass
    quantity: Decimal
    average_cost: Decimal = Field(description="per unit, in settlement currency")
    cost_basis: Decimal
    settlement_currency: str
    market_price: Optional[Decimal] = None
    quote_unit: Optional[str] = None
    market_value_native: Optional[Decimal] = None
    market_value_base: Optional[Decimal] = None
    unrealised_pnl_base: Optional[Decimal] = None
    exposure_base: Optional[Decimal] = Field(default=None, description="notional exposure (derivatives differ from market value)")
    valuation_status: DataQuality = DataQuality.OK


class CashBalance(Contract):
    currency: str
    amount: Decimal
    reserved: Decimal = Decimal("0")
    amount_base: Optional[Decimal] = None


class PortfolioSnapshot(Contract):
    snapshot_id: str
    portfolio_id: str
    account_id: str
    as_of: datetime
    base_currency: str
    positions: List[Position]
    cash: List[CashBalance]
    pending_exposure_base: Decimal
    nav_base: Optional[Decimal]
    realised_pnl_base: Decimal = Decimal("0")
    fees_base: Decimal = Decimal("0")
    valuation_policy: str
    market_snapshot_id: str
    fx_refs: List[str] = Field(default_factory=list)
    complete: bool
    missing_inputs: List[str] = Field(default_factory=list)
    journal_entries: int = 0


class RiskReport(Contract):
    report_id: str
    portfolio_snapshot_id: str
    model: str
    model_version: str
    horizon_days: int
    confidence: float
    exposures: Dict[str, Any]
    var_base: Optional[Decimal]
    scenarios: List[Dict[str, Any]]
    concentration: Dict[str, Any]
    assumptions: List[str]
    missing_inputs: List[str]
    complete: bool
    created_at: datetime


class SurveillanceCase(Contract):
    case_id: str
    rule_id: str
    rule_version: str
    indicator: str
    event_refs: List[str]
    evidence_hash: str
    status: CaseStatus = CaseStatus.OPEN
    disposition: Optional[str] = None
    reviewer_id: Optional[str] = None
    review_note: Optional[str] = None
    created_at: datetime
    summary: Dict[str, Any] = Field(default_factory=dict)
    disclaimer: str = "Review flag only; not a finding of unlawful conduct."


class TCAReport(Contract):
    report_id: str
    parent_order_id: str
    child_order_ids: List[str]
    side: Side
    arrival_price: Decimal
    arrival_time: datetime
    quote_unit: str
    filled_quantity: Decimal
    ordered_quantity: Decimal
    average_fill_price: Optional[Decimal]
    implementation_shortfall_bps: Optional[Decimal]
    shortfall_amount: Optional[Decimal] = Field(description="settlement currency; positive = cost")
    fee_amount: Decimal
    fee_currency: str
    total_cost_base: Optional[Decimal]
    fx_rate_to_base: Optional[Decimal]
    sign_convention: str = "positive = cost to the portfolio (buy above arrival, sell below arrival)"
    limitations: List[str] = Field(default_factory=list)
    attribution: Dict[str, Any] = Field(default_factory=dict)


class AuditEvent(Contract):
    sequence: int
    event_id: str
    correlation_id: str
    causation_id: Optional[str]
    actor: str
    actor_role: str
    action: str
    object_type: str
    object_id: str
    object_version: int
    outcome: str
    timestamp: datetime
    payload_hash: str
    payload: Dict[str, Any]
    prev_hash: str
    integrity_hash: str


class EventEnvelope(Contract):
    schema_version: str = SCHEMA_VERSION
    event_id: str
    event_type: str
    aggregate_id: str
    aggregate_version: int
    occurred_at: datetime
    recorded_at: datetime
    correlation_id: str
    causation_id: Optional[str] = None
    mode: Mode = Mode.OFFLINE_SIMULATION
    payload: Dict[str, Any]

    @model_validator(mode="after")
    def _valid(self) -> "EventEnvelope":
        if self.aggregate_version < 1:
            raise ValueError("aggregate_version starts at 1")
        return self


# --------------------------------------------------------------------------
# Integration registry
# --------------------------------------------------------------------------


class AdapterEvidence(Contract):
    """Proof that an adapter invoked real sibling code and what it returned."""

    project_number: int
    project_dir: str
    capability: str
    status: IntegrationStatus
    transport: str
    invoked: List[str] = Field(description="sibling modules/functions or fixed commands actually invoked")
    proof: str = Field(description="the plan's required proof this evidence demonstrates")
    summary: Dict[str, Any]
    output_sha256: str
    limitations: List[str] = Field(default_factory=list)
    blockers: List[str] = Field(default_factory=list)


class CapabilityDescriptor(Contract):
    project_number: int
    project_dir: str
    capability: str
    responsibility: str
    language: str
    transport: str
    supported_modes: List[Mode] = Field(default_factory=lambda: [Mode.OFFLINE_SIMULATION])
    status: IntegrationStatus
    operations: List[str]
    limitations: List[str] = Field(default_factory=list)


CONTRACT_MODELS = {
    "Instrument": Instrument,
    "Quote": Quote,
    "FXRate": FXRate,
    "MarketSnapshot": MarketSnapshot,
    "BrokerCapabilities": BrokerCapabilities,
    "ResearchEvidence": ResearchEvidence,
    "StrategyRun": StrategyRun,
    "TradeIntent": TradeIntent,
    "OrderProposal": OrderProposal,
    "PolicyDecision": PolicyDecision,
    "Approval": Approval,
    "Order": Order,
    "ExecutionReport": ExecutionReport,
    "Fill": Fill,
    "JournalEntry": JournalEntry,
    "PortfolioSnapshot": PortfolioSnapshot,
    "RiskReport": RiskReport,
    "SurveillanceCase": SurveillanceCase,
    "TCAReport": TCAReport,
    "AuditEvent": AuditEvent,
    "EventEnvelope": EventEnvelope,
    "AdapterEvidence": AdapterEvidence,
    "CapabilityDescriptor": CapabilityDescriptor,
}
