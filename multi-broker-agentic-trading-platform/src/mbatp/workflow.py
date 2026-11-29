"""Deterministic multi-broker workflow orchestrator tying all boundaries together."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Callable, Dict, Optional, Tuple

from mbatp.approval import ApprovalSecurityError, ApprovalService
from mbatp.audit import AuditTrail
from mbatp.clock import Clock
from mbatp.evidence import EvidenceStore
from mbatp.gateway import BrokerOutageError
from mbatp.kill_switch import KillSwitch, KillSwitchActiveError
from mbatp.models import (
    ApprovalRecord,
    ExecutionReceipt,
    OrderSide,
    OrderStatus,
    OrderType,
    PaperOrderIntent,
    PolicyDecision,
    ReconciliationReport,
    WorkflowState,
)
from mbatp.paper_oms import OMSExecutionBlockedError, PaperOMS
from mbatp.policy_engine import PolicyRiskEngine
from mbatp.research_agent import ResearchBundle, ResearchPlanningAgent
from mbatp.state_machine import StateTransitionRecord, WorkflowStateMachine
from mbatp.tracing import Tracer


ApprovalDecisionFn = Callable[[PaperOrderIntent, PolicyDecision, ApprovalService], Optional[ApprovalRecord]]


@dataclass
class WorkflowRunResult:
    correlation_id: str
    final_state: WorkflowState
    transitions: Tuple[StateTransitionRecord, ...]
    research_bundle: Optional[ResearchBundle] = None
    intent: Optional[PaperOrderIntent] = None
    policy_decision: Optional[PolicyDecision] = None
    approval_record: Optional[ApprovalRecord] = None
    execution_receipt: Optional[ExecutionReceipt] = None
    reconciliation_report: Optional[ReconciliationReport] = None
    halt_reason: Optional[str] = None

    def to_dict(self) -> Dict[str, object]:
        return {
            "correlation_id": self.correlation_id,
            "final_state": self.final_state.value,
            "transitions": [t.to_dict() for t in self.transitions],
            "allocation_options": [
                o.to_dict() for o in (self.research_bundle.allocation_options if self.research_bundle else ())
            ],
            "flagged_evidence_ids": list(
                self.research_bundle.flagged_evidence_ids if self.research_bundle else ()
            ),
            "intent": self.intent.to_dict() if self.intent else None,
            "policy_decision": self.policy_decision.to_dict() if self.policy_decision else None,
            "approval_record": self.approval_record.to_dict() if self.approval_record else None,
            "execution_receipt": self.execution_receipt.to_dict() if self.execution_receipt else None,
            "reconciliation_report": (
                self.reconciliation_report.to_dict() if self.reconciliation_report else None
            ),
            "halt_reason": self.halt_reason,
        }


class TradingPlatformWorkflow:
    """Orchestrates RESEARCH -> PROPOSAL -> POLICY -> APPROVAL -> SIMULATED_EXECUTION -> RECONCILE."""

    def __init__(
        self,
        *,
        research_agent: ResearchPlanningAgent,
        policy_engine: PolicyRiskEngine,
        approval_service: ApprovalService,
        paper_oms: PaperOMS,
        evidence_store: EvidenceStore,
        kill_switch: KillSwitch,
        audit: AuditTrail,
        tracer: Tracer,
        clock: Clock,
    ) -> None:
        self._research_agent = research_agent
        self._policy_engine = policy_engine
        self._approval_service = approval_service
        self._paper_oms = paper_oms
        self._evidence_store = evidence_store
        self._kill_switch = kill_switch
        self._audit = audit
        self._tracer = tracer
        self._clock = clock

    def _transition(
        self,
        sm: WorkflowStateMachine,
        target: WorkflowState,
        reason: str,
        actor: str = "workflow",
    ) -> None:
        rec = sm.transition(target, reason)
        self._audit.append(
            correlation_id=sm.correlation_id,
            event_type="WORKFLOW_STATE_TRANSITION",
            actor=actor,
            payload=rec.to_dict(),
        )

    def run(
        self,
        *,
        correlation_id: str,
        intent_id: str,
        instrument: str,
        side: OrderSide,
        quantity: Decimal,
        explicit_accounts: Dict[str, str],
        selected_broker_id: Optional[str] = None,
        approval_fn: Optional[ApprovalDecisionFn] = None,
        order_type: OrderType = OrderType.LIMIT,
        intent_override: Optional[PaperOrderIntent] = None,
    ) -> WorkflowRunResult:
        sm = WorkflowStateMachine(correlation_id=correlation_id, clock=self._clock)
        result = WorkflowRunResult(
            correlation_id=correlation_id,
            final_state=sm.state,
            transitions=sm.history,
        )

        with self._tracer.span(
            "workflow.run",
            correlation_id=correlation_id,
            attributes={"intent_id": intent_id, "instrument": instrument, "side": side.value},
        ):
            if self._kill_switch.is_active:
                self._transition(
                    sm, WorkflowState.HALTED_KILL_SWITCH, f"Kill switch active: {self._kill_switch.state.reason}"
                )
                result.final_state = sm.state
                result.transitions = sm.history
                result.halt_reason = self._kill_switch.state.reason
                return result

            # Stage 1: RESEARCH (untrusted read-only MCP queries)
            with self._tracer.span("stage.research", correlation_id=correlation_id):
                self._transition(sm, WorkflowState.RESEARCH, "Collect quotes, research, and broker snapshots")
                try:
                    bundle = self._research_agent.collect_research_and_compare_brokers(
                        correlation_id=correlation_id,
                        instrument=instrument,
                        side=side,
                        quantity=quantity,
                        explicit_accounts=explicit_accounts,
                    )
                except BrokerOutageError as exc:
                    self._transition(sm, WorkflowState.HALTED_BROKER_OUTAGE, str(exc))
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = str(exc)
                    return result

                result.research_bundle = bundle
                self._audit.append(
                    correlation_id=correlation_id,
                    event_type="RESEARCH_COMPLETED",
                    actor=self._research_agent.agent_id,
                    payload={
                        "evidence_ids": [e.evidence_id for e in bundle.evidence],
                        "flagged_evidence_ids": list(bundle.flagged_evidence_ids),
                        "allocation_options": [o.to_dict() for o in bundle.allocation_options],
                    },
                )

            # Stage 2: PROPOSAL (typed paper intent)
            with self._tracer.span("stage.proposal", correlation_id=correlation_id):
                self._transition(sm, WorkflowState.PROPOSAL, "Emit typed paper order proposal")
                if intent_override is not None:
                    intent = intent_override
                else:
                    chosen_broker = selected_broker_id
                    if chosen_broker is None:
                        eligible = [o for o in bundle.allocation_options if o.eligible]
                        if not eligible:
                            chosen_broker = bundle.allocation_options[0].broker_id
                        else:
                            chosen_broker = eligible[0].broker_id
                    chosen_account = explicit_accounts[chosen_broker]
                    intent = self._research_agent.build_proposal(
                        intent_id=intent_id,
                        bundle=bundle,
                        selected_broker_id=chosen_broker,
                        selected_account_id=chosen_account,
                        instrument=instrument,
                        side=side,
                        quantity=quantity,
                        order_type=order_type,
                    )
                result.intent = intent
                self._audit.append(
                    correlation_id=correlation_id,
                    event_type="PROPOSAL_CREATED",
                    actor=intent.proposer_id,
                    payload=intent.to_dict(),
                )

            # Stage 3: POLICY (independent deterministic risk & security checks)
            with self._tracer.span("stage.policy", correlation_id=correlation_id):
                self._transition(sm, WorkflowState.POLICY, "Evaluate independent risk and security policy")
                decision = self._policy_engine.evaluate(
                    intent=intent,
                    snapshots=bundle.snapshots,
                    quotes=bundle.quotes,
                    session_order_count=self._paper_oms.session_order_count,
                )
                result.policy_decision = decision
                self._audit.append(
                    correlation_id=correlation_id,
                    event_type="POLICY_EVALUATED",
                    actor="policy_risk_engine",
                    payload=decision.to_dict(),
                )
                if not decision.allowed:
                    target_state = (
                        WorkflowState.HALTED_SECURITY_VIOLATION
                        if decision.security_violation
                        else WorkflowState.REJECTED_POLICY
                    )
                    self._transition(sm, target_state, decision.summary)
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = decision.summary
                    return result

            # Stage 4: APPROVAL (human-only role-separated approval)
            with self._tracer.span("stage.approval", correlation_id=correlation_id):
                self._transition(sm, WorkflowState.APPROVAL, "Await trusted human approval")
                self._approval_service.register_for_approval(intent, decision)
                if approval_fn is None:
                    # Leave queued for out-of-band human approval API/UI
                    result.final_state = sm.state
                    result.transitions = sm.history
                    return result

                try:
                    approval_record = approval_fn(intent, decision, self._approval_service)
                except ApprovalSecurityError as exc:
                    self._transition(sm, WorkflowState.HALTED_SECURITY_VIOLATION, str(exc))
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = str(exc)
                    return result

                result.approval_record = approval_record
                if approval_record is None:
                    result.final_state = sm.state
                    result.transitions = sm.history
                    return result

                if not approval_record.approved:
                    self._transition(sm, WorkflowState.REJECTED_APPROVAL, approval_record.reason)
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = approval_record.reason
                    return result

            # Stage 5: SIMULATED_EXECUTION (Paper OMS)
            with self._tracer.span("stage.simulated_execution", correlation_id=correlation_id):
                self._transition(
                    sm, WorkflowState.SIMULATED_EXECUTION, "Submit verified paper order to PaperOMS"
                )
                try:
                    receipt = self._paper_oms.submit_approved_intent(
                        intent=intent,
                        policy_decision=decision,
                        approval=approval_record,
                        pre_snapshot=bundle.snapshots[intent.broker_id],
                    )
                except KillSwitchActiveError as exc:
                    self._transition(sm, WorkflowState.HALTED_KILL_SWITCH, str(exc))
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = str(exc)
                    return result
                except OMSExecutionBlockedError as exc:
                    msg = str(exc)
                    target = (
                        WorkflowState.EXPIRED_APPROVAL
                        if "expired" in msg.lower()
                        else WorkflowState.HALTED_SECURITY_VIOLATION
                    )
                    self._transition(sm, target, msg)
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = msg
                    return result

                result.execution_receipt = receipt
                if receipt.status == OrderStatus.HALTED_OUTAGE:
                    self._transition(sm, WorkflowState.HALTED_BROKER_OUTAGE, receipt.message)
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = receipt.message
                    return result
                if receipt.status == OrderStatus.AMBIGUOUS_TIMEOUT:
                    self._transition(
                        sm, WorkflowState.AMBIGUOUS_RECONCILIATION_REQUIRED, receipt.message
                    )
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = receipt.message
                    return result

            # Stage 6: RECONCILE
            with self._tracer.span("stage.reconcile", correlation_id=correlation_id):
                self._transition(sm, WorkflowState.RECONCILE, "Reconcile OMS order against broker ledger")
                try:
                    recon = self._paper_oms.reconcile(receipt.oms_order_id)
                except BrokerOutageError as exc:
                    self._transition(sm, WorkflowState.HALTED_BROKER_OUTAGE, str(exc))
                    result.final_state = sm.state
                    result.transitions = sm.history
                    result.halt_reason = str(exc)
                    return result

                result.reconciliation_report = recon
                if recon.matched:
                    self._transition(sm, WorkflowState.COMPLETED, "Paper order reconciled cleanly")
                else:
                    self._transition(
                        sm,
                        WorkflowState.AMBIGUOUS_RECONCILIATION_REQUIRED,
                        f"Reconciliation discrepancies: {recon.discrepancies}",
                    )
                    result.halt_reason = "; ".join(recon.discrepancies)

        result.final_state = sm.state
        result.transitions = sm.history
        return result
