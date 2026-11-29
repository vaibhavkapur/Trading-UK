"""Orchestration service connecting deterministic controls, persistence, reviewer queue, and summarizer."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional

from compliance_agent.domain.controls import DeterministicControlEngine, EvaluationContext
from compliance_agent.domain.models import (
    AuditRecord,
    CaseSummary,
    Decision,
    EvaluationResult,
    KillSwitchRecord,
    MarketQuote,
    OrderIntent,
    Priority,
    QueueStatus,
    ReviewAction,
    ReviewerQueueItem,
    StrategyRecord,
    format_utc_timestamp,
    utc_now,
)
from compliance_agent.domain.policy_dsl import PolicyCatalogue
from compliance_agent.domain.shared_events import SharedControlEvent
from compliance_agent.llm.retrieval import EvidenceRetriever
from compliance_agent.llm.summarizer import CaseSummarizer, LLMProvider
from compliance_agent.storage.base import ComplianceStore


SYSTEM_ENGINE_ACTOR = "system:deterministic-control-engine"


class ComplianceActionError(ValueError):
    """Raised when a reviewer or operator attempts a disallowed or invalid action."""


@dataclass(frozen=True)
class EvaluatedCaseBundle:
    """Combined output of evaluating an order: deterministic result, advisory summary, and optional queue item."""

    evaluation: EvaluationResult
    summary: CaseSummary
    queue_item: Optional[ReviewerQueueItem]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "evaluation": self.evaluation.to_dict(),
            "summary": self.summary.to_dict(),
            "queue_item": self.queue_item.to_dict() if self.queue_item else None,
        }


class ComplianceService:
    """High-level compliance review service with fail-closed invariants and full audit trail."""

    def __init__(
        self,
        catalogue: PolicyCatalogue,
        store: ComplianceStore,
        strategies: Mapping[str, StrategyRecord],
        quotes: Mapping[str, MarketQuote],
        llm_provider: Optional[LLMProvider] = None,
    ) -> None:
        self._catalogue = catalogue
        self._store = store
        self._strategies = dict(strategies)
        self._quotes = dict(quotes)
        self._engine = DeterministicControlEngine(catalogue)
        self._retriever = EvidenceRetriever(catalogue, store)
        self._summarizer = CaseSummarizer(provider=llm_provider)

    @property
    def catalogue(self) -> PolicyCatalogue:
        return self._catalogue

    @property
    def store(self) -> ComplianceStore:
        return self._store

    def update_market_quotes(self, quotes: Mapping[str, MarketQuote]) -> None:
        self._quotes.update(quotes)

    def evaluate_order(
        self,
        order: OrderIntent,
        now_utc: Optional[datetime] = None,
        simulate_risk_store_unavailable: bool = False,
        actor_identity: str = SYSTEM_ENGINE_ACTOR,
    ) -> EvaluatedCaseBundle:
        eval_clock = now_utc or utc_now()
        date_prefix = format_utc_timestamp(eval_clock)[:10]

        daily_used: Optional[Decimal]
        if simulate_risk_store_unavailable:
            daily_used = None
        else:
            strategy_key = (order.strategy_id or "").strip()
            daily_used = (
                self._store.get_daily_passed_notional_gbp(strategy_key, date_prefix)
                if strategy_key
                else Decimal("0.00")
            )

        context = EvaluationContext(
            now_utc=eval_clock,
            strategies=self._strategies,
            quotes=self._quotes,
            active_kill_switches=self._store.get_active_kill_switches(),
            daily_notional_used_gbp=daily_used,
            prior_client_order_ids=self._store.get_prior_client_order_ids(),
        )

        # Step 1: Pure deterministic evaluation (authoritative).
        evaluation = self._engine.evaluate(order=order, context=context)

        # Step 2: Persist deterministic evaluation and immutable audit event FIRST.
        self._store.save_evaluation(evaluation)
        self._store.append_audit(
            AuditRecord(
                audit_id=f"AUD-{uuid.uuid4().hex[:12].upper()}",
                case_id=evaluation.case_id,
                correlation_id=evaluation.correlation_id,
                event_type="ORDER_EVALUATED",
                policy_version=evaluation.policy_version,
                reviewer_identity=actor_identity,
                previous_decision=None,
                new_decision=evaluation.decision.value,
                reason=(
                    f"Deterministic evaluation completed with decision {evaluation.decision.value} "
                    f"({len(evaluation.triggered_rules)} triggered rules)."
                ),
                details={
                    "client_order_id": evaluation.client_order_id,
                    "policy_hash": evaluation.policy_hash,
                    "triggered_rule_ids": [r.rule_id for r in evaluation.triggered_rules],
                    "fca_themes": list(evaluation.fca_themes),
                    "injection_detected": evaluation.injection_detected,
                },
                created_at_utc=evaluation.evaluated_at_utc,
            )
        )

        # Step 3: Route non-PASS cases to human reviewer queue.
        queue_item: Optional[ReviewerQueueItem] = None
        if evaluation.decision != Decision.PASS:
            priority = self._derive_priority(evaluation)
            queue_item = ReviewerQueueItem(
                case_id=evaluation.case_id,
                correlation_id=evaluation.correlation_id,
                status=QueueStatus.PENDING,
                deterministic_decision=evaluation.decision,
                effective_decision=evaluation.decision,
                priority=priority,
                created_at_utc=evaluation.evaluated_at_utc,
                updated_at_utc=evaluation.evaluated_at_utc,
                policy_version=evaluation.policy_version,
            )
            self._store.upsert_queue_item(queue_item)

        # Step 4: Retrieve evidence and generate advisory summary (cannot alter decision).
        evidence = self._retriever.retrieve_for_evaluation(evaluation)
        summary = self._summarizer.summarize(
            evaluation=evaluation,
            evidence=evidence,
            now_utc=eval_clock,
        )
        self._store.update_summary(evaluation.case_id, summary)

        # Verify architectural invariant: persisted deterministic decision is unchanged.
        persisted = self._store.get_evaluation(evaluation.case_id)
        assert persisted is not None and persisted.decision == evaluation.decision

        return EvaluatedCaseBundle(
            evaluation=evaluation,
            summary=summary,
            queue_item=queue_item,
        )

    def _derive_priority(self, evaluation: EvaluationResult) -> Priority:
        if evaluation.injection_detected or evaluation.has_non_overridable_block:
            return Priority.CRITICAL
        if evaluation.decision == Decision.BLOCK:
            return Priority.HIGH
        return Priority.MEDIUM

    def record_human_review(
        self,
        case_id: str,
        action: ReviewAction,
        reviewer_identity: str,
        reason: str,
        reviewer_role: str = "compliance_analyst",
        now_utc: Optional[datetime] = None,
    ) -> ReviewerQueueItem:
        """Record an explicit human reviewer disposition with mandatory identity and justification."""
        clean_reviewer = (reviewer_identity or "").strip()
        clean_reason = (reason or "").strip()
        if not clean_reviewer:
            raise ComplianceActionError("reviewer_identity is mandatory for all review actions.")
        if clean_reviewer.lower().startswith(("llm:", "model:", "ai:", "agent:")):
            raise ComplianceActionError(
                "Model-controlled approval is prohibited; a human reviewer identity is required."
            )
        if not clean_reason or len(clean_reason) < 8:
            raise ComplianceActionError(
                "A meaningful override/review reason (at least 8 characters) is required."
            )

        evaluation = self._store.get_evaluation(case_id)
        if evaluation is None:
            raise ComplianceActionError(f"Unknown case_id: {case_id}")

        queue_item = self._store.get_queue_item(case_id)
        if queue_item is None:
            raise ComplianceActionError(
                f"Case {case_id} is not in the human reviewer queue (decision={evaluation.decision.value})."
            )

        ts = format_utc_timestamp(now_utc or utc_now())
        prev_effective = queue_item.effective_decision
        new_effective = prev_effective
        new_status = queue_item.status

        if action == ReviewAction.UPHOLD:
            new_status = QueueStatus.UPHELD
            new_effective = evaluation.decision
        elif action == ReviewAction.ESCALATE:
            new_status = QueueStatus.ESCALATED
        elif action == ReviewAction.REQUEST_EVIDENCE:
            new_status = QueueStatus.EVIDENCE_REQUESTED
        elif action == ReviewAction.OVERRIDE_ALLOW:
            if evaluation.has_non_overridable_block:
                non_ov = [
                    r.rule_id
                    for r in evaluation.rule_results
                    if r.outcome.value == "BLOCK" and not r.overridable
                ]
                raise ComplianceActionError(
                    f"Cannot override non-overridable hard control(s): {', '.join(non_ov)}. "
                    "Remediate underlying control condition instead."
                )
            senior_roles = {
                str(r).lower()
                for r in self._catalogue.global_parameters.get(
                    "senior_override_roles", ["compliance_officer", "head_of_compliance"]
                )
            }
            if evaluation.decision == Decision.BLOCK and reviewer_role.lower() not in senior_roles:
                raise ComplianceActionError(
                    f"Overriding a BLOCK decision requires a senior role in {sorted(senior_roles)}; "
                    f"got {reviewer_role!r}."
                )
            new_status = QueueStatus.OVERRIDDEN
            new_effective = Decision.PASS

        updated = ReviewerQueueItem(
            case_id=queue_item.case_id,
            correlation_id=queue_item.correlation_id,
            status=new_status,
            deterministic_decision=queue_item.deterministic_decision,
            effective_decision=new_effective,
            priority=queue_item.priority,
            created_at_utc=queue_item.created_at_utc,
            updated_at_utc=ts,
            policy_version=self._catalogue.policy_version,
            assigned_reviewer=clean_reviewer,
            override_reason=clean_reason,
        )
        self._store.upsert_queue_item(updated)

        self._store.append_audit(
            AuditRecord(
                audit_id=f"AUD-{uuid.uuid4().hex[:12].upper()}",
                case_id=case_id,
                correlation_id=evaluation.correlation_id,
                event_type=f"HUMAN_REVIEW_{action.value}",
                policy_version=self._catalogue.policy_version,
                reviewer_identity=clean_reviewer,
                previous_decision=prev_effective.value,
                new_decision=new_effective.value,
                reason=clean_reason,
                details={
                    "action": action.value,
                    "reviewer_role": reviewer_role,
                    "queue_status": new_status.value,
                    "deterministic_decision": evaluation.decision.value,
                },
                created_at_utc=ts,
            )
        )
        return updated

    def set_kill_switch(
        self,
        scope: str,
        active: bool,
        operator_identity: str,
        reason: str,
        operator_role: str = "compliance_officer",
        correlation_id: Optional[str] = None,
        now_utc: Optional[datetime] = None,
    ) -> KillSwitchRecord:
        """Activate or clear a global or per-strategy kill switch with audit trail."""
        clean_scope = (scope or "").strip()
        clean_operator = (operator_identity or "").strip()
        clean_reason = (reason or "").strip()
        if not clean_scope:
            raise ComplianceActionError("Kill switch scope (e.g. 'GLOBAL' or strategy_id) is required.")
        if not clean_operator:
            raise ComplianceActionError("operator_identity is mandatory for kill switch updates.")
        if clean_operator.lower().startswith(("llm:", "model:", "ai:", "agent:")):
            raise ComplianceActionError("Models cannot control kill switch state.")
        if not clean_reason:
            raise ComplianceActionError("A reason is mandatory for kill switch updates.")

        # Clearing an active kill switch requires an authorized senior role.
        if not active:
            senior_roles = {
                str(r).lower()
                for r in self._catalogue.global_parameters.get(
                    "senior_override_roles", ["compliance_officer", "head_of_compliance"]
                )
            }
            if operator_role.lower() not in senior_roles:
                raise ComplianceActionError(
                    f"Clearing kill switch requires an authorized role in {sorted(senior_roles)}."
                )

        ts = format_utc_timestamp(now_utc or utc_now())
        corr = correlation_id or f"CORR-KS-{uuid.uuid4().hex[:8].upper()}"
        record = KillSwitchRecord(
            scope=clean_scope,
            active=active,
            reason=clean_reason,
            updated_by=clean_operator,
            policy_version=self._catalogue.policy_version,
            updated_at_utc=ts,
        )
        self._store.set_kill_switch(record)
        self._store.append_audit(
            AuditRecord(
                audit_id=f"AUD-{uuid.uuid4().hex[:12].upper()}",
                case_id=None,
                correlation_id=corr,
                event_type="KILL_SWITCH_ACTIVATED" if active else "KILL_SWITCH_CLEARED",
                policy_version=self._catalogue.policy_version,
                reviewer_identity=clean_operator,
                previous_decision=None,
                new_decision="HALTED" if active else "ACTIVE",
                reason=clean_reason,
                details={
                    "scope": clean_scope,
                    "active": active,
                    "operator_role": operator_role,
                },
                created_at_utc=ts,
            )
        )
        return record

    def ingest_shared_control_event(
        self,
        event: SharedControlEvent,
        operator_role: str = "head_of_compliance",
    ) -> KillSwitchRecord:
        """Apply an optional Project 27 shared control event to local kill switch state."""
        active = event.event_type.endswith("_ACTIVATED")
        scope = "GLOBAL" if event.event_type.startswith("GLOBAL_") else event.scope
        return self.set_kill_switch(
            scope=scope,
            active=active,
            operator_identity=event.triggered_by,
            reason=f"[SharedEvent:{event.event_id}] {event.reason}",
            operator_role=operator_role,
            correlation_id=event.correlation_id,
        )

    def get_case_detail(self, case_id: str) -> Optional[Dict[str, Any]]:
        evaluation = self._store.get_evaluation(case_id)
        if evaluation is None:
            return None
        summary = self._store.get_summary(case_id)
        queue_item = self._store.get_queue_item(case_id)
        audit = self._store.list_audit_records(case_id=case_id)
        return {
            "evaluation": evaluation.to_dict(),
            "summary": summary.to_dict() if summary else None,
            "queue_item": queue_item.to_dict() if queue_item else None,
            "audit_history": [a.to_dict() for a in audit],
        }
