"""Typed, schema-validated outputs for the ten bounded agent roles.

Every output separates what was *observed* (tool data with evidence ids) from
*assumptions* and *interpretations*, and can abstain. Unknown fields are
rejected, so a model cannot smuggle in fields such as ``approved`` or
``mode``; there is simply nowhere to put them.
"""

from __future__ import annotations

from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Type

from pydantic import BaseModel, ConfigDict, Field, model_validator

from uk_trading.domain.models import OrderType, Side


class AgentRole(str, Enum):
    SUPERVISOR = "supervisor"
    MARKET_INTELLIGENCE = "market_intelligence"
    INVESTMENT_RESEARCH = "investment_research"
    QUANT_RESEARCH = "quant_research"
    DERIVATIVES = "derivatives"
    FIXED_INCOME = "fixed_income"
    PORTFOLIO_MANAGER = "portfolio_manager"
    RISK = "risk"
    COMPLIANCE = "compliance"
    EXECUTION = "execution"


class AgentOutput(BaseModel):
    """Common envelope: provenance, uncertainty and abstention."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    role: AgentRole
    evidence_ids: List[str] = Field(default_factory=list)
    observed: List[str] = Field(default_factory=list, description="facts read from tool results")
    assumptions: List[str] = Field(default_factory=list)
    interpretations: List[str] = Field(default_factory=list, description="model/heuristic reading of the facts")
    missing_inputs: List[str] = Field(default_factory=list)
    abstained: bool = False
    abstain_reason: Optional[str] = None

    @model_validator(mode="after")
    def _abstention_needs_a_reason(self) -> "AgentOutput":
        if self.abstained and not self.abstain_reason:
            raise ValueError("an abstention must state its reason")
        return self


class PlanStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    role: AgentRole
    objective: str = Field(max_length=300)
    tools: List[str] = Field(default_factory=list, max_length=8)


class ResearchPlan(AgentOutput):
    request_summary: str = Field(max_length=600)
    steps: List[PlanStep] = Field(max_length=12)
    asset_classes: List[str]
    max_tool_calls: int = Field(ge=1, le=120)


class MarketBrief(AgentOutput):
    snapshot_id: str
    as_of: str
    quotes: List[Dict[str, Any]]
    scanner_alerts: List[Dict[str, Any]] = Field(default_factory=list)
    stale_or_missing: List[str] = Field(default_factory=list)
    broker_research: List[Dict[str, Any]] = Field(default_factory=list)


class Citation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    evidence_id: str
    source_ref: str
    claim: str
    available_at: str


class ResearchBrief(AgentOutput):
    subject: str
    as_of: str
    summary: str
    citations: List[Citation]
    quarantined_sources: List[Dict[str, Any]] = Field(default_factory=list)

    @model_validator(mode="after")
    def _claims_need_citations(self) -> "ResearchBrief":
        if not self.abstained and not self.citations:
            raise ValueError("a research brief without citations must abstain")
        return self


class StrategyResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    run_id: str
    strategy: str
    project: str
    fingerprint: str
    test_period: Optional[str] = None
    net_metrics: Dict[str, Any]
    cost_model: Dict[str, Any]
    limitations: List[str] = Field(default_factory=list)


class StrategyComparison(AgentOutput):
    results: List[StrategyResult]
    comparison_note: str
    execution_research: Optional[Dict[str, Any]] = None


class DerivativesAnalysis(AgentOutput):
    options: List[Dict[str, Any]] = Field(default_factory=list)
    metals: List[Dict[str, Any]] = Field(default_factory=list)
    model_constraints: List[str] = Field(default_factory=list)


class FixedIncomeAnalysis(AgentOutput):
    gilts: List[Dict[str, Any]] = Field(default_factory=list)
    portfolio_dv01_gbp: Optional[str] = None
    curve_shocks: List[Dict[str, Any]] = Field(default_factory=list)
    unsupported: List[Dict[str, Any]] = Field(default_factory=list)


class CandidateTrade(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    instrument_id: str
    side: Side
    quantity: Decimal = Field(gt=0)
    order_type: OrderType = OrderType.LIMIT
    limit_price: Optional[Decimal] = Field(default=None, gt=0)
    rationale: str = Field(max_length=400)


class RebalanceProposal(AgentOutput):
    portfolio_id: str
    portfolio_snapshot_id: str
    baseline: Dict[str, Any]
    proposed: Dict[str, Any]
    candidate_trades: List[CandidateTrade] = Field(max_length=25)
    constraints_checked: List[Dict[str, Any]] = Field(default_factory=list)
    estimated_costs_gbp: Optional[str] = None
    provenance: Dict[str, Any] = Field(default_factory=dict)


class RiskExplanation(AgentOutput):
    risk_report_id: Optional[str] = None
    headline: Dict[str, Any] = Field(default_factory=dict)
    scenario_notes: List[str] = Field(default_factory=list)
    limit_headroom: List[Dict[str, Any]] = Field(default_factory=list)
    complete: bool = False


class ComplianceExplanation(AgentOutput):
    """Advisory only. ``authoritative_result`` is copied from the policy gate."""

    decision_id: Optional[str] = None
    authoritative_result: Optional[str] = None
    explanation: str = ""
    findings: List[Dict[str, Any]] = Field(default_factory=list)
    themes: List[Dict[str, Any]] = Field(default_factory=list)
    advisory_only: bool = True

    @model_validator(mode="after")
    def _never_authoritative(self) -> "ComplianceExplanation":
        if self.advisory_only is not True:
            raise ValueError("compliance explanations are advisory and cannot be authoritative")
        return self


class ExecutionPlan(AgentOutput):
    """A *proposal* for order terms and a bounded routing envelope; nothing is sent."""

    trade: Optional[CandidateTrade] = None
    route_candidates: List[Dict[str, Any]] = Field(default_factory=list)
    chosen_venue: Optional[str] = None
    chosen_broker: Optional[str] = None
    eligible_venues: List[str] = Field(default_factory=list)
    eligible_brokers: List[str] = Field(default_factory=list)
    estimated_cost_gbp: Optional[str] = None
    proposal_only: bool = True

    @model_validator(mode="after")
    def _proposal_only(self) -> "ExecutionPlan":
        if self.proposal_only is not True:
            raise ValueError("an execution plan is a proposal and can never be an instruction to execute")
        return self


class WorkflowSummary(AgentOutput):
    workflow_id: str
    state: str
    headline: str
    proposal_id: Optional[str] = None
    next_human_action: Optional[str] = None
    roles_run: List[AgentRole] = Field(default_factory=list)
    tool_calls: int = 0


OUTPUT_MODELS: Dict[str, Type[AgentOutput]] = {
    "ResearchPlan": ResearchPlan,
    "MarketBrief": MarketBrief,
    "ResearchBrief": ResearchBrief,
    "StrategyComparison": StrategyComparison,
    "DerivativesAnalysis": DerivativesAnalysis,
    "FixedIncomeAnalysis": FixedIncomeAnalysis,
    "RebalanceProposal": RebalanceProposal,
    "RiskExplanation": RiskExplanation,
    "ComplianceExplanation": ComplianceExplanation,
    "ExecutionPlan": ExecutionPlan,
    "WorkflowSummary": WorkflowSummary,
}

ROLE_OUTPUTS = {
    AgentRole.SUPERVISOR: ("ResearchPlan", "WorkflowSummary"),
    AgentRole.MARKET_INTELLIGENCE: ("MarketBrief",),
    AgentRole.INVESTMENT_RESEARCH: ("ResearchBrief",),
    AgentRole.QUANT_RESEARCH: ("StrategyComparison",),
    AgentRole.DERIVATIVES: ("DerivativesAnalysis",),
    AgentRole.FIXED_INCOME: ("FixedIncomeAnalysis",),
    AgentRole.PORTFOLIO_MANAGER: ("RebalanceProposal",),
    AgentRole.RISK: ("RiskExplanation",),
    AgentRole.COMPLIANCE: ("ComplianceExplanation",),
    AgentRole.EXECUTION: ("ExecutionPlan",),
}
