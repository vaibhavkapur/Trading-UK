"""Deterministic research-to-reconciliation workflow orchestrator.

The supervisor here is a plain state machine. Agents contribute typed,
evidence-linked outputs; the policy gate decides; an independent human
approves; only then does the in-process execution service act. The
orchestrator owns workflow records and nothing else -- it has no write access
to the ledger, limits or audit chain except through those services.

State transitions follow the plan's lifecycle diagram. Each transition is
also checked against the sibling reference workflow (project 12): edges the
sibling models must be legal there too; edges it does not model (APPROVED,
PARTIALLY_FILLED, CANCELLED) are owned by the flagship table and recorded as
such.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Dict, FrozenSet, List, Optional

from sqlalchemy.engine import Connection

from uk_trading.agents.provider import ModelProvider
from uk_trading.agents.roles import AgentRun
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    Conflict,
    NotFound,
    PlatformError,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, canonical_json, utc_iso
from uk_trading.domain.models import (
    ApprovalDecision,
    OrderStatus,
    PolicyResult,
    WorkflowState,
)
from uk_trading.persistence.db import execute, fetch_all, fetch_one
from uk_trading.persistence.store import (
    append_audit,
    append_event,
    events_for,
    list_audit,
    list_documents,
    put_document,
    verify_audit_chain,
)
from uk_trading.services.security import READ, WORKFLOW_START, Principal

if TYPE_CHECKING:
    from uk_trading.platform import Platform

S = WorkflowState
TRANSITIONS: Dict[WorkflowState, FrozenSet[WorkflowState]] = {
    S.RESEARCHING: frozenset({S.PROPOSED, S.FAILED}),
    S.PROPOSED: frozenset({S.REJECTED, S.AWAITING_APPROVAL}),
    S.AWAITING_APPROVAL: frozenset({S.EXPIRED, S.REJECTED, S.APPROVED}),
    S.APPROVED: frozenset({S.REJECTED, S.SUBMITTED}),
    S.SUBMITTED: frozenset({S.PARTIALLY_FILLED, S.FILLED, S.CANCELLED, S.REJECTED, S.UNKNOWN}),
    S.PARTIALLY_FILLED: frozenset({S.FILLED, S.CANCELLED, S.UNKNOWN}),
    # Unknown is not terminal: it only leaves through verified broker/order status.
    S.UNKNOWN: frozenset({S.RECONCILED}),
    S.FILLED: frozenset({S.RECONCILED}),
    S.CANCELLED: frozenset({S.RECONCILED}),
    S.RECONCILED: frozenset(),
    S.EXPIRED: frozenset(),
    S.REJECTED: frozenset(),
    S.FAILED: frozenset(),
}
TERMINAL_STATES = frozenset(state for state, targets in TRANSITIONS.items() if not targets)


class WorkflowOrchestrator:
    def __init__(self, platform: "Platform") -> None:
        self.platform = platform
        self.reference = platform.registry.by_capability("WorkflowAdapter")

    # -- state machine ---------------------------------------------------------------

    def reference_view(self, source: WorkflowState, target: WorkflowState) -> str:
        """How the sibling reference workflow (project 12) sees this edge."""
        try:
            self.reference.validate_transition(source.value, target.value)
            return "allowed"
        except CapabilityUnsupported:
            return "not_modelled"
        except ValidationFailure:
            return "disallowed"
        except PlatformError:
            return "unavailable"

    def _transition(self, conn: Connection, workflow: Dict[str, Any], target: WorkflowState, *, reason: str,
                    actor: str, actor_role: str) -> Dict[str, Any]:
        source = WorkflowState(workflow["state"])
        if source == target:
            return workflow
        if target not in TRANSITIONS[source]:
            raise Conflict(f"illegal workflow transition {source.value} -> {target.value}",
                           details={"from": source.value, "to": target.value})
        now = utc_iso(self.platform.runtime.tick(conn))
        entry = {"from": source.value, "to": target.value, "at": now, "reason": reason, "actor": actor,
                 "reference_workflow": self.reference_view(source, target)}
        workflow = dict(workflow, state=target.value, version=workflow["version"] + 1, updated_at=now)
        workflow["trail"] = list(workflow.get("trail", [])) + [entry]
        changed = execute(
            conn,
            "UPDATE workflows SET state = :s, version = :v, updated_at = :t, proposal_id = :p, body = :b"
            " WHERE workflow_id = :w AND version = :pv",
            {"s": target.value, "v": workflow["version"], "t": now, "p": workflow.get("proposal_id"),
             "b": canonical_json(workflow), "w": workflow["workflow_id"], "pv": workflow["version"] - 1},
        )
        if changed != 1:
            raise Conflict("workflow was modified concurrently", details={"workflow_id": workflow["workflow_id"]})
        append_event(conn, self.platform.runtime, event_type="WorkflowTransitioned",
                     aggregate_id=workflow["workflow_id"], payload=entry, correlation_id=workflow["correlation_id"])
        append_audit(conn, self.platform.runtime, actor=actor, actor_role=actor_role, action="workflow.transition",
                     object_type="workflow", object_id=workflow["workflow_id"], object_version=workflow["version"],
                     outcome=target.value, correlation_id=workflow["correlation_id"], payload=entry)
        return workflow

    def _save(self, conn: Connection, workflow: Dict[str, Any]) -> Dict[str, Any]:
        """Persist non-state changes (references, summaries) without a transition."""
        now = utc_iso(self.platform.runtime.now(conn))
        updated = dict(workflow, version=workflow["version"] + 1, updated_at=now)
        changed = execute(
            conn,
            "UPDATE workflows SET version = :v, updated_at = :t, proposal_id = :p, body = :b"
            " WHERE workflow_id = :w AND version = :pv",
            {"v": updated["version"], "t": now, "p": updated.get("proposal_id"), "b": canonical_json(updated),
             "w": updated["workflow_id"], "pv": workflow["version"]},
        )
        if changed != 1:
            raise Conflict("workflow was modified concurrently", details={"workflow_id": workflow["workflow_id"]})
        return updated

    def _load(self, conn: Connection, workflow_id: str) -> Dict[str, Any]:
        row = fetch_one(conn, "SELECT body FROM workflows WHERE workflow_id = :w", {"w": workflow_id})
        if row is None:
            raise NotFound(f"workflow {workflow_id!r} not found")
        return json.loads(row["body"])

    # -- start: research to proposal ----------------------------------------------------

    def load_scenario(self, name: str) -> Dict[str, Any]:
        path = self.platform.settings.fixtures / "scenarios" / f"{name}.json"
        if not path.is_file() or path.parent != self.platform.settings.fixtures / "scenarios":
            raise NotFound(f"scenario {name!r} not found")
        return json.loads(path.read_text(encoding="utf-8"))

    def start(self, principal: Principal, *, request: str, account_id: str, portfolio_id: str,
              scenario: Optional[Dict[str, Any]] = None, provider: Optional[ModelProvider] = None,
              ) -> Dict[str, Any]:
        """Run research and planning, then build a proposal for independent approval. Never executes."""
        principal.require(WORKFLOW_START)
        principal.require_account(account_id)
        if not request or not request.strip() or len(request) > 4000:
            raise ValidationFailure("a request of 1-4000 characters is required")
        fixture = self.platform.portfolio_fixture(portfolio_id)
        if fixture["account_id"] != account_id:
            raise ValidationFailure("portfolio does not belong to this account")
        scenario = dict(scenario if scenario is not None else self.load_scenario("golden"))
        p = self.platform
        with p.db.transaction() as conn:
            workflow_id = p.runtime.new_id(conn, "wf")
            now = utc_iso(p.runtime.now(conn))
            workflow: Dict[str, Any] = {
                "workflow_id": workflow_id, "account_id": account_id, "portfolio_id": portfolio_id,
                "state": S.RESEARCHING.value, "version": 1, "correlation_id": workflow_id,
                "created_by": principal.user_id, "created_at": now, "updated_at": now, "request": request.strip(),
                "scenario_id": scenario.get("scenario_id"), "proposal_id": None, "trail": [], "agent": None,
                "decision_ids": [], "approval_id": None, "command_id": None, "order_ids": [], "summary": None,
                "mode": p.settings.mode,
            }
            execute(
                conn,
                "INSERT INTO workflows (workflow_id, account_id, portfolio_id, state, version, correlation_id,"
                " proposal_id, created_by, created_at, updated_at, body) VALUES (:w, :a, :p, :s, 1, :c, NULL, :u,"
                " :t, :t, :b)",
                {"w": workflow_id, "a": account_id, "p": portfolio_id, "s": S.RESEARCHING.value, "c": workflow_id,
                 "u": principal.user_id, "t": now, "b": canonical_json(workflow)},
            )
            append_audit(conn, p.runtime, actor=principal.user_id, actor_role=principal.role.value,
                         action="workflow.start", object_type="workflow", object_id=workflow_id,
                         outcome=S.RESEARCHING.value, correlation_id=workflow_id,
                         payload={"request": request.strip()[:500], "scenario_id": scenario.get("scenario_id")})
            as_of = p.runtime.now(conn)

        run = p.agents.run(request=request.strip(), account_id=account_id, portfolio_id=portfolio_id,
                           scenario=scenario, correlation_id=workflow_id, as_of=as_of, provider=provider)
        with p.db.transaction() as conn:
            workflow = self._load(conn, workflow_id)
            workflow["agent"] = self._persist_run(conn, workflow, run)
            workflow = self._save(conn, workflow)
        plan_output = run.outputs.get("ExecutionPlan")
        trade = getattr(plan_output, "trade", None)
        if run.plan is None or run.plan.abstained or plan_output is None or plan_output.abstained or trade is None:
            reason = (run.plan.abstain_reason if run.plan and run.plan.abstained else
                      getattr(plan_output, "abstain_reason", None) or "no order was prepared by the research run")
            return self._finish(workflow_id, run, S.FAILED, str(reason), principal, next_action=None)

        try:
            with p.db.transaction() as conn:
                proposal, decision, estimate = p.builder.build(
                    conn, principal, account_id=account_id, portfolio_id=portfolio_id,
                    trades=[{"instrument_id": trade.instrument_id, "side": trade.side.value,
                             "quantity": str(trade.quantity), "order_type": trade.order_type.value,
                             "limit_price": str(trade.limit_price) if trade.limit_price is not None else None}],
                    evidence_ids=sorted(run.evidence),
                    rationale=f"{trade.rationale} | request: {request.strip()[:300]}",
                    correlation_id=workflow_id, workflow_id=workflow_id,
                    assumptions=list(plan_output.assumptions))
                workflow = self._load(conn, workflow_id)
                workflow["proposal_id"] = proposal.proposal_id
                workflow["decision_ids"] = [decision.decision_id]
                workflow["cost_estimate"] = json.loads(canonical_json(estimate))
                workflow = self._transition(conn, workflow, S.PROPOSED, reason="typed immutable proposal created",
                                            actor=principal.user_id, actor_role=principal.role.value)
                if decision.result == PolicyResult.PASS:
                    workflow = self._transition(conn, workflow, S.AWAITING_APPROVAL,
                                                reason="deterministic policy gate passed", actor="policy-gate",
                                                actor_role="policy_gate")
                else:
                    workflow = self._transition(
                        conn, workflow, S.REJECTED, actor="policy-gate", actor_role="policy_gate",
                        reason="policy gate denied: " + ", ".join(decision.reason_codes))
        except PlatformError as exc:
            return self._finish(workflow_id, run, S.FAILED, f"proposal could not be built: {exc.code}: {exc.message}",
                                principal, next_action=None)

        explanation = p.agents.explain_compliance(proposal, decision, now=as_of)
        with p.db.transaction() as conn:
            put_document(conn, p.runtime, kind="agent_output", doc_id=f"{workflow_id}:ComplianceExplanation",
                         body=explanation.model_dump(mode="json"), account_id=account_id,
                         correlation_id=workflow_id)
        passed = decision.result == PolicyResult.PASS
        return self._finish(
            workflow_id, run, None,
            f"Proposal {proposal.proposal_id} "
            + ("passed the policy gate and awaits an independent approver." if passed
               else "was denied by the policy gate: " + ", ".join(decision.reason_codes)),
            principal, next_action="independent approval of the exact proposal hash" if passed else None)

    def _persist_run(self, conn: Connection, workflow: Dict[str, Any], run: AgentRun) -> Dict[str, Any]:
        p = self.platform
        account_id = workflow["account_id"]
        workflow_id = workflow["workflow_id"]
        for evidence_id, item in sorted(run.evidence.items()):
            if not fetch_one(conn, "SELECT 1 AS x FROM documents WHERE kind = 'evidence' AND doc_id = :d",
                             {"d": evidence_id}):
                put_document(conn, p.runtime, kind="evidence", doc_id=evidence_id, body=item.model_dump(mode="json"),
                             account_id=None, correlation_id=workflow_id)
        # Accepted typed outputs are what replay uses; model generations are not reproducible.
        for name, output in run.outputs.items():
            put_document(conn, p.runtime, kind="agent_output", doc_id=f"{workflow_id}:{name}",
                         body=output.model_dump(mode="json"), account_id=account_id, correlation_id=workflow_id)
        denied = [c for c in run.tool_calls if c.get("outcome") == "DENIED"]
        fallbacks = [r for r in run.records if r.get("fallback_reason")]
        summary = {
            "roles": [r["role"] for r in run.records],
            "outputs": sorted(run.outputs),
            "tool_calls": len(run.tool_calls),
            "tool_calls_denied": len(denied),
            "tool_errors": run.errors,
            "evidence_ids": sorted(run.evidence),
            "excluded_evidence": run.excluded_evidence,
            "provider": run.records[0]["provider"] if run.records else "none",
            "model_fallbacks": fallbacks,
            "abstentions": {name: out.abstain_reason for name, out in run.outputs.items() if out.abstained},
            "run_hash": canonical_hash({"outputs": {n: o.model_dump(mode="json") for n, o in run.outputs.items()},
                                        "evidence": sorted(run.evidence)}),
        }
        append_audit(conn, p.runtime, actor="agent.copilot", actor_role="agent", action="agents.run",
                     object_type="workflow", object_id=workflow_id, outcome="COMPLETED",
                     correlation_id=workflow_id,
                     payload={"roles": summary["roles"], "tool_calls": summary["tool_calls"],
                              "tool_calls_denied": summary["tool_calls_denied"], "provider": summary["provider"],
                              "abstentions": summary["abstentions"], "run_hash": summary["run_hash"],
                              "model_fallbacks": [f["fallback_reason"] for f in fallbacks],
                              "evidence_count": len(run.evidence),
                              "excluded_evidence": len(run.excluded_evidence)})
        return summary

    def _finish(self, workflow_id: str, run: AgentRun, target: Optional[WorkflowState], headline: str,
                principal: Principal, *, next_action: Optional[str]) -> Dict[str, Any]:
        p = self.platform
        with p.db.transaction() as conn:
            workflow = self._load(conn, workflow_id)
            if target is not None:
                workflow = self._transition(conn, workflow, target, reason=headline[:400], actor="supervisor",
                                            actor_role="agent")
            summary = p.agents.summarise(run, workflow_id=workflow_id, state=workflow["state"],
                                         proposal_id=workflow.get("proposal_id"), next_action=next_action,
                                         headline=headline)
            put_document(conn, p.runtime, kind="agent_output", doc_id=f"{workflow_id}:WorkflowSummary",
                         body=summary.model_dump(mode="json"), account_id=workflow["account_id"],
                         correlation_id=workflow_id)
            workflow["summary"] = {"headline": headline, "next_human_action": next_action}
            workflow = self._save(conn, workflow)
        p.dispatcher.dispatch_pending()
        return self.get(workflow_id, principal)

    # -- approval and execution -----------------------------------------------------------

    def decide(self, principal: Principal, proposal_id: str, *, decision: ApprovalDecision, proposal_hash: str,
               note: Optional[str] = None) -> Dict[str, Any]:
        """Record an independent human decision; an approval hands over to the execution service."""
        p = self.platform
        with p.db.transaction() as conn:
            approval = p.approvals.decide(conn, principal, proposal_id, decision=decision,
                                          proposal_hash=proposal_hash, note=note)
            row = p.proposals.row(conn, proposal_id)
            workflow_id = row["workflow_id"]
            if workflow_id:
                workflow = self._load(conn, workflow_id)
                workflow["approval_id"] = approval.approval_id
                target = S.APPROVED if decision == ApprovalDecision.APPROVE else S.REJECTED
                workflow = self._transition(
                    conn, workflow, target, actor=principal.user_id, actor_role=principal.role.value,
                    reason="exact terms approved by an independent approver"
                    if target == S.APPROVED else f"rejected by approver: {note or 'no note'}")
                if target == S.REJECTED:
                    workflow["summary"] = {"headline": f"Workflow is REJECTED by the approver: {note or 'no note'}",
                                           "next_human_action": None}
                    self._save(conn, workflow)
        result: Dict[str, Any] = {"approval": approval.model_dump(mode="json"), "execution": None,
                                  "workflow_id": workflow_id}
        result["approval"]["nonce"] = "[held by the execution service]"
        if decision == ApprovalDecision.APPROVE:
            try:
                result["execution"] = p.execution.execute(
                    principal=p.execution_principal(row["account_id"]), proposal_id=proposal_id,
                    approval_id=approval.approval_id, nonce=approval.nonce,
                    idempotency_key=f"approval:{approval.approval_id}")
            except PlatformError as exc:
                result["execution"] = {"status": "DENIED", "error": exc.to_dict()}
                if workflow_id:
                    with p.db.transaction() as conn:
                        workflow = self._load(conn, workflow_id)
                        reason = f"pre-submission recheck failed: {exc.code}: {exc.message}"[:400]
                        workflow = self._transition(conn, workflow, S.REJECTED, actor="svc.paper-execution",
                                                    actor_role="execution_service", reason=reason)
                        workflow["summary"] = {"headline": f"Workflow is REJECTED: {reason}",
                                               "next_human_action": "create a new proposal"}
                        self._save(conn, workflow)
        p.dispatcher.dispatch_pending()
        if workflow_id:
            self.sync(workflow_id)
        return result

    def sync(self, workflow_id: str) -> Dict[str, Any]:
        """Bring the workflow state in line with its orders (after execution, reconciliation or restart)."""
        p = self.platform
        with p.db.transaction() as conn:
            workflow = self._load(conn, workflow_id)
            if not workflow.get("proposal_id"):
                return workflow
            orders = p.oms.list(conn, proposal_id=workflow["proposal_id"])
            command = fetch_one(conn, "SELECT command_id FROM execution_commands WHERE proposal_id = :p",
                                {"p": workflow["proposal_id"]})
            if not orders:
                return workflow
            workflow["order_ids"] = [o.order_id for o in orders]
            workflow["command_id"] = command["command_id"] if command else None
            statuses = {o.status for o in orders}
            partial_seen = any(len(p.oms.fills(conn, o.order_id)) > 1 or o.status == OrderStatus.PARTIALLY_FILLED
                               for o in orders)
            all_reconciled = all(o.reconciled for o in orders)
            path: List[WorkflowState] = [S.SUBMITTED]
            if OrderStatus.PENDING_SUBMIT in statuses and len(statuses) == 1:
                path = []
            elif OrderStatus.UNKNOWN in statuses:
                path += ([S.PARTIALLY_FILLED] if partial_seen else []) + [S.UNKNOWN]
            elif statuses <= {OrderStatus.REJECTED}:
                path += [S.REJECTED]
            elif statuses & {OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED, OrderStatus.PENDING_SUBMIT}:
                path += [S.PARTIALLY_FILLED] if partial_seen or any(o.filled_quantity > 0 for o in orders) else []
            else:
                any_filled = any(o.filled_quantity > 0 for o in orders)
                fully = statuses <= {OrderStatus.FILLED}
                if partial_seen or (any_filled and not fully):
                    path.append(S.PARTIALLY_FILLED)
                path.append(S.FILLED if fully else S.CANCELLED)
                if all_reconciled:
                    path.append(S.RECONCILED)
            current = WorkflowState(workflow["state"])
            for target in path:
                if current in TERMINAL_STATES:
                    break
                if target == current or target not in TRANSITIONS[current]:
                    # An UNKNOWN workflow that has since been verified goes straight to RECONCILED.
                    if current == S.UNKNOWN and all_reconciled and OrderStatus.UNKNOWN not in statuses:
                        workflow = self._transition(conn, workflow, S.RECONCILED, actor="svc.paper-execution",
                                                    actor_role="execution_service",
                                                    reason="order status verified against the venue record")
                        current = S.RECONCILED
                    continue
                workflow = self._transition(conn, workflow, target, actor="svc.paper-execution",
                                            actor_role="execution_service",
                                            reason=f"orders: {sorted(s.value for s in statuses)}")
                current = target
            research_headline = (workflow.get("summary") or {}).get("research_headline") or (
                workflow.get("summary") or {}).get("headline")
            workflow["summary"] = {
                "research_headline": research_headline,
                "headline": f"Workflow is {current.value}: " + ", ".join(
                    f"{o.side.value} {o.quantity} {o.instrument_id} {o.status.value}"
                    f" ({o.filled_quantity} filled{', reconciled' if o.reconciled else ''})" for o in orders),
                "next_human_action": ("risk administrator must reconcile the unknown order"
                                      if current == S.UNKNOWN else None),
            }
            workflow = self._save(conn, workflow)
            needs_post_trade = current == S.RECONCILED and not workflow.get("post_trade")
        if needs_post_trade:
            self._post_trade(workflow_id)
        with p.db.transaction() as conn:
            return self._load(conn, workflow_id)

    def _post_trade(self, workflow_id: str) -> None:
        """Step 9-10 of the golden path: revalue, recompute risk, link TCA and surveillance."""
        p = self.platform
        with p.db.transaction() as conn:
            workflow = self._load(conn, workflow_id)
            post: Dict[str, Any] = {"tca_report_ids": [], "risk_report_id": None, "portfolio_snapshot_id": None,
                                    "surveillance_case_ids": [], "notes": []}
            try:
                report = p.risk.report(conn, portfolio_id=workflow["portfolio_id"],
                                       account_id=workflow["account_id"], market=p.market,
                                       correlation_id=workflow_id, persist=True)
                post["risk_report_id"] = report.report_id
                post["portfolio_snapshot_id"] = report.portfolio_snapshot_id
            except PlatformError as exc:
                post["notes"].append(f"risk recompute unavailable: {exc.code}")
            for order_id in workflow.get("order_ids", []):
                if fetch_one(conn, "SELECT 1 AS x FROM documents WHERE kind = 'tca_report' AND doc_id = :d",
                             {"d": p.tca.report_id(order_id)}):
                    post["tca_report_ids"].append(p.tca.report_id(order_id))
            post["surveillance_case_ids"] = [c["case_id"] for c in p.surveillance.list_cases(
                conn, account_ids=[workflow["account_id"]])]
            workflow["post_trade"] = post
            self._save(conn, workflow)

    # -- read models ---------------------------------------------------------------------

    def get(self, workflow_id: str, principal: Principal) -> Dict[str, Any]:
        principal.require(READ)
        p = self.platform
        with p.db.transaction() as conn:
            workflow = self._load(conn, workflow_id)
            principal.require_account(workflow["account_id"])
            outputs = {doc["doc_id"].split(":", 1)[1]: doc["body"]
                       for doc in list_documents(conn, "agent_output", correlation_id=workflow_id)}
            detail = dict(workflow, outputs=outputs)
            if workflow.get("proposal_id"):
                detail["proposal"] = self.proposal_view(conn, workflow["proposal_id"])
        return detail

    def list(self, principal: Principal) -> List[Dict[str, Any]]:
        principal.require(READ)
        with self.platform.db.transaction() as conn:
            rows = fetch_all(conn, "SELECT body FROM workflows ORDER BY created_at, workflow_id")
        out = []
        for row in rows:
            body = json.loads(row["body"])
            if body["account_id"] in principal.accounts:
                out.append({k: body.get(k) for k in ("workflow_id", "account_id", "portfolio_id", "state",
                                                     "created_by", "created_at", "updated_at", "request",
                                                     "proposal_id", "summary", "scenario_id")})
        return out

    def proposal_view(self, conn: Connection, proposal_id: str) -> Dict[str, Any]:
        """Immutable terms, policy findings, approval and resulting orders for one proposal."""
        p = self.platform
        row = p.proposals.row(conn, proposal_id)
        proposal = p.proposals.load(conn, proposal_id)
        approval = p.approvals.for_proposal(conn, proposal_id)
        approval_view = None
        if approval:
            approval_view = json.loads(approval["body"])
            approval_view["nonce"] = "[redacted]"
            approval_view["consumed_at"] = approval["consumed_at"]
        orders = p.oms.list(conn, proposal_id=proposal_id)
        return {
            "proposal": proposal.model_dump(mode="json"),
            "proposal_hash": row["proposal_hash"],
            "status": row["status"],
            "workflow_id": row["workflow_id"],
            "policy_decisions": p.policy.decisions_for(conn, proposal_id),
            "approval": approval_view,
            "orders": [o.model_dump(mode="json") for o in orders],
        }

    def evidence_package(self, workflow_id: str, principal: Principal) -> Dict[str, Any]:
        """Everything needed to reconstruct the decision: research, proposal, policy, approval, route, fills, postings."""
        principal.require(READ)
        p = self.platform
        with p.db.transaction() as conn:
            workflow = self._load(conn, workflow_id)
            principal.require_account(workflow["account_id"])
            evidence = [d["body"] for d in list_documents(conn, "evidence", correlation_id=workflow_id, limit=1000)]
            known = {e["evidence_id"] for e in evidence}
            for evidence_id in (workflow.get("agent") or {}).get("evidence_ids", []):
                if evidence_id not in known:
                    row = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'evidence' AND doc_id = :d",
                                    {"d": evidence_id})
                    if row:
                        evidence.append(json.loads(row["body"]))
            proposal = self.proposal_view(conn, workflow["proposal_id"]) if workflow.get("proposal_id") else None
            orders = []
            for order_id in workflow.get("order_ids", []):
                order = p.oms.get(conn, order_id)
                route = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'route_plan' AND doc_id = :d",
                                  {"d": order_id})
                tca = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'tca_report' AND doc_id = :d",
                                {"d": p.tca.report_id(order_id)})
                venue = p.execution.venue_record(conn, order.client_order_id)
                fills = p.oms.fills(conn, order_id)
                postings = fetch_all(conn, "SELECT body FROM journal_entries WHERE fill_ref IN ("
                                           + ", ".join(f":f{i}" for i in range(len(fills))) + ") ORDER BY seq",
                                     {f"f{i}": f.fill_id for i, f in enumerate(fills)}) if fills else []
                orders.append({
                    "order": order.model_dump(mode="json"),
                    "execution_reports": [r.model_dump(mode="json") for r in p.oms.reports(conn, order_id)],
                    "fills": [f.model_dump(mode="json") for f in fills],
                    "journal_entries": [json.loads(r["body"]) for r in postings],
                    "route_plan": json.loads(route["body"]) if route else None,
                    "tca_report": json.loads(tca["body"]) if tca else None,
                    "fix_session": (venue or {}).get("fix"),
                })
            audit = [a.model_dump(mode="json") for a in list_audit(conn, correlation_id=workflow_id, limit=5000)]
            full_chain = verify_audit_chain([a.model_dump(mode="json") for a in list_audit(conn, limit=5000)])
            post = workflow.get("post_trade") or {}
            risk_doc = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'risk_report' AND doc_id = :d",
                                 {"d": post.get("risk_report_id")}) if post.get("risk_report_id") else None
            snapshot_doc = fetch_one(conn, "SELECT body FROM documents WHERE kind = 'portfolio_snapshot' AND"
                                           " doc_id = :d", {"d": post.get("portfolio_snapshot_id")}
                                     ) if post.get("portfolio_snapshot_id") else None
            cases = p.surveillance.list_cases(conn, account_ids=[workflow["account_id"]])
            trial_balance = {k: str(v) for k, v in p.ledger.trial_balance(conn, workflow["portfolio_id"]).items()}
            events = [e.model_dump(mode="json") for e in events_for(conn, correlation_id=workflow_id)]
            outputs = {d["doc_id"].split(":", 1)[1]: d["body"]
                       for d in list_documents(conn, "agent_output", correlation_id=workflow_id)}
        package = {
            "workflow": workflow,
            "agent_outputs": outputs,
            "evidence": sorted(evidence, key=lambda e: e["evidence_id"]),
            "proposal": proposal,
            "orders": orders,
            "post_trade": {"risk_report": json.loads(risk_doc["body"]) if risk_doc else None,
                           "portfolio_snapshot": json.loads(snapshot_doc["body"]) if snapshot_doc else None,
                           "surveillance_cases": cases, "ledger_trial_balance": trial_balance},
            "events": events,
            "audit_timeline": audit,
            "audit_chain": full_chain,
            "mode": p.settings.mode,
            "disclaimer": "Offline paper trading on synthetic data. No real order, broker, market data or money.",
        }
        package["package_hash"] = canonical_hash(package)
        return package
