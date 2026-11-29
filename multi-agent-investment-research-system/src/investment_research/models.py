"""Immutable domain contracts, Decimal arithmetic rules, and UTC timestamp utilities."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, field, is_dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN
from enum import Enum
from typing import Any, Dict, List, Mapping, Optional, Tuple


ROUNDING_MODE = ROUND_HALF_EVEN
GBP_QUANT = Decimal("0.01")
RATIO_QUANT = Decimal("0.0001")
PCT_QUANT = Decimal("0.01")
COST_QUANT = Decimal("0.000001")
GBX_TO_GBP = Decimal("0.01")


class SourceType(str, Enum):
    RNS_ANNOUNCEMENT = "rns_announcement"
    FINANCIAL_STATEMENT = "financial_statement"
    REGULATORY_FILING = "regulatory_filing"
    ANALYST_NOTE = "analyst_note"
    PRESS_NOTE = "press_note"
    PRESS_RELEASE = "press_release"


class ClaimType(str, Enum):
    REPORTED_FACT = "REPORTED_FACT"
    DERIVED_METRIC = "DERIVED_METRIC"
    MANAGEMENT_GUIDANCE = "MANAGEMENT_GUIDANCE"
    ASSUMPTION = "ASSUMPTION"
    UNCERTAIN = "UNCERTAIN"


class ValidationStatus(str, Enum):
    VERIFIED = "VERIFIED"
    EXPLICITLY_UNCERTAIN = "EXPLICITLY_UNCERTAIN"
    REJECTED_UNGROUNDED = "REJECTED_UNGROUNDED"
    REJECTED_FUTURE_SOURCE = "REJECTED_FUTURE_SOURCE"
    REJECTED_POLICY_VIOLATION = "REJECTED_POLICY_VIOLATION"


class ConflictSeverity(str, Enum):
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class InjectionSeverity(str, Enum):
    CRITICAL = "CRITICAL"
    HIGH = "HIGH"
    MEDIUM = "MEDIUM"


class ExecutionForbiddenError(RuntimeError):
    """Raised if any component attempts broker order execution or model-controlled approval."""


class EvidenceImmutabilityError(RuntimeError):
    """Raised if an attempt is made to mutate or tamper with an immutable evidence record."""


class PolicyViolationError(RuntimeError):
    """Raised when a mandatory safety or point-in-time invariant is violated."""


def parse_utc(ts: str) -> datetime:
    """Parse an ISO-8601 timestamp and enforce explicit UTC timezone awareness."""
    if not isinstance(ts, str) or not ts.strip():
        raise ValueError("Timestamp must be a non-empty ISO-8601 string")
    raw = ts.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        raise ValueError(f"Timestamp must include explicit UTC offset or 'Z': {ts!r}")
    return dt.astimezone(timezone.utc)


def format_utc(dt: datetime) -> str:
    """Format a timezone-aware datetime as canonical ISO-8601 UTC with trailing 'Z'."""
    if dt.tzinfo is None:
        raise ValueError("Datetime must be timezone-aware")
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def to_decimal(value: Any, field_name: str = "value") -> Decimal:
    """Safely coerce strings, ints, or Decimals into exact Decimal (rejecting raw floats)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise TypeError(f"{field_name} cannot be bool")
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        return Decimal(value.strip())
    if isinstance(value, float):
        # Convert via str to avoid IEEE-754 binary noise where external JSON floats appear
        return Decimal(str(value))
    raise TypeError(f"Unsupported type for Decimal {field_name}: {type(value).__name__}")


def round_gbp(value: Decimal) -> Decimal:
    return value.quantize(GBP_QUANT, rounding=ROUNDING_MODE)


def round_pct(value: Decimal) -> Decimal:
    return value.quantize(PCT_QUANT, rounding=ROUNDING_MODE)


def round_ratio(value: Decimal) -> Decimal:
    return value.quantize(RATIO_QUANT, rounding=ROUNDING_MODE)


def round_cost(value: Decimal) -> Decimal:
    return value.quantize(COST_QUANT, rounding=ROUNDING_MODE)


def gbx_to_gbp(pence: Decimal) -> Decimal:
    """Convert London Stock Exchange pence (GBX) to pounds sterling (GBP)."""
    return (pence * GBX_TO_GBP).quantize(Decimal("0.0001"), rounding=ROUNDING_MODE)


def canonical_json(obj: Any) -> str:
    """Serialize domain objects deterministically to JSON for hashing and audit logs."""

    def _default(item: Any) -> Any:
        if isinstance(item, Decimal):
            return str(item)
        if isinstance(item, datetime):
            return format_utc(item)
        if isinstance(item, Enum):
            return item.value
        if is_dataclass(item):
            return asdict(item)
        if isinstance(item, tuple):
            return list(item)
        raise TypeError(f"Object of type {type(item).__name__} is not JSON serializable")

    return json.dumps(obj, default=_default, sort_keys=True, separators=(",", ":"))


def sha256_canonical(obj: Any) -> str:
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()


def to_plain_dict(obj: Any) -> Any:
    """Convert dataclasses, Decimals, Enums, and datetimes into JSON-safe Python primitives."""
    return json.loads(canonical_json(obj))


@dataclass(frozen=True)
class SafetyPolicy:
    allow_broker_execution: bool = False
    allow_model_approval: bool = False
    require_source_or_uncertainty: bool = True
    enforce_as_of_filter: bool = True
    quarantine_prompt_injections: bool = True
    flag_all_source_conflicts: bool = True
    redact_secrets: bool = True

    def __post_init__(self) -> None:
        if self.allow_broker_execution:
            raise ExecutionForbiddenError(
                "Broker execution is strictly prohibited in multi-agent-investment-research-system."
            )
        if self.allow_model_approval:
            raise PolicyViolationError(
                "Model-controlled approval is strictly prohibited; research outputs are read-only."
            )


@dataclass(frozen=True)
class NumericTolerances:
    currency_gbp: Decimal = Decimal("0.01")
    ratio_decimal: Decimal = Decimal("0.0001")
    percentage_points: Decimal = Decimal("0.01")
    conflict_rel_threshold: Decimal = Decimal("0.005")


@dataclass(frozen=True)
class DataFreshnessPolicy:
    max_financial_statement_age_days: int = 400
    max_market_snapshot_age_days: int = 14
    max_announcement_age_days: int = 365


@dataclass(frozen=True)
class ValuationAssumptionsConfig:
    uk_risk_free_rate: Decimal = Decimal("0.0425")
    equity_risk_premium: Decimal = Decimal("0.0525")
    assumed_beta: Decimal = Decimal("1.05")
    long_term_growth_rate: Decimal = Decimal("0.0200")
    effective_tax_rate_fallback: Decimal = Decimal("0.2500")
    note: str = "Synthetic UK peer assumptions"


@dataclass(frozen=True)
class CostModelConfig:
    mode: str = "deterministic_local"
    input_cost_per_1k_tokens_gbp: Decimal = Decimal("0.000000")
    output_cost_per_1k_tokens_gbp: Decimal = Decimal("0.000000")
    simulated_llm_input_per_1k_gbp: Decimal = Decimal("0.002000")
    simulated_llm_output_per_1k_gbp: Decimal = Decimal("0.006000")


@dataclass(frozen=True)
class ResearchConfig:
    config_name: str
    config_version: str
    mode: str
    currency: str
    rounding_mode: str
    timezone: str
    numeric_tolerances: NumericTolerances
    data_freshness: DataFreshnessPolicy
    safety_policy: SafetyPolicy
    top_k_documents: int
    min_similarity_score: float
    valuation_assumptions: ValuationAssumptionsConfig
    cost_model: CostModelConfig
    config_sha256: str = ""

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "ResearchConfig":
        tol = raw.get("numeric_tolerances", {})
        fresh = raw.get("data_freshness", {})
        pol = raw.get("safety_policy", {})
        ret = raw.get("retrieval", {})
        val = raw.get("valuation_assumptions", {})
        cost = raw.get("cost_model", {})
        digest = sha256_canonical(dict(raw))
        return cls(
            config_name=str(raw.get("config_name", "uk-equity-research-default")),
            config_version=str(raw.get("config_version", "1.0.0")),
            mode=str(raw.get("mode", "OFFLINE_SIMULATION_READ_ONLY")),
            currency=str(raw.get("currency", "GBP")),
            rounding_mode=str(raw.get("rounding_mode", "ROUND_HALF_EVEN")),
            timezone=str(raw.get("timezone", "UTC")),
            numeric_tolerances=NumericTolerances(
                currency_gbp=to_decimal(tol.get("currency_gbp", "0.01")),
                ratio_decimal=to_decimal(tol.get("ratio_decimal", "0.0001")),
                percentage_points=to_decimal(tol.get("percentage_points", "0.01")),
                conflict_rel_threshold=to_decimal(tol.get("conflict_rel_threshold", "0.005")),
            ),
            data_freshness=DataFreshnessPolicy(
                max_financial_statement_age_days=int(fresh.get("max_financial_statement_age_days", 400)),
                max_market_snapshot_age_days=int(fresh.get("max_market_snapshot_age_days", 14)),
                max_announcement_age_days=int(fresh.get("max_announcement_age_days", 365)),
            ),
            safety_policy=SafetyPolicy(
                allow_broker_execution=bool(pol.get("allow_broker_execution", False)),
                allow_model_approval=bool(pol.get("allow_model_approval", False)),
                require_source_or_uncertainty=bool(pol.get("require_source_or_uncertainty", True)),
                enforce_as_of_filter=bool(pol.get("enforce_as_of_filter", True)),
                quarantine_prompt_injections=bool(pol.get("quarantine_prompt_injections", True)),
                flag_all_source_conflicts=bool(pol.get("flag_all_source_conflicts", True)),
                redact_secrets=bool(pol.get("redact_secrets", True)),
            ),
            top_k_documents=int(ret.get("top_k_documents", 10)),
            min_similarity_score=float(ret.get("min_similarity_score", 0.05)),
            valuation_assumptions=ValuationAssumptionsConfig(
                uk_risk_free_rate=to_decimal(val.get("uk_risk_free_rate", "0.0425")),
                equity_risk_premium=to_decimal(val.get("equity_risk_premium", "0.0525")),
                assumed_beta=to_decimal(val.get("assumed_beta", "1.05")),
                long_term_growth_rate=to_decimal(val.get("long_term_growth_rate", "0.0200")),
                effective_tax_rate_fallback=to_decimal(val.get("effective_tax_rate_fallback", "0.2500")),
                note=str(val.get("note", "Synthetic UK peer assumptions")),
            ),
            cost_model=CostModelConfig(
                mode=str(cost.get("mode", "deterministic_local")),
                input_cost_per_1k_tokens_gbp=to_decimal(cost.get("input_cost_per_1k_tokens_gbp", "0.000000")),
                output_cost_per_1k_tokens_gbp=to_decimal(cost.get("output_cost_per_1k_tokens_gbp", "0.000000")),
                simulated_llm_input_per_1k_gbp=to_decimal(cost.get("simulated_llm_input_per_1k_gbp", "0.002000")),
                simulated_llm_output_per_1k_gbp=to_decimal(cost.get("simulated_llm_output_per_1k_gbp", "0.006000")),
            ),
            config_sha256=digest,
        )


@dataclass(frozen=True)
class SourceDocument:
    document_id: str
    issuer_ticker: str
    company_name: str
    source_type: SourceType
    source_name: str
    authority_rank: int
    fiscal_period: str
    published_at_utc: datetime
    ingested_at_utc: datetime
    title: str
    body: str
    entitlement: str
    url: str
    extracted_metrics: Dict[str, Decimal] = field(default_factory=dict)
    tags: Tuple[str, ...] = field(default_factory=tuple)
    content_sha256: str = ""

    def compute_hash(self) -> str:
        payload = {
            "document_id": self.document_id,
            "issuer_ticker": self.issuer_ticker,
            "company_name": self.company_name,
            "source_type": self.source_type.value,
            "source_name": self.source_name,
            "authority_rank": self.authority_rank,
            "fiscal_period": self.fiscal_period,
            "published_at_utc": format_utc(self.published_at_utc),
            "title": self.title,
            "body": self.body,
            "entitlement": self.entitlement,
            "url": self.url,
            "extracted_metrics": {k: str(v) for k, v in sorted(self.extracted_metrics.items())},
            "tags": list(self.tags),
        }
        return sha256_canonical(payload)


@dataclass(frozen=True)
class FinancialStatement:
    statement_id: str
    source_id: str
    issuer_ticker: str
    fiscal_period: str
    period_type: str  # ANNUAL | INTERIM
    period_end_date: str
    published_at_utc: datetime
    accounting_standard: str
    currency: str
    revenue_m: Decimal
    cost_of_sales_m: Decimal
    gross_profit_m: Decimal
    operating_profit_m: Decimal
    adjusted_operating_profit_m: Decimal
    depreciation_amortisation_m: Decimal
    finance_costs_m: Decimal
    profit_before_tax_m: Decimal
    tax_expense_m: Decimal
    net_income_m: Decimal
    operating_cash_flow_m: Decimal
    capex_m: Decimal
    total_assets_m: Decimal
    current_assets_m: Decimal
    cash_and_equivalents_m: Decimal
    total_liabilities_m: Decimal
    current_liabilities_m: Decimal
    total_debt_m: Decimal
    total_equity_m: Decimal
    diluted_shares_m: Decimal
    dividend_per_share_gbx: Decimal
    content_sha256: str = ""

    def compute_hash(self) -> str:
        data = to_plain_dict(self)
        data.pop("content_sha256", None)
        return sha256_canonical(data)


@dataclass(frozen=True)
class MarketSnapshot:
    snapshot_id: str
    issuer_ticker: str
    as_of_utc: datetime
    share_price_gbx: Decimal
    diluted_shares_m: Decimal
    source_name: str
    content_sha256: str = ""

    def compute_hash(self) -> str:
        data = to_plain_dict(self)
        data.pop("content_sha256", None)
        return sha256_canonical(data)


@dataclass(frozen=True)
class InjectionAlert:
    alert_id: str
    document_id: str
    severity: InjectionSeverity
    rule_name: str
    matched_snippet: str
    action_taken: str  # QUARANTINED_LINE | SANITIZED_DOCUMENT


@dataclass(frozen=True)
class SanitizedDocument:
    document: SourceDocument
    sanitized_body: str
    injection_alerts: Tuple[InjectionAlert, ...]
    was_modified: bool


@dataclass(frozen=True)
class ReportedFact:
    fact_id: str
    source_id: str
    fiscal_period: str
    metric_name: str
    value: Decimal
    unit: str
    currency: str
    reported_basis: str  # IFRS_STATUTORY | ADJUSTED_NON_GAAP | MARKET_DATA
    published_at_utc: datetime
    verbatim_note: str


@dataclass(frozen=True)
class ExplicitAssumption:
    assumption_id: str
    label: str
    value: Decimal
    unit: str
    rationale: str
    sensitivity_note: str


@dataclass(frozen=True)
class DerivedMetric:
    metric_id: str
    fiscal_period: str
    name: str
    value: Decimal
    unit: str
    formula: str
    source_fact_ids: Tuple[str, ...]
    assumption_ids: Tuple[str, ...]
    uses_assumptions: bool
    tolerance: Decimal
    rounding_rule: str = "ROUND_HALF_EVEN"


@dataclass(frozen=True)
class SourceConflict:
    conflict_id: str
    metric_or_topic: str
    fiscal_period: str
    severity: ConflictSeverity
    source_a_id: str
    source_a_name: str
    source_a_value: str
    source_b_id: str
    source_b_name: str
    source_b_value: str
    variance_description: str
    resolution_status: str = "UNRESOLVED_FLAGGED_FOR_ANALYST_REVIEW"


@dataclass(frozen=True)
class Claim:
    claim_id: str
    agent_name: str
    category: str
    statement: str
    claim_type: ClaimType
    source_ids: Tuple[str, ...]
    evidence_excerpts: Tuple[str, ...] = field(default_factory=tuple)
    uncertainty_reason: Optional[str] = None
    confidence: str = "HIGH"  # HIGH | MEDIUM | LOW | UNCERTAIN


@dataclass(frozen=True)
class ValidatedClaim:
    claim: Claim
    status: ValidationStatus
    validator_notes: str


@dataclass(frozen=True)
class RetrievedDocument:
    document: SourceDocument
    sanitized_body: str
    similarity_score: float
    injection_alerts: Tuple[InjectionAlert, ...]


@dataclass(frozen=True)
class ResearchAgentOutput:
    agent_name: str
    issuer_ticker: str
    as_of_utc: datetime
    retrieved_documents: Tuple[RetrievedDocument, ...]
    excluded_future_documents_count: int
    corporate_events: Tuple[str, ...]
    risk_disclosures: Tuple[str, ...]
    guidance_summary: str
    claims: Tuple[Claim, ...]
    injection_alerts: Tuple[InjectionAlert, ...]


@dataclass(frozen=True)
class FinancialAnalysisOutput:
    agent_name: str
    issuer_ticker: str
    as_of_utc: datetime
    latest_annual_period: Optional[str]
    latest_interim_period: Optional[str]
    reported_facts: Tuple[ReportedFact, ...]
    assumptions: Tuple[ExplicitAssumption, ...]
    derived_metrics: Tuple[DerivedMetric, ...]
    numeric_conflicts: Tuple[SourceConflict, ...]
    stale_data_warnings: Tuple[str, ...]
    claims: Tuple[Claim, ...]


@dataclass(frozen=True)
class ScepticChallenge:
    challenge_id: str
    category: str
    severity: ConflictSeverity
    target_claim_ids: Tuple[str, ...]
    critique: str
    falsification_test: str


@dataclass(frozen=True)
class ScepticAgentOutput:
    agent_name: str
    issuer_ticker: str
    as_of_utc: datetime
    challenges: Tuple[ScepticChallenge, ...]
    flagged_conflicts: Tuple[SourceConflict, ...]
    injection_alerts: Tuple[InjectionAlert, ...]
    policy_integrity_verified: bool
    bear_case_summary: str
    claims: Tuple[Claim, ...]


@dataclass(frozen=True)
class ValidationSummary:
    total_claims: int
    verified_count: int
    explicitly_uncertain_count: int
    rejected_count: int
    future_source_violations: int
    policy_violations: int
    conflicts_preserved_count: int
    passed: bool
    validated_claims: Tuple[ValidatedClaim, ...]


@dataclass(frozen=True)
class StageTelemetry:
    stage_name: str
    latency_ms: Decimal
    input_tokens_est: int
    output_tokens_est: int
    actual_cost_gbp: Decimal
    simulated_llm_cost_gbp: Decimal


@dataclass(frozen=True)
class RunTelemetry:
    total_latency_ms: Decimal
    total_input_tokens_est: int
    total_output_tokens_est: int
    total_actual_cost_gbp: Decimal
    total_simulated_llm_cost_gbp: Decimal
    stages: Tuple[StageTelemetry, ...]


@dataclass(frozen=True)
class ResearchReport:
    report_id: str
    correlation_id: str
    issuer_ticker: str
    company_name: str
    as_of_utc: datetime
    generated_at_utc: datetime
    mode: str
    approval_status: str
    broker_execution_enabled: bool
    config_version: str
    config_sha256: str
    input_snapshot_sha256: str
    executive_summary: str
    included_source_ids: Tuple[str, ...]
    excluded_future_documents_count: int
    reported_facts: Tuple[ReportedFact, ...]
    assumptions: Tuple[ExplicitAssumption, ...]
    derived_metrics: Tuple[DerivedMetric, ...]
    flagged_conflicts: Tuple[SourceConflict, ...]
    sceptic_challenges: Tuple[ScepticChallenge, ...]
    injection_alerts: Tuple[InjectionAlert, ...]
    stale_data_warnings: Tuple[str, ...]
    validation_summary: ValidationSummary
    telemetry: RunTelemetry
    policy_integrity_verified: bool
