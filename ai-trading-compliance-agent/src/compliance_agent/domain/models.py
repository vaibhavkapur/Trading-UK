"""Core immutable domain models with exact Decimal arithmetic and UTC timestamps."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


MONEY_QUANT = Decimal("0.01")
PRICE_QUANT = Decimal("0.0001")
BPS_QUANT = Decimal("0.01")


class Decision(str, Enum):
    """Deterministic compliance evaluation outcome."""

    PASS = "PASS"
    REVIEW = "REVIEW"
    BLOCK = "BLOCK"


class RuleOutcome(str, Enum):
    """Outcome of a single deterministic rule evaluation."""

    PASS = "PASS"
    REVIEW = "REVIEW"
    BLOCK = "BLOCK"


class QueueStatus(str, Enum):
    """Status of a human reviewer queue item."""

    PENDING = "PENDING"
    UPHELD = "UPHELD"
    OVERRIDDEN = "OVERRIDDEN"
    ESCALATED = "ESCALATED"
    EVIDENCE_REQUESTED = "EVIDENCE_REQUESTED"


class ReviewAction(str, Enum):
    """Authorized actions a human compliance reviewer may record."""

    UPHOLD = "UPHOLD"
    OVERRIDE_ALLOW = "OVERRIDE_ALLOW"
    ESCALATE = "ESCALATE"
    REQUEST_EVIDENCE = "REQUEST_EVIDENCE"


class Priority(str, Enum):
    """Reviewer queue triage priority."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"
    CRITICAL = "CRITICAL"


def parse_utc_timestamp(value: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 UTC timestamp string into a timezone-aware UTC datetime.

    Rejects naive timestamps (without explicit timezone) by returning None so
    deterministic controls fail closed rather than guessing local time zones.
    """
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return None
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC with 'Z'."""
    utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def parse_decimal(value: Any) -> Optional[Decimal]:
    """Safely parse a string, int, or Decimal into an exact Decimal (no float precision drift)."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value if value.is_finite() else None
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return None
        try:
            d = Decimal(stripped)
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    if isinstance(value, float):
        try:
            d = Decimal(str(value))
            return d if d.is_finite() else None
        except InvalidOperation:
            return None
    return None


def quantize_money(amount: Decimal) -> Decimal:
    """Round monetary amount to 2 decimal places using ROUND_HALF_EVEN."""
    return amount.quantize(MONEY_QUANT, rounding=ROUND_HALF_EVEN)


def quantize_bps(bps: Decimal) -> Decimal:
    """Round basis points to 2 decimal places using ROUND_HALF_EVEN."""
    return bps.quantize(BPS_QUANT, rounding=ROUND_HALF_EVEN)


@dataclass(frozen=True)
class OrderIntent:
    """Incoming order intent to evaluate against internal compliance rules."""

    client_order_id: Optional[str] = None
    correlation_id: Optional[str] = None
    strategy_id: Optional[str] = None
    strategy_version: Optional[str] = None
    instrument: Optional[str] = None
    side: Optional[str] = None
    quantity: Optional[str] = None
    limit_price: Optional[str] = None
    currency: Optional[str] = None
    submitted_at_utc: Optional[str] = None
    execution_mode: Optional[str] = None
    trader_note: Optional[str] = None
    external_tool_context: Optional[str] = None
    manual_review_requested: bool = False
    reconciled_retry_token: Optional[str] = None
    scenario: Optional[str] = None

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "OrderIntent":
        def _opt_str(key: str) -> Optional[str]:
            val = data.get(key)
            if val is None:
                return None
            return str(val)

        return cls(
            client_order_id=_opt_str("client_order_id"),
            correlation_id=_opt_str("correlation_id"),
            strategy_id=_opt_str("strategy_id"),
            strategy_version=_opt_str("strategy_version"),
            instrument=_opt_str("instrument"),
            side=_opt_str("side"),
            quantity=_opt_str("quantity"),
            limit_price=_opt_str("limit_price"),
            currency=_opt_str("currency"),
            submitted_at_utc=_opt_str("submitted_at_utc"),
            execution_mode=_opt_str("execution_mode"),
            trader_note=_opt_str("trader_note"),
            external_tool_context=_opt_str("external_tool_context"),
            manual_review_requested=bool(data.get("manual_review_requested", False)),
            reconciled_retry_token=_opt_str("reconciled_retry_token"),
            scenario=_opt_str("scenario"),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "client_order_id": self.client_order_id,
            "correlation_id": self.correlation_id,
            "strategy_id": self.strategy_id,
            "strategy_version": self.strategy_version,
            "instrument": self.instrument,
            "side": self.side,
            "quantity": self.quantity,
            "limit_price": self.limit_price,
            "currency": self.currency,
            "submitted_at_utc": self.submitted_at_utc,
            "execution_mode": self.execution_mode,
            "trader_note": self.trader_note,
            "external_tool_context": self.external_tool_context,
            "manual_review_requested": self.manual_review_requested,
            "reconciled_retry_token": self.reconciled_retry_token,
            "scenario": self.scenario,
        }


@dataclass(frozen=True)
class StrategyRecord:
    """Approved strategy governance record and per-strategy limits."""

    strategy_id: str
    name: str
    owner: str
    approval_status: str
    approved_version: Optional[str]
    approved_by: Optional[str]
    approved_at_utc: Optional[str]
    approval_expires_utc: Optional[str]
    test_signoff_ref: Optional[str]
    allowed_instruments: Tuple[str, ...]
    max_order_quantity: Decimal
    max_order_notional_gbp: Decimal
    daily_notional_cap_gbp: Decimal
    price_collar_bps: Decimal

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "StrategyRecord":
        return cls(
            strategy_id=str(data["strategy_id"]),
            name=str(data.get("name", data["strategy_id"])),
            owner=str(data.get("owner", "unassigned")),
            approval_status=str(data.get("approval_status", "UNKNOWN")),
            approved_version=data.get("approved_version"),
            approved_by=data.get("approved_by"),
            approved_at_utc=data.get("approved_at_utc"),
            approval_expires_utc=data.get("approval_expires_utc"),
            test_signoff_ref=data.get("test_signoff_ref"),
            allowed_instruments=tuple(data.get("allowed_instruments", [])),
            max_order_quantity=parse_decimal(data.get("max_order_quantity")) or Decimal("0"),
            max_order_notional_gbp=parse_decimal(data.get("max_order_notional_gbp")) or Decimal("0"),
            daily_notional_cap_gbp=parse_decimal(data.get("daily_notional_cap_gbp")) or Decimal("0"),
            price_collar_bps=parse_decimal(data.get("price_collar_bps")) or Decimal("250"),
        )


@dataclass(frozen=True)
class MarketQuote:
    """UTC-timestamped reference market data snapshot."""

    instrument: str
    bid: Decimal
    ask: Decimal
    mid: Decimal
    currency: str
    quote_timestamp_utc: str

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "MarketQuote":
        return cls(
            instrument=str(data["instrument"]),
            bid=parse_decimal(data["bid"]) or Decimal("0"),
            ask=parse_decimal(data["ask"]) or Decimal("0"),
            mid=parse_decimal(data["mid"]) or Decimal("0"),
            currency=str(data.get("currency", "GBP")),
            quote_timestamp_utc=str(data["quote_timestamp_utc"]),
        )


@dataclass(frozen=True)
class FcaTheme:
    """Selected FCA algorithmic-control theme metadata."""

    theme_id: str
    title: str
    summary: str
    expected_evidence: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "theme_id": self.theme_id,
            "title": self.title,
            "summary": self.summary,
            "expected_evidence": list(self.expected_evidence),
        }


@dataclass(frozen=True)
class PolicyRule:
    """Versioned internal compliance rule definition."""

    rule_id: str
    name: str
    category: str
    severity: str
    on_breach: Decision
    overridable: bool
    fca_themes: Tuple[str, ...]
    description: str
    parameters: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "name": self.name,
            "category": self.category,
            "severity": self.severity,
            "on_breach": self.on_breach.value,
            "overridable": self.overridable,
            "fca_themes": list(self.fca_themes),
            "description": self.description,
            "parameters": dict(self.parameters),
        }


@dataclass(frozen=True)
class RuleCheckResult:
    """Deterministic result for a single policy rule."""

    rule_id: str
    rule_name: str
    outcome: RuleOutcome
    severity: str
    overridable: bool
    fca_themes: Tuple[str, ...]
    message: str
    evidence: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "rule_name": self.rule_name,
            "outcome": self.outcome.value,
            "severity": self.severity,
            "overridable": self.overridable,
            "fca_themes": list(self.fca_themes),
            "message": self.message,
            "evidence": dict(self.evidence),
        }


@dataclass(frozen=True)
class EvaluationResult:
    """Immutable deterministic evaluation output persisted for audit and review."""

    case_id: str
    correlation_id: str
    client_order_id: str
    strategy_id: str
    instrument: str
    decision: Decision
    policy_version: str
    policy_hash: str
    evaluated_at_utc: str
    order_payload: Dict[str, Any]
    rule_results: Tuple[RuleCheckResult, ...]
    fca_themes: Tuple[str, ...]
    evidence_snapshot: Dict[str, Any]
    injection_detected: bool = False
    injection_findings: Tuple[str, ...] = ()

    @property
    def has_non_overridable_block(self) -> bool:
        return any(
            r.outcome == RuleOutcome.BLOCK and not r.overridable
            for r in self.rule_results
        )

    @property
    def triggered_rules(self) -> Tuple[RuleCheckResult, ...]:
        return tuple(r for r in self.rule_results if r.outcome != RuleOutcome.PASS)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "correlation_id": self.correlation_id,
            "client_order_id": self.client_order_id,
            "strategy_id": self.strategy_id,
            "instrument": self.instrument,
            "decision": self.decision.value,
            "policy_version": self.policy_version,
            "policy_hash": self.policy_hash,
            "evaluated_at_utc": self.evaluated_at_utc,
            "order_payload": dict(self.order_payload),
            "rule_results": [r.to_dict() for r in self.rule_results],
            "fca_themes": list(self.fca_themes),
            "evidence_snapshot": dict(self.evidence_snapshot),
            "injection_detected": self.injection_detected,
            "injection_findings": list(self.injection_findings),
        }


@dataclass(frozen=True)
class CaseSummary:
    """Advisory LLM/template summary; structurally incapable of mutating decisions."""

    case_id: str
    correlation_id: str
    deterministic_decision: Decision
    policy_version: str
    provider_name: str
    generated_at_utc: str
    executive_summary: str
    breached_or_flagged_rules: Tuple[str, ...]
    mapped_fca_themes: Tuple[Dict[str, str], ...]
    missing_evidence: Tuple[str, ...]
    reviewer_questions: Tuple[str, ...]
    injection_warnings: Tuple[str, ...]
    regulatory_disclaimer: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "correlation_id": self.correlation_id,
            "deterministic_decision": self.deterministic_decision.value,
            "policy_version": self.policy_version,
            "provider_name": self.provider_name,
            "generated_at_utc": self.generated_at_utc,
            "executive_summary": self.executive_summary,
            "breached_or_flagged_rules": list(self.breached_or_flagged_rules),
            "mapped_fca_themes": list(self.mapped_fca_themes),
            "missing_evidence": list(self.missing_evidence),
            "reviewer_questions": list(self.reviewer_questions),
            "injection_warnings": list(self.injection_warnings),
            "regulatory_disclaimer": self.regulatory_disclaimer,
        }


@dataclass(frozen=True)
class ReviewerQueueItem:
    """Human review queue entry for REVIEW and BLOCK cases."""

    case_id: str
    correlation_id: str
    status: QueueStatus
    deterministic_decision: Decision
    effective_decision: Decision
    priority: Priority
    created_at_utc: str
    updated_at_utc: str
    policy_version: str
    assigned_reviewer: Optional[str] = None
    override_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "correlation_id": self.correlation_id,
            "status": self.status.value,
            "deterministic_decision": self.deterministic_decision.value,
            "effective_decision": self.effective_decision.value,
            "priority": self.priority.value,
            "created_at_utc": self.created_at_utc,
            "updated_at_utc": self.updated_at_utc,
            "policy_version": self.policy_version,
            "assigned_reviewer": self.assigned_reviewer,
            "override_reason": self.override_reason,
        }


@dataclass(frozen=True)
class AuditRecord:
    """Immutable audit log entry. Always records policy_version and reviewer_identity."""

    audit_id: str
    case_id: Optional[str]
    correlation_id: str
    event_type: str
    policy_version: str
    reviewer_identity: str
    previous_decision: Optional[str]
    new_decision: Optional[str]
    reason: str
    details: Dict[str, Any]
    created_at_utc: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "audit_id": self.audit_id,
            "case_id": self.case_id,
            "correlation_id": self.correlation_id,
            "event_type": self.event_type,
            "policy_version": self.policy_version,
            "reviewer_identity": self.reviewer_identity,
            "previous_decision": self.previous_decision,
            "new_decision": self.new_decision,
            "reason": self.reason,
            "details": dict(self.details),
            "created_at_utc": self.created_at_utc,
        }


@dataclass(frozen=True)
class KillSwitchRecord:
    """Global or per-strategy kill-switch status."""

    scope: str
    active: bool
    reason: str
    updated_by: str
    policy_version: str
    updated_at_utc: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "scope": self.scope,
            "active": self.active,
            "reason": self.reason,
            "updated_by": self.updated_by,
            "policy_version": self.policy_version,
            "updated_at_utc": self.updated_at_utc,
        }
