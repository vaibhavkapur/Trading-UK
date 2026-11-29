"""Domain models with exact Decimal arithmetic and UTC timestamp semantics.

All surveillance outputs represent observable indicators flagged for human
review — never determinations of proven market abuse or regulatory misconduct.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from enum import Enum
import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple


PRICE_QUANTUM = Decimal("0.0001")
QTY_QUANTUM = Decimal("0.0001")
NOTIONAL_QUANTUM = Decimal("0.01")
RATIO_QUANTUM = Decimal("0.000001")
SCORE_QUANTUM = Decimal("0.01")
STAT_TOLERANCE = Decimal("0.000001")

INDICATOR_DISCLAIMER = (
    "SURVEILLANCE INDICATOR ONLY — NOT CONFIRMED MISCONDUCT. "
    "This record flags an observable order-flow pattern for human compliance review "
    "and does not constitute a determination of market abuse, intent, or regulatory breach."
)


def to_decimal(
    value: Any,
    quantum: Optional[Decimal] = None,
    rounding: str = ROUND_HALF_EVEN,
) -> Decimal:
    """Parse exact numeric value into Decimal without binary-float drift."""
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, int):
        dec = Decimal(value)
    elif isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            raise ValueError("Cannot parse empty string as Decimal")
        try:
            dec = Decimal(stripped)
        except InvalidOperation as exc:
            raise ValueError(f"Invalid decimal string: {value!r}") from exc
    elif isinstance(value, float):
        dec = Decimal(str(value))
    else:
        raise TypeError(f"Unsupported type for Decimal conversion: {type(value).__name__}")

    if not dec.is_finite():
        raise ValueError(f"Non-finite decimal value is not permitted: {value!r}")
    if quantum is not None:
        return dec.quantize(quantum, rounding=rounding)
    return dec


def parse_utc_timestamp(value: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Timestamp must be a non-empty ISO-8601 string")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError(
            f"Naive timestamp rejected ({value!r}); explicit UTC ('Z' or '+00:00') required"
        )
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """Serialize a UTC datetime to canonical ISO-8601 microsecond format."""
    if dt.tzinfo is None:
        raise ValueError("Cannot format naive datetime as UTC")
    utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def pseudonymize_token(raw_value: Optional[str], salt: str = "offline-surveillance-v1") -> Optional[str]:
    """Deterministic one-way pseudonymization for safe export when enabled."""
    if raw_value is None or raw_value == "":
        return None
    digest = hashlib.sha256(f"{salt}:{raw_value}".encode("utf-8")).hexdigest()[:12]
    return f"PSEUDO-{digest.upper()}"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class EventType(str, Enum):
    NEW_ORDER = "NEW_ORDER"
    ACK = "ACK"
    REPLACE = "REPLACE"
    CANCEL = "CANCEL"
    PARTIAL_FILL = "PARTIAL_FILL"
    FILL = "FILL"
    REJECT = "REJECT"
    EXPIRE = "EXPIRE"


class OrderStatus(str, Enum):
    PENDING_NEW = "PENDING_NEW"
    OPEN = "OPEN"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELED = "CANCELED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"


class IndicatorType(str, Enum):
    UNUSUAL_CANCELLATION_RATIO = "IND-UCR-01"
    POTENTIAL_SELF_TRADING = "IND-PST-02"
    LAYERING_LIKE_PATTERN = "IND-LAY-03"


class AlertSeverity(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class CaseStatus(str, Enum):
    OPEN = "OPEN"
    IN_REVIEW = "IN_REVIEW"
    CLOSED = "CLOSED"


class ReviewDisposition(str, Enum):
    UNREVIEWED = "UNREVIEWED"
    BENIGN_FALSE_POSITIVE = "BENIGN_FALSE_POSITIVE"
    BENIGN_MARKET_MAKING = "BENIGN_MARKET_MAKING"
    DATA_QUALITY_ARTIFACT = "DATA_QUALITY_ARTIFACT"
    NEEDS_ADDITIONAL_CONTEXT = "NEEDS_ADDITIONAL_CONTEXT"
    ESCALATED_FOR_COMPLIANCE_REVIEW = "ESCALATED_FOR_COMPLIANCE_REVIEW"


@dataclass(frozen=True)
class OrderEvent:
    """Normalized, immutable order lifecycle event."""

    event_id: str
    correlation_id: str
    event_ts_utc: datetime
    ingest_ts_utc: datetime
    venue: str
    venue_seq: int
    instrument: str
    order_id: str
    event_type: EventType
    side: Side
    quantity: Decimal
    price: Decimal
    currency: str = "GBP"
    account_id: Optional[str] = None
    trader_id: Optional[str] = None
    beneficial_owner_id: Optional[str] = None
    desk_id: Optional[str] = None
    algo_id: Optional[str] = None
    participant_role: str = "AGENCY"
    counterparty_order_id: Optional[str] = None
    execution_id: Optional[str] = None
    cancel_reason: Optional[str] = None
    scenario_id: Optional[str] = None
    source_system: str = "SYNTHETIC_FIXTURE"

    def missing_identifier_fields(self) -> Tuple[str, ...]:
        missing: List[str] = []
        for name in ("account_id", "trader_id", "beneficial_owner_id"):
            val = getattr(self, name)
            if val is None or not str(val).strip():
                missing.append(name)
        return tuple(missing)

    def entity_key(self) -> str:
        """Primary grouping key for windowed surveillance features."""
        for candidate in (self.account_id, self.beneficial_owner_id, self.trader_id, self.algo_id):
            if candidate and candidate.strip():
                return candidate.strip()
        return f"UNKNOWN_ENTITY:{self.venue}:{self.instrument}"

    def semantic_dedupe_key(self) -> str:
        """Deterministic key identifying duplicate protocol messages even with varying ingest timestamps."""
        payload = "|".join(
            [
                self.venue,
                self.order_id,
                self.event_type.value,
                str(self.venue_seq),
                format_utc_timestamp(self.event_ts_utc),
                self.side.value,
                str(self.quantity),
                str(self.price),
                self.execution_id or "",
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    def sort_key(self) -> Tuple[datetime, int, str]:
        return (self.event_ts_utc, self.venue_seq, self.event_id)

    def notional(self) -> Decimal:
        return to_decimal(self.quantity * self.price, NOTIONAL_QUANTUM)

    def to_dict(self, pseudonymize: bool = False) -> Dict[str, Any]:
        return {
            "event_id": self.event_id,
            "correlation_id": self.correlation_id,
            "event_ts_utc": format_utc_timestamp(self.event_ts_utc),
            "ingest_ts_utc": format_utc_timestamp(self.ingest_ts_utc),
            "venue": self.venue,
            "venue_seq": self.venue_seq,
            "instrument": self.instrument,
            "order_id": self.order_id,
            "event_type": self.event_type.value,
            "side": self.side.value,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "currency": self.currency,
            "account_id": pseudonymize_token(self.account_id) if pseudonymize else self.account_id,
            "trader_id": pseudonymize_token(self.trader_id) if pseudonymize else self.trader_id,
            "beneficial_owner_id": (
                pseudonymize_token(self.beneficial_owner_id)
                if pseudonymize
                else self.beneficial_owner_id
            ),
            "desk_id": self.desk_id,
            "algo_id": self.algo_id,
            "participant_role": self.participant_role,
            "counterparty_order_id": self.counterparty_order_id,
            "execution_id": self.execution_id,
            "cancel_reason": self.cancel_reason,
            "scenario_id": self.scenario_id,
            "source_system": self.source_system,
        }


@dataclass(frozen=True)
class MarketSnapshot:
    """Synthetic or venue L1 market context snapshot."""

    instrument: str
    timestamp_utc: datetime
    bid_price: Decimal
    ask_price: Decimal
    mid_price: Decimal
    spread_bps: Decimal
    volatility_bps: Decimal
    market_state: str = "CONTINUOUS"
    news_flag: bool = False
    currency: str = "GBP"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instrument": self.instrument,
            "timestamp_utc": format_utc_timestamp(self.timestamp_utc),
            "bid_price": str(self.bid_price),
            "ask_price": str(self.ask_price),
            "mid_price": str(self.mid_price),
            "spread_bps": str(self.spread_bps),
            "volatility_bps": str(self.volatility_bps),
            "market_state": self.market_state,
            "news_flag": self.news_flag,
            "currency": self.currency,
        }


@dataclass(frozen=True)
class MarketContextLookup:
    """Resolved market context at a specific event timestamp with staleness metadata."""

    snapshot: Optional[MarketSnapshot]
    age_seconds: Optional[float]
    is_stale: bool
    is_missing: bool

    def to_dict(self) -> Dict[str, Any]:
        return {
            "snapshot": self.snapshot.to_dict() if self.snapshot else None,
            "age_seconds": round(self.age_seconds, 6) if self.age_seconds is not None else None,
            "is_stale": self.is_stale,
            "is_missing": self.is_missing,
        }


@dataclass(frozen=True)
class OrderLifecycleRecord:
    """Aggregated lifecycle state of an order derived from the immutable event timeline."""

    order_id: str
    venue: str
    instrument: str
    side: Side
    entity_key: str
    account_id: Optional[str]
    trader_id: Optional[str]
    beneficial_owner_id: Optional[str]
    desk_id: Optional[str]
    algo_id: Optional[str]
    participant_role: str
    original_qty: Decimal
    limit_price: Decimal
    currency: str
    status: OrderStatus
    created_ts_utc: datetime
    last_event_ts_utc: datetime
    terminal_ts_utc: Optional[datetime]
    lifetime_ms: Optional[int]
    filled_qty: Decimal
    canceled_qty: Decimal
    replace_count: int
    event_ids: Tuple[str, ...]
    cancel_reason: Optional[str] = None
    anomalies: Tuple[str, ...] = ()
    missing_identifier_fields: Tuple[str, ...] = ()


@dataclass(frozen=True)
class IngestionStats:
    """Counters summarizing event normalization, deduplication, and reordering."""

    raw_events_received: int
    canonical_events_accepted: int
    duplicates_dropped: int
    out_of_order_reordered: int
    malformed_events_rejected: int
    missing_identifier_events: int
    pii_violations_rejected: int

    def to_dict(self) -> Dict[str, int]:
        return {
            "raw_events_received": self.raw_events_received,
            "canonical_events_accepted": self.canonical_events_accepted,
            "duplicates_dropped": self.duplicates_dropped,
            "out_of_order_reordered": self.out_of_order_reordered,
            "malformed_events_rejected": self.malformed_events_rejected,
            "missing_identifier_events": self.missing_identifier_events,
            "pii_violations_rejected": self.pii_violations_rejected,
        }


@dataclass(frozen=True)
class WindowFeatureSnapshot:
    """Deterministic rolling-window features for an (entity, instrument) pair."""

    entity_key: str
    instrument: str
    window_start_utc: datetime
    window_end_utc: datetime
    order_count: int
    cancel_count: int
    fill_count: int
    partial_fill_count: int
    replace_count: int
    cancel_to_order_ratio: Decimal
    fill_to_order_ratio: Decimal
    short_lifetime_cancel_count: int
    short_lifetime_cancel_share: Decimal
    median_order_lifetime_ms: Optional[float]
    buy_order_qty: Decimal
    sell_order_qty: Decimal
    side_imbalance_ratio: Decimal
    distinct_buy_price_levels: int
    distinct_sell_price_levels: int
    missing_identifier_ratio: Decimal
    participant_roles: Tuple[str, ...]
    event_ids: Tuple[str, ...]
    order_ids: Tuple[str, ...]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entity_key": self.entity_key,
            "instrument": self.instrument,
            "window_start_utc": format_utc_timestamp(self.window_start_utc),
            "window_end_utc": format_utc_timestamp(self.window_end_utc),
            "order_count": self.order_count,
            "cancel_count": self.cancel_count,
            "fill_count": self.fill_count,
            "partial_fill_count": self.partial_fill_count,
            "replace_count": self.replace_count,
            "cancel_to_order_ratio": str(self.cancel_to_order_ratio),
            "fill_to_order_ratio": str(self.fill_to_order_ratio),
            "short_lifetime_cancel_count": self.short_lifetime_cancel_count,
            "short_lifetime_cancel_share": str(self.short_lifetime_cancel_share),
            "median_order_lifetime_ms": self.median_order_lifetime_ms,
            "buy_order_qty": str(self.buy_order_qty),
            "sell_order_qty": str(self.sell_order_qty),
            "side_imbalance_ratio": str(self.side_imbalance_ratio),
            "distinct_buy_price_levels": self.distinct_buy_price_levels,
            "distinct_sell_price_levels": self.distinct_sell_price_levels,
            "missing_identifier_ratio": str(self.missing_identifier_ratio),
            "participant_roles": list(self.participant_roles),
            "event_count": len(self.event_ids),
            "order_count_linked": len(self.order_ids),
        }


@dataclass(frozen=True)
class DetectorFinding:
    """Raw deterministic indicator finding prior to scoring and deduplication."""

    indicator_type: IndicatorType
    entity_key: str
    instrument: str
    window_start_utc: datetime
    window_end_utc: datetime
    base_score: Decimal
    confidence: Decimal
    summary: str
    metrics: Dict[str, Any]
    supporting_event_ids: Tuple[str, ...]
    supporting_order_ids: Tuple[str, ...]
    correlation_ids: Tuple[str, ...]
    data_quality_notes: Tuple[str, ...] = ()
    benign_context_notes: Tuple[str, ...] = ()
    scenario_ids: Tuple[str, ...] = ()


@dataclass(frozen=True)
class SurveillanceAlert:
    """Scored, deduplicated surveillance indicator alert for human review."""

    alert_id: str
    dedupe_key: str
    config_version: str
    indicator_type: IndicatorType
    severity: AlertSeverity
    score: Decimal
    confidence: Decimal
    entity_key: str
    instrument: str
    window_start_utc: datetime
    window_end_utc: datetime
    created_ts_utc: datetime
    summary: str
    metrics: Dict[str, Any]
    supporting_event_ids: Tuple[str, ...]
    supporting_order_ids: Tuple[str, ...]
    correlation_ids: Tuple[str, ...]
    market_context: MarketContextLookup
    data_quality_notes: Tuple[str, ...] = ()
    benign_context_notes: Tuple[str, ...] = ()
    scenario_ids: Tuple[str, ...] = ()
    indicator_only: bool = True
    classification_disclaimer: str = INDICATOR_DISCLAIMER

    def to_dict(self) -> Dict[str, Any]:
        return {
            "alert_id": self.alert_id,
            "dedupe_key": self.dedupe_key,
            "config_version": self.config_version,
            "indicator_type": self.indicator_type.value,
            "severity": self.severity.value,
            "score": str(self.score),
            "confidence": str(self.confidence),
            "entity_key": self.entity_key,
            "instrument": self.instrument,
            "window_start_utc": format_utc_timestamp(self.window_start_utc),
            "window_end_utc": format_utc_timestamp(self.window_end_utc),
            "created_ts_utc": format_utc_timestamp(self.created_ts_utc),
            "summary": self.summary,
            "metrics": self.metrics,
            "supporting_event_ids": list(self.supporting_event_ids),
            "supporting_order_ids": list(self.supporting_order_ids),
            "correlation_ids": list(self.correlation_ids),
            "market_context": self.market_context.to_dict(),
            "data_quality_notes": list(self.data_quality_notes),
            "benign_context_notes": list(self.benign_context_notes),
            "scenario_ids": list(self.scenario_ids),
            "indicator_only": self.indicator_only,
            "classification_disclaimer": self.classification_disclaimer,
        }


@dataclass(frozen=True)
class ReviewerAction:
    """Immutable audit record of a human reviewer's disposition decision."""

    action_id: str
    case_id: str
    reviewer_id: str
    disposition: ReviewDisposition
    rationale: str
    recorded_ts_utc: datetime
    correlation_id: str
    confirmed_misconduct: bool = False  # Always False in prototype; compliance escalation is separate

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action_id": self.action_id,
            "case_id": self.case_id,
            "reviewer_id": self.reviewer_id,
            "disposition": self.disposition.value,
            "rationale": self.rationale,
            "recorded_ts_utc": format_utc_timestamp(self.recorded_ts_utc),
            "correlation_id": self.correlation_id,
            "confirmed_misconduct": self.confirmed_misconduct,
        }


@dataclass
class SurveillanceCase:
    """Human-review case bundling an alert, immutable evidence timeline, market context, and review history."""

    case_id: str
    alert: SurveillanceAlert
    status: CaseStatus
    disposition: ReviewDisposition
    evidence_timeline: List[Dict[str, Any]]
    market_context_timeline: List[Dict[str, Any]]
    evidence_digest_sha256: str
    created_ts_utc: datetime
    updated_ts_utc: datetime
    reviewer_actions: List[ReviewerAction] = field(default_factory=list)
    indicator_only: bool = True
    classification_disclaimer: str = INDICATOR_DISCLAIMER

    def to_dict(self) -> Dict[str, Any]:
        return {
            "case_id": self.case_id,
            "status": self.status.value,
            "disposition": self.disposition.value,
            "indicator_only": self.indicator_only,
            "classification_disclaimer": self.classification_disclaimer,
            "created_ts_utc": format_utc_timestamp(self.created_ts_utc),
            "updated_ts_utc": format_utc_timestamp(self.updated_ts_utc),
            "evidence_digest_sha256": self.evidence_digest_sha256,
            "alert": self.alert.to_dict(),
            "evidence_timeline": self.evidence_timeline,
            "market_context_timeline": self.market_context_timeline,
            "reviewer_actions": [action.to_dict() for action in self.reviewer_actions],
        }


def stable_json_digest(payload: Any) -> str:
    """Compute a deterministic SHA-256 digest over canonical JSON serialization."""
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
