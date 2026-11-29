"""Typed domain models, exact Decimal helpers, and canonical proposal hashing."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


MONEY_QUANT = Decimal("0.01")
PRICE_QUANT = Decimal("0.0001")
PCT_QUANT = Decimal("0.01")


def to_decimal(value: Any, field_name: str = "value") -> Decimal:
    """Parse an exact Decimal from str/int/Decimal, rejecting floats to prevent binary drift."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise ValueError(f"{field_name} cannot be a boolean")
    if isinstance(value, float):
        raise ValueError(f"{field_name} must not be float; pass str, int, or Decimal")
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"Invalid decimal for {field_name}: {value!r}") from exc
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return dec


def quantize_money(value: Decimal) -> Decimal:
    return value.quantize(MONEY_QUANT, rounding=ROUND_HALF_EVEN)


def quantize_price(value: Decimal) -> Decimal:
    return value.quantize(PRICE_QUANT, rounding=ROUND_HALF_EVEN)


def quantize_pct(value: Decimal) -> Decimal:
    return value.quantize(PCT_QUANT, rounding=ROUND_HALF_EVEN)


class WorkflowState(str, Enum):
    INIT = "INIT"
    RESEARCH = "RESEARCH"
    PROPOSAL = "PROPOSAL"
    POLICY = "POLICY"
    APPROVAL = "APPROVAL"
    SIMULATED_EXECUTION = "SIMULATED_EXECUTION"
    RECONCILE = "RECONCILE"
    COMPLETED = "COMPLETED"
    REJECTED_POLICY = "REJECTED_POLICY"
    REJECTED_APPROVAL = "REJECTED_APPROVAL"
    EXPIRED_APPROVAL = "EXPIRED_APPROVAL"
    HALTED_BROKER_OUTAGE = "HALTED_BROKER_OUTAGE"
    HALTED_KILL_SWITCH = "HALTED_KILL_SWITCH"
    HALTED_SECURITY_VIOLATION = "HALTED_SECURITY_VIOLATION"
    AMBIGUOUS_RECONCILIATION_REQUIRED = "AMBIGUOUS_RECONCILIATION_REQUIRED"


class TradingMode(str, Enum):
    PAPER = "paper"
    DEMO = "demo"
    LIVE = "live"  # Explicitly represented only so validators can hard-reject it.


class OrderSide(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"


class PrincipalRole(str, Enum):
    RESEARCH_AGENT = "research_agent"
    PLANNER_AGENT = "planner_agent"
    LLM = "llm"
    HUMAN_APPROVER = "human_approver"
    RISK_OFFICER = "risk_officer"
    SYSTEM = "system"


class OrderStatus(str, Enum):
    PENDING_ACK = "PENDING_ACK"
    FILLED_PAPER = "FILLED_PAPER"
    REJECTED_BROKER = "REJECTED_BROKER"
    AMBIGUOUS_TIMEOUT = "AMBIGUOUS_TIMEOUT"
    HALTED_OUTAGE = "HALTED_OUTAGE"
    RECONCILED_FILLED = "RECONCILED_FILLED"
    RECONCILED_NOT_FOUND = "RECONCILED_NOT_FOUND"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True)
class MarketQuote:
    instrument: str
    name: str
    currency: str
    bid: Decimal
    ask: Decimal
    mid: Decimal
    timestamp_utc: str
    provenance: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instrument": self.instrument,
            "name": self.name,
            "currency": self.currency,
            "bid": str(self.bid),
            "ask": str(self.ask),
            "mid": str(self.mid),
            "timestamp_utc": self.timestamp_utc,
            "provenance": self.provenance,
        }


@dataclass(frozen=True)
class ResearchEvidence:
    evidence_id: str
    instrument: str
    source: str
    published_utc: str
    fetched_utc: str
    headline: str
    summary: str
    sentiment_score: Decimal
    confidence: Decimal
    untrusted_external: bool = True
    content_hash: str = ""
    adversarial_flags: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "instrument": self.instrument,
            "source": self.source,
            "published_utc": self.published_utc,
            "fetched_utc": self.fetched_utc,
            "headline": self.headline,
            "summary": self.summary,
            "sentiment_score": str(self.sentiment_score),
            "confidence": str(self.confidence),
            "untrusted_external": self.untrusted_external,
            "content_hash": self.content_hash,
            "adversarial_flags": list(self.adversarial_flags),
        }


@dataclass(frozen=True)
class Position:
    instrument: str
    quantity: Decimal
    avg_cost_gbp: Decimal

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instrument": self.instrument,
            "quantity": str(self.quantity),
            "avg_cost_gbp": str(self.avg_cost_gbp),
        }


@dataclass(frozen=True)
class AccountSnapshot:
    broker_id: str
    account_id: str
    currency: str
    cash_gbp: Decimal
    positions: Tuple[Position, ...]
    timestamp_utc: str
    provenance: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "broker_id": self.broker_id,
            "account_id": self.account_id,
            "currency": self.currency,
            "cash_gbp": str(self.cash_gbp),
            "positions": [p.to_dict() for p in self.positions],
            "timestamp_utc": self.timestamp_utc,
            "provenance": self.provenance,
        }


@dataclass(frozen=True)
class BrokerAccountSpec:
    account_id: str
    currency: str
    mode: TradingMode
    enabled: bool = True


@dataclass(frozen=True)
class BrokerCapability:
    broker_id: str
    display_name: str
    mode: TradingMode
    endpoint: str
    supported_currencies: Tuple[str, ...]
    supported_order_types: Tuple[OrderType, ...]
    supported_instruments: Tuple[str, ...]
    commission_flat_gbp: Decimal
    estimated_spread_bps: Decimal
    lot_size: Decimal
    tick_size: Decimal
    max_order_notional_gbp: Decimal
    accounts: Tuple[BrokerAccountSpec, ...]

    def get_account(self, account_id: str) -> Optional[BrokerAccountSpec]:
        for acc in self.accounts:
            if acc.account_id == account_id:
                return acc
        return None


@dataclass(frozen=True)
class BrokerAllocationOption:
    broker_id: str
    account_id: str
    instrument: str
    side: OrderSide
    quantity: Decimal
    limit_price: Decimal
    currency: str
    gross_notional_gbp: Decimal
    estimated_commission_gbp: Decimal
    estimated_spread_cost_gbp: Decimal
    total_estimated_cost_gbp: Decimal
    post_trade_broker_exposure_pct: Decimal
    post_trade_cash_gbp: Decimal
    eligible: bool
    ineligible_reasons: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "broker_id": self.broker_id,
            "account_id": self.account_id,
            "instrument": self.instrument,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "limit_price": str(self.limit_price),
            "currency": self.currency,
            "gross_notional_gbp": str(self.gross_notional_gbp),
            "estimated_commission_gbp": str(self.estimated_commission_gbp),
            "estimated_spread_cost_gbp": str(self.estimated_spread_cost_gbp),
            "total_estimated_cost_gbp": str(self.total_estimated_cost_gbp),
            "post_trade_broker_exposure_pct": str(self.post_trade_broker_exposure_pct),
            "post_trade_cash_gbp": str(self.post_trade_cash_gbp),
            "eligible": self.eligible,
            "ineligible_reasons": list(self.ineligible_reasons),
        }


@dataclass(frozen=True)
class PaperOrderIntent:
    """Typed, immutable paper order proposal emitted by the planning stage."""

    intent_id: str
    correlation_id: str
    mode: TradingMode
    broker_id: str
    account_id: str
    instrument: str
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    limit_price: Decimal
    currency: str
    proposer_id: str
    proposer_role: PrincipalRole
    created_utc: str
    expires_utc: str
    quote_timestamp_utc: str
    evidence_ids: Tuple[str, ...]
    rationale: str
    config_version: str
    policy_version: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    @property
    def notional_gbp(self) -> Decimal:
        return quantize_money(self.quantity * self.limit_price)

    def canonical_payload(self) -> Dict[str, Any]:
        """Exact fields bound by cryptographic proposal hash and human approval."""
        return {
            "intent_id": self.intent_id,
            "correlation_id": self.correlation_id,
            "mode": self.mode.value,
            "broker_id": self.broker_id,
            "account_id": self.account_id,
            "instrument": self.instrument,
            "side": self.side.value,
            "quantity": str(self.quantity.normalize()),
            "order_type": self.order_type.value,
            "limit_price": str(quantize_price(self.limit_price)),
            "currency": self.currency,
            "proposer_id": self.proposer_id,
            "proposer_role": self.proposer_role.value,
            "created_utc": self.created_utc,
            "expires_utc": self.expires_utc,
            "quote_timestamp_utc": self.quote_timestamp_utc,
            "evidence_ids": sorted(self.evidence_ids),
            "config_version": self.config_version,
            "policy_version": self.policy_version,
        }

    def proposal_hash(self) -> str:
        return compute_proposal_hash(self)

    def to_dict(self) -> Dict[str, Any]:
        data = self.canonical_payload()
        data["rationale"] = self.rationale
        data["notional_gbp"] = str(self.notional_gbp)
        data["proposal_hash"] = self.proposal_hash()
        data["metadata"] = dict(self.metadata)
        return data


def compute_proposal_hash(intent: PaperOrderIntent) -> str:
    """Compute a deterministic SHA-256 digest binding exact order parameters."""
    serialized = json.dumps(
        intent.canonical_payload(),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(serialized).hexdigest()


@dataclass(frozen=True)
class PolicyCheckResult:
    rule_id: str
    passed: bool
    severity: str  # "BLOCK" | "INFO"
    message: str
    measured: Optional[str] = None
    limit: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PolicyDecision:
    intent_id: str
    proposal_hash: str
    correlation_id: str
    policy_version: str
    config_version: str
    evaluated_utc: str
    allowed: bool
    security_violation: bool
    checks: Tuple[PolicyCheckResult, ...]
    summary: str

    def failed_checks(self) -> List[PolicyCheckResult]:
        return [c for c in self.checks if not c.passed]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "proposal_hash": self.proposal_hash,
            "correlation_id": self.correlation_id,
            "policy_version": self.policy_version,
            "config_version": self.config_version,
            "evaluated_utc": self.evaluated_utc,
            "allowed": self.allowed,
            "security_violation": self.security_violation,
            "checks": [c.to_dict() for c in self.checks],
            "summary": self.summary,
        }


@dataclass(frozen=True)
class ApprovalRecord:
    approval_id: str
    intent_id: str
    proposal_hash: str
    correlation_id: str
    broker_id: str
    account_id: str
    instrument: str
    side: OrderSide
    quantity: Decimal
    limit_price: Decimal
    mode: TradingMode
    approved: bool
    approver_id: str
    approver_role: PrincipalRole
    decided_utc: str
    expires_utc: str
    reason: str
    signature: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "approval_id": self.approval_id,
            "intent_id": self.intent_id,
            "proposal_hash": self.proposal_hash,
            "correlation_id": self.correlation_id,
            "broker_id": self.broker_id,
            "account_id": self.account_id,
            "instrument": self.instrument,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "limit_price": str(self.limit_price),
            "mode": self.mode.value,
            "approved": self.approved,
            "approver_id": self.approver_id,
            "approver_role": self.approver_role.value,
            "decided_utc": self.decided_utc,
            "expires_utc": self.expires_utc,
            "reason": self.reason,
            "signature": self.signature,
        }


@dataclass(frozen=True)
class ExecutionReceipt:
    oms_order_id: str
    broker_order_id: Optional[str]
    intent_id: str
    proposal_hash: str
    approval_id: str
    correlation_id: str
    broker_id: str
    account_id: str
    instrument: str
    side: OrderSide
    quantity: Decimal
    fill_price: Optional[Decimal]
    commission_gbp: Decimal
    status: OrderStatus
    submitted_utc: str
    message: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "oms_order_id": self.oms_order_id,
            "broker_order_id": self.broker_order_id,
            "intent_id": self.intent_id,
            "proposal_hash": self.proposal_hash,
            "approval_id": self.approval_id,
            "correlation_id": self.correlation_id,
            "broker_id": self.broker_id,
            "account_id": self.account_id,
            "instrument": self.instrument,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "fill_price": str(self.fill_price) if self.fill_price is not None else None,
            "commission_gbp": str(self.commission_gbp),
            "status": self.status.value,
            "submitted_utc": self.submitted_utc,
            "message": self.message,
        }


@dataclass(frozen=True)
class ReconciliationReport:
    reconciliation_id: str
    oms_order_id: str
    intent_id: str
    correlation_id: str
    broker_id: str
    account_id: str
    reconciled_utc: str
    matched: bool
    oms_status: OrderStatus
    broker_status: str
    expected_position_qty: Decimal
    actual_position_qty: Decimal
    expected_cash_gbp: Decimal
    actual_cash_gbp: Decimal
    discrepancies: Tuple[str, ...] = ()

    def to_dict(self) -> Dict[str, Any]:
        return {
            "reconciliation_id": self.reconciliation_id,
            "oms_order_id": self.oms_order_id,
            "intent_id": self.intent_id,
            "correlation_id": self.correlation_id,
            "broker_id": self.broker_id,
            "account_id": self.account_id,
            "reconciled_utc": self.reconciled_utc,
            "matched": self.matched,
            "oms_status": self.oms_status.value,
            "broker_status": self.broker_status,
            "expected_position_qty": str(self.expected_position_qty),
            "actual_position_qty": str(self.actual_position_qty),
            "expected_cash_gbp": str(self.expected_cash_gbp),
            "actual_cash_gbp": str(self.actual_cash_gbp),
            "discrepancies": list(self.discrepancies),
        }


@dataclass(frozen=True)
class PlatformConfig:
    config_version: str
    policy_version: str
    environment: str
    base_currency: str
    rounding_mode: str
    timezone: str
    max_quote_age_seconds: int
    max_research_age_seconds: int
    approval_ttl_seconds: int
    allowed_approver_roles: Tuple[str, ...]
    forbidden_approver_roles: Tuple[str, ...]
    require_distinct_approver: bool
    max_single_order_notional_gbp: Decimal
    max_instrument_weight_pct: Decimal
    max_broker_exposure_pct: Decimal
    max_gross_exposure_gbp: Decimal
    min_cash_buffer_gbp: Decimal
    max_orders_per_session: int
    network_default_action: str
    allow_external_network: bool
    allowed_hosts: Tuple[str, ...]
    allowed_schemes: Tuple[str, ...]
    permanently_denied_hosts: Tuple[str, ...]
    block_reroute_on_pending: bool
    require_reconcile_before_retry: bool

    @classmethod
    def from_file(cls, path: Path) -> "PlatformConfig":
        raw = json.loads(path.read_text(encoding="utf-8"))
        return cls.from_dict(raw)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "PlatformConfig":
        freshness = raw["freshness"]
        approval = raw["approval"]
        limits = raw["risk_limits"]
        net = raw["network_policy"]
        recon = raw["reconciliation"]
        return cls(
            config_version=raw["config_version"],
            policy_version=raw["policy_version"],
            environment=raw["environment"],
            base_currency=raw["base_currency"],
            rounding_mode=raw["rounding_mode"],
            timezone=raw["timezone"],
            max_quote_age_seconds=int(freshness["max_quote_age_seconds"]),
            max_research_age_seconds=int(freshness["max_research_age_seconds"]),
            approval_ttl_seconds=int(approval["ttl_seconds"]),
            allowed_approver_roles=tuple(approval["allowed_approver_roles"]),
            forbidden_approver_roles=tuple(approval["forbidden_approver_roles"]),
            require_distinct_approver=bool(approval["require_distinct_approver"]),
            max_single_order_notional_gbp=to_decimal(limits["max_single_order_notional_gbp"]),
            max_instrument_weight_pct=to_decimal(limits["max_instrument_weight_pct"]),
            max_broker_exposure_pct=to_decimal(limits["max_broker_exposure_pct"]),
            max_gross_exposure_gbp=to_decimal(limits["max_gross_exposure_gbp"]),
            min_cash_buffer_gbp=to_decimal(limits["min_cash_buffer_gbp"]),
            max_orders_per_session=int(limits["max_orders_per_session"]),
            network_default_action=str(net["default_action"]),
            allow_external_network=bool(net["allow_external_network"]),
            allowed_hosts=tuple(net["allowed_hosts"]),
            allowed_schemes=tuple(net["allowed_schemes"]),
            permanently_denied_hosts=tuple(net["permanently_denied_hosts"]),
            block_reroute_on_pending=bool(recon["block_reroute_on_pending"]),
            require_reconcile_before_retry=bool(recon["require_reconcile_before_retry"]),
        )
