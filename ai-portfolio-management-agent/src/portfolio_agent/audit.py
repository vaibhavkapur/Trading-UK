"""Proposal orchestration, paper/demo intent boundary, and JSONL audit logging."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Optional

from portfolio_agent.io_loader import compute_input_digest, utc_now_iso
from portfolio_agent.llm import (
    DeterministicNarrator,
    NarrativeGuard,
    NarrativeProvider,
    build_deterministic_narrative,
)
from portfolio_agent.models import (
    MarketDataSnapshot,
    PaperOrderIntent,
    PolicyConfig,
    PortfolioSnapshot,
    RebalanceProposal,
    to_serializable,
)
from portfolio_agent.optimizer import optimize_rebalance
from portfolio_agent.valuation import evaluate_portfolio_valuation


class AuditLogger:
    """Append-only JSONL audit trail recording inputs, config version, correlation IDs, and outcomes."""

    def __init__(self, log_path: Path) -> None:
        self.log_path = Path(log_path)

    def record(self, proposal: RebalanceProposal) -> dict:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        entry = {
            "timestamp_utc": proposal.created_at_utc,
            "correlation_id": proposal.correlation_id,
            "proposal_id": proposal.proposal_id,
            "config_version": proposal.config_version,
            "policy_name": proposal.policy_name,
            "portfolio_id": proposal.valuation.portfolio_id,
            "as_of_utc": proposal.valuation.as_of_utc,
            "input_digest_sha256": proposal.input_digest_sha256,
            "execution_mode": proposal.execution_mode,
            "approval_status": proposal.approval_status,
            "status": proposal.status,
            "reason_codes": list(proposal.optimization.reason_codes),
            "nav_gbp": str(proposal.valuation.nav_gbp) if proposal.valuation.nav_gbp is not None else None,
            "trade_count": len(proposal.optimization.trades),
            "one_way_turnover": str(proposal.optimization.one_way_turnover),
            "estimated_total_cost_gbp": str(proposal.optimization.estimated_total_cost_gbp),
            "narrative_provider": proposal.narrative.provider,
            "narrative_validated": proposal.narrative.validated,
            "narrative_fallback_used": proposal.narrative.fallback_used,
            "narrative_rejection_reasons": list(proposal.narrative.rejection_reasons),
            "blocking_issues": [
                {"code": iss.code, "subject": iss.subject, "message": iss.message}
                for iss in proposal.valuation.issues
                if iss.blocking
            ],
        }
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
        return entry


def generate_rebalance_proposal(
    portfolio: PortfolioSnapshot,
    market_data: MarketDataSnapshot,
    policy: PolicyConfig,
    *,
    narrator: Optional[NarrativeProvider] = None,
    correlation_id: Optional[str] = None,
    audit_logger: Optional[AuditLogger] = None,
    include_paper_intent: bool = False,
) -> RebalanceProposal:
    """End-to-end deterministic analysis, constrained rebalance optimization, narrative guardrail, and audit."""
    corr_id = correlation_id or f"corr-{uuid.uuid4().hex[:12]}"
    created_at = utc_now_iso()

    input_digest = compute_input_digest(
        {
            "portfolio": to_serializable(portfolio),
            "market_data": to_serializable(market_data),
            "policy": to_serializable(policy),
        }
    )
    proposal_id = f"prop-{input_digest[:12]}"

    # 1. Deterministic NAV / FX valuation & data quality controls
    valuation = evaluate_portfolio_valuation(portfolio, market_data, policy)

    # 2. Deterministic constrained convex optimization
    optimization = optimize_rebalance(valuation, market_data, policy)

    # 3. Untrusted narrative generation & strict verification guardrail
    active_narrator = narrator or DeterministicNarrator()
    guard = NarrativeGuard()
    try:
        raw_candidate = active_narrator.generate_raw_narrative(
            valuation, optimization, market_data, policy
        )
        narrative = guard.validate_and_build(
            raw_candidate,
            active_narrator.provider_name,
            valuation,
            optimization,
            market_data,
            policy,
        )
    except Exception as exc:
        narrative = build_deterministic_narrative(
            valuation,
            optimization,
            market_data,
            policy,
            fallback_used=True,
            rejection_reasons=(f"NARRATOR_EXCEPTION: {type(exc).__name__}",),
        )

    # 4. Paper/demo order intent (strictly paper/demo only, never model-approved)
    paper_intent: Optional[PaperOrderIntent] = None
    if include_paper_intent and optimization.status == "PROPOSED" and optimization.trades:
        paper_intent = PaperOrderIntent(
            intent_id=f"paper-{input_digest[:10]}",
            execution_intent="PAPER_DEMO_ONLY",
            approval_status="HUMAN_REVIEW_REQUIRED",
            model_approved=False,
            portfolio_id=portfolio.portfolio_id,
            base_currency=policy.base_currency,
            as_of_utc=market_data.as_of_utc,
            orders=optimization.trades,
        )

    proposal = RebalanceProposal(
        proposal_id=proposal_id,
        correlation_id=corr_id,
        config_version=policy.config_version,
        policy_name=policy.policy_name,
        created_at_utc=created_at,
        input_digest_sha256=input_digest,
        execution_mode=policy.governance.execution_mode,
        approval_status="HUMAN_REVIEW_REQUIRED",
        status=optimization.status,
        valuation=valuation,
        optimization=optimization,
        narrative=narrative,
        paper_order_intent=paper_intent,
    )

    if audit_logger is not None:
        audit_logger.record(proposal)

    return proposal
