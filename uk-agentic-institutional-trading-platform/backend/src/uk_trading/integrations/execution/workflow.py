"""Project 12 adapter: the sibling's deterministic proposal/approval workflow.

The flagship keeps its own orchestrator and durable state. This adapter only
*reuses* ``multi-broker-agentic-trading-platform`` (package ``mbatp``):

* the sibling workflow state machine as data plus a transition guard
  (``mbatp.state_machine.VALID_TRANSITIONS``);
* the sibling's real research -> proposal -> policy -> approval -> simulated
  execution -> reconciliation run, end to end, on its own synthetic fixtures;
* thin pass-throughs for canonical proposal hashing, approval binding and the
  two-broker allocation comparison.

State vocabulary mapping (sibling -> flagship ``WorkflowState``)::

    INIT                               -> (none: pre-workflow)
    RESEARCH                           -> RESEARCHING
    PROPOSAL                           -> PROPOSED
    POLICY                             -> PROPOSED   (policy runs while PROPOSED)
    APPROVAL                           -> AWAITING_APPROVAL
    SIMULATED_EXECUTION                -> SUBMITTED
    RECONCILE                          -> FILLED     (filled, reconciliation pending)
    COMPLETED                          -> RECONCILED
    REJECTED_POLICY, REJECTED_APPROVAL -> REJECTED
    EXPIRED_APPROVAL                   -> EXPIRED
    HALTED_BROKER_OUTAGE               -> UNKNOWN
    AMBIGUOUS_RECONCILIATION_REQUIRED  -> UNKNOWN
    HALTED_KILL_SWITCH                 -> FAILED
    HALTED_SECURITY_VIOLATION          -> FAILED

Flagship states with no sibling equivalent: ``APPROVED`` (the sibling moves
straight from APPROVAL to SIMULATED_EXECUTION; the signed approval record is
the evidence), ``PARTIALLY_FILLED`` (sibling fills are all-or-nothing) and
``CANCELLED`` (the sibling workflow has no cancel path).

Everything runs on the sibling's in-memory mock brokers at its fixed replay
clock. No broker, network or credential is involved.
"""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

from mbatp import __version__ as SIBLING_VERSION
from mbatp.approval import ApprovalService
from mbatp.demo import (
    EXPLICIT_ACCOUNTS,
    FIXED_DEMO_CLOCK_ISO,
    build_platform_stack,
    run_happy_path_scenario,
)
from mbatp.models import (
    ApprovalRecord,
    OrderSide,
    PaperOrderIntent,
    PrincipalRole,
    TradingMode,
    compute_proposal_hash,
)
from mbatp.models import OrderType as SiblingOrderType
from mbatp.models import PolicyDecision as SiblingPolicyDecision
from mbatp.models import WorkflowState as SiblingState
from mbatp.models import (
    to_decimal as sibling_to_decimal,
)
from mbatp.paper_oms import OMSExecutionBlockedError
from mbatp.state_machine import TERMINAL_STATES, VALID_TRANSITIONS
from mbatp.workflow import WorkflowRunResult

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import (
    AdapterEvidence,
    ApprovalDecision,
    Instrument,
    PolicyResult,
    Side,
    WorkflowState,
)
from uk_trading.domain.money import dec_str, to_decimal
from uk_trading.integrations.base import IntegrationAdapter

# Sibling state name -> flagship state (None: no flagship equivalent).
STATE_MAP: dict[str, Optional[WorkflowState]] = {
    "INIT": None,
    "RESEARCH": WorkflowState.RESEARCHING,
    "PROPOSAL": WorkflowState.PROPOSED,
    "POLICY": WorkflowState.PROPOSED,
    "APPROVAL": WorkflowState.AWAITING_APPROVAL,
    "SIMULATED_EXECUTION": WorkflowState.SUBMITTED,
    "RECONCILE": WorkflowState.FILLED,
    "COMPLETED": WorkflowState.RECONCILED,
    "REJECTED_POLICY": WorkflowState.REJECTED,
    "REJECTED_APPROVAL": WorkflowState.REJECTED,
    "EXPIRED_APPROVAL": WorkflowState.EXPIRED,
    "HALTED_BROKER_OUTAGE": WorkflowState.UNKNOWN,
    "AMBIGUOUS_RECONCILIATION_REQUIRED": WorkflowState.UNKNOWN,
    "HALTED_KILL_SWITCH": WorkflowState.FAILED,
    "HALTED_SECURITY_VIOLATION": WorkflowState.FAILED,
}

FLAGSHIP_STATES_WITHOUT_SIBLING_EQUIVALENT: tuple[WorkflowState, ...] = (
    WorkflowState.APPROVED,
    WorkflowState.PARTIALLY_FILLED,
    WorkflowState.CANCELLED,
)

SCENARIOS: tuple[str, ...] = ("approved", "policy_denied", "human_rejected")

# Key under ``Instrument.venue_ids`` holding the sibling instrument id.
VENUE_KEY = "mbatp"

_REFERENCE_INSTRUMENT = "LSE:ULVR"
_HUMAN_APPROVER = "human.approver@uk-desk"


def _approve(intent: PaperOrderIntent, _decision: SiblingPolicyDecision, service: ApprovalService) -> ApprovalRecord:
    return service.decide(
        intent_id=intent.intent_id,
        approved=True,
        approver_id=_HUMAN_APPROVER,
        approver_role=PrincipalRole.HUMAN_APPROVER,
        reason="Reviewed two-broker comparison, exposure caps, and exact proposal hash.",
        expected_proposal_hash=intent.proposal_hash(),
    )


def _reject(intent: PaperOrderIntent, _decision: SiblingPolicyDecision, service: ApprovalService) -> ApprovalRecord:
    return service.decide(
        intent_id=intent.intent_id,
        approved=False,
        approver_id=_HUMAN_APPROVER,
        approver_role=PrincipalRole.HUMAN_APPROVER,
        reason="Desk declines the trade pending further review.",
        expected_proposal_hash=intent.proposal_hash(),
    )


class WorkflowAdapter(IntegrationAdapter):
    project_number = 12
    project_dir = "multi-broker-agentic-trading-platform"
    capability = "WorkflowAdapter"
    responsibility = "Existing deterministic proposal and approval workflow"
    required_proof = (
        "reuse the existing deterministic research->proposal->policy->approval->simulated "
        "execution->reconciliation workflow logic; one approved paper trade and one denied trade"
    )
    operations = [
        "state_mapping",
        "allowed_transitions",
        "flagship_transitions",
        "validate_transition",
        "run_reference_workflow",
        "proposal_hash",
        "approval_binding_check",
        "compare_broker_allocations",
    ]
    limitations = [
        "run_reference_workflow, approval_binding_check and compare_broker_allocations run only on the "
        "sibling's own synthetic fixture (fixtures/uk_market_fixture.json) at its fixed replay clock "
        f"{FIXED_DEMO_CLOCK_ISO}; flagship quotes, accounts and snapshots cannot be injected",
        "sibling universe is LSE:AZN, LSE:SHEL, LSE:ULVR, LSE:HSBA, LSE:ISF quoted in GBP (pounds, not GBX); "
        "VOD and BARC have no sibling quote; gilts, FX and non-GBP instruments are unsupported",
        "two fictional paper accounts of roughly GBP 50k each, not the flagship GBP 10m NAV",
        "flagship states APPROVED, PARTIALLY_FILLED and CANCELLED have no sibling equivalent; "
        "validate_transition raises CapabilityUnsupported for them",
        "sibling fills are single, immediate and all-or-nothing at the limit price",
        "sibling approvals are HMAC-signed with an in-process demo key; the signature is not a flagship Approval",
        "sibling proposal hash covers a single-leg PaperOrderIntent, not the flagship multi-leg OrderProposal",
    ]

    # -- paths ---------------------------------------------------------------

    def _paths(self) -> tuple[Path, Path, Path]:
        return (
            self.fixture_path("configs", "platform_config.json"),
            self.fixture_path("configs", "broker_registry.json"),
            self.fixture_path("fixtures", "uk_market_fixture.json"),
        )

    def _fixture_info(self) -> dict[str, Any]:
        config, registry, fixture = self._paths()
        raw = json.loads(fixture.read_text(encoding="utf-8"))
        return {
            "fixture_id": raw.get("fixture_id"),
            "clock_utc": FIXED_DEMO_CLOCK_ISO,
            "instruments": sorted(raw.get("quotes", {})),
            "price_unit": "GBP",
            "accounts": dict(EXPLICIT_ACCOUNTS),
            "sha256": {
                "fixtures/uk_market_fixture.json": file_sha256(fixture),
                "configs/platform_config.json": file_sha256(config),
                "configs/broker_registry.json": file_sha256(registry),
            },
        }

    def _stack(self) -> dict[str, Any]:
        config, registry, fixture = self._paths()
        try:
            return build_platform_stack(config_path=config, registry_path=registry, fixture_path=fixture)
        except Exception as exc:  # sibling construction failure is an integration error
            raise IntegrationFailure(
                f"{self.capability}: sibling stack could not be built: {exc}",
                details={"project": self.project_dir},
            ) from exc

    # -- (a) state machine as data + guard ------------------------------------

    def state_mapping(self) -> dict[str, Any]:
        """Sibling state -> flagship ``WorkflowState`` value (``None`` when there is no equivalent)."""
        return {
            "sibling_to_flagship": {
                name: (mapped.value if mapped is not None else None) for name, mapped in STATE_MAP.items()
            },
            "flagship_without_sibling_equivalent": [s.value for s in FLAGSHIP_STATES_WITHOUT_SIBLING_EQUIVALENT],
            "sibling_without_flagship_equivalent": [n for n, mapped in STATE_MAP.items() if mapped is None],
            "sibling_terminal_states": sorted(s.value for s in TERMINAL_STATES),
            "sibling_initial_state": SiblingState.INIT.value,
        }

    def allowed_transitions(self) -> dict[str, list[str]]:
        """The sibling's ``VALID_TRANSITIONS`` as data, in sibling state names."""
        missing = {s.value for s in SiblingState} - set(STATE_MAP)
        if missing:
            raise IntegrationFailure(
                f"{self.capability}: sibling states without a documented mapping: {sorted(missing)}"
            )
        return {
            state.value: sorted(target.value for target in VALID_TRANSITIONS.get(state, frozenset()))
            for state in SiblingState
        }

    def flagship_transitions(self) -> dict[str, list[str]]:
        """Sibling edges projected onto flagship states through ``STATE_MAP``.

        An edge ``a -> b`` is kept when both ends map to distinct flagship
        states. States without a sibling equivalent never appear.
        """
        projected: dict[str, set] = {}
        for source, targets in self.allowed_transitions().items():
            mapped_source = STATE_MAP[source]
            if mapped_source is None:
                continue
            bucket = projected.setdefault(mapped_source.value, set())
            for target in targets:
                mapped_target = STATE_MAP[target]
                if mapped_target is not None and mapped_target != mapped_source:
                    bucket.add(mapped_target.value)
        return {state: sorted(targets) for state, targets in sorted(projected.items())}

    def validate_transition(self, from_state: Any, to_state: Any) -> None:
        """Guard a transition against the sibling state machine.

        Both arguments must use the same vocabulary: sibling state names
        (``"POLICY"``) or flagship ``WorkflowState`` values (the two sets are
        disjoint). Raises ``ValidationFailure`` for an illegal or unknown
        transition and ``CapabilityUnsupported`` when a flagship state has no
        sibling equivalent, so the flagship orchestrator must own that edge.
        """
        source, target = self._state_name(from_state), self._state_name(to_state)
        sibling_names = {s.value for s in SiblingState}
        flagship_names = {s.value for s in WorkflowState}
        details = {"from_state": source, "to_state": target}
        if source in sibling_names and target in sibling_names:
            if target not in self.allowed_transitions()[source]:
                raise ValidationFailure(
                    f"illegal workflow transition {source} -> {target} (sibling state machine)", details=details
                )
            return
        if source in flagship_names and target in flagship_names:
            uncovered = {s.value for s in FLAGSHIP_STATES_WITHOUT_SIBLING_EQUIVALENT}
            if source in uncovered or target in uncovered:
                raise CapabilityUnsupported(
                    f"transition {source} -> {target} involves a flagship state the sibling workflow does not model",
                    details=details,
                )
            if target not in self.flagship_transitions().get(source, []):
                raise ValidationFailure(
                    f"illegal workflow transition {source} -> {target} (projected sibling state machine)",
                    details=details,
                )
            return
        raise ValidationFailure(
            "unknown workflow state or mixed sibling/flagship vocabulary", details=details
        )

    @staticmethod
    def _state_name(state: Any) -> str:
        if isinstance(state, (WorkflowState, SiblingState)):
            return state.value
        if isinstance(state, str) and state:
            return state
        raise ValidationFailure(f"workflow state must be a state name, got {type(state).__name__}")

    # -- (b) reference workflow -------------------------------------------------

    def run_reference_workflow(self, scenario: str) -> dict[str, Any]:
        """Run the sibling's real workflow end to end on its fixture.

        ``approved``: BUY 100 LSE:ULVR, policy passes, a human approves, the
        paper OMS fills and reconciles. ``policy_denied``: BUY 1000 LSE:ULVR
        breaches the sibling's risk limits and stops at REJECTED_POLICY.
        ``human_rejected``: policy passes, the human rejects, nothing executes.
        """
        if scenario not in SCENARIOS:
            raise ValidationFailure(
                f"unknown reference scenario {scenario!r}", details={"supported": list(SCENARIOS)}
            )
        config, registry, fixture = self._paths()
        try:
            if scenario == "approved":
                result, stack = run_happy_path_scenario(config, registry, fixture)
            else:
                stack = self._stack()
                result = stack["workflow"].run(
                    correlation_id=f"CORR-FLAGSHIP-{scenario.upper().replace('_', '-')}",
                    intent_id=f"INT-FLAGSHIP-{scenario.upper().replace('_', '-')}",
                    instrument=_REFERENCE_INSTRUMENT,
                    side=OrderSide.BUY,
                    quantity=Decimal("1000") if scenario == "policy_denied" else Decimal("100"),
                    explicit_accounts=EXPLICIT_ACCOUNTS,
                    approval_fn=_approve if scenario == "policy_denied" else _reject,
                )
        except IntegrationFailure:
            raise
        except Exception as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling workflow raised {type(exc).__name__}: {exc}",
                details={"scenario": scenario},
            ) from exc
        return self._normalise_run(scenario, result, stack)

    def _normalise_run(self, scenario: str, result: WorkflowRunResult, stack: dict[str, Any]) -> dict[str, Any]:
        raw = result.to_dict()
        trail: list[dict[str, Any]] = []
        flagship_path: list[str] = []
        for transition in raw["transitions"]:
            mapped_from = STATE_MAP[transition["from_state"]]
            mapped_to = STATE_MAP[transition["to_state"]]
            trail.append(
                {
                    **transition,
                    "flagship_from": mapped_from.value if mapped_from else None,
                    "flagship_to": mapped_to.value if mapped_to else None,
                }
            )
            if mapped_to is not None and (not flagship_path or flagship_path[-1] != mapped_to.value):
                flagship_path.append(mapped_to.value)

        decision = raw["policy_decision"]
        policy: Optional[dict[str, Any]] = None
        if decision is not None:
            failed = [c["rule_id"] for c in decision["checks"] if not c["passed"]]
            policy = {
                "result": (PolicyResult.PASS if decision["allowed"] else PolicyResult.DENY).value,
                "allowed": decision["allowed"],
                "security_violation": decision["security_violation"],
                "summary": decision["summary"],
                "policy_version": decision["policy_version"],
                "config_version": decision["config_version"],
                "evaluated_utc": decision["evaluated_utc"],
                "proposal_hash": decision["proposal_hash"],
                "checks_total": len(decision["checks"]),
                "failed_rule_ids": failed,
                "checks": decision["checks"],
            }

        record = raw["approval_record"]
        approval: Optional[dict[str, Any]] = None
        if record is not None:
            approval = dict(record)
            approval["decision"] = (
                ApprovalDecision.APPROVE if record["approved"] else ApprovalDecision.REJECT
            ).value
            approval["bound_to_proposal_hash"] = bool(
                raw["intent"] is not None and record["proposal_hash"] == raw["intent"]["proposal_hash"]
            )

        receipt = raw["execution_receipt"]
        fills: list[dict[str, Any]] = []
        if receipt is not None and receipt["fill_price"] is not None:
            quantity = to_decimal(receipt["quantity"], field="fill quantity")
            price = to_decimal(receipt["fill_price"], field="fill price")
            fills.append(
                {
                    "oms_order_id": receipt["oms_order_id"],
                    "broker_order_id": receipt["broker_order_id"],
                    "broker_id": receipt["broker_id"],
                    "account_id": receipt["account_id"],
                    "instrument": receipt["instrument"],
                    "side": receipt["side"],
                    "quantity": dec_str(quantity),
                    "price": dec_str(price),
                    "price_unit": "GBP",
                    "gross_amount_gbp": dec_str(quantity * price),
                    "commission_gbp": dec_str(to_decimal(receipt["commission_gbp"], field="commission")),
                    "status": receipt["status"],
                    "executed_utc": receipt["submitted_utc"],
                    "simulated": True,
                }
            )

        audit = stack["audit"]
        chain_valid, chain_error = audit.verify_chain()
        entries = audit.entries
        final_flagship = STATE_MAP[raw["final_state"]]
        return {
            "scenario": scenario,
            "mode": "OFFLINE_SIMULATION",
            "sibling_version": SIBLING_VERSION,
            "correlation_id": raw["correlation_id"],
            "final_state": raw["final_state"],
            "flagship_final_state": final_flagship.value if final_flagship else None,
            "executed": bool(fills),
            "state_trail": trail,
            "sibling_state_path": [t["to_state"] for t in raw["transitions"]],
            "flagship_state_path": flagship_path,
            "proposal": raw["intent"],
            "proposal_hash": raw["intent"]["proposal_hash"] if raw["intent"] else None,
            "allocation_options": raw["allocation_options"],
            "flagged_evidence_ids": raw["flagged_evidence_ids"],
            "policy": policy,
            "approval": approval,
            "execution_receipt": receipt,
            "fills": fills,
            "reconciliation": raw["reconciliation_report"],
            "halt_reason": raw["halt_reason"],
            "audit": {
                "entries": len(entries),
                "event_types": [e.event_type for e in entries],
                "chain_valid": chain_valid,
                "chain_error": chain_error,
                "last_entry_hash": entries[-1].entry_hash if entries else None,
            },
            "fixture": self._fixture_info(),
        }

    # -- (c) reusable sibling pieces ---------------------------------------------

    def proposal_hash(self, intent: dict[str, Any]) -> str:
        """Sibling canonical SHA-256 over a single-leg paper order intent.

        ``intent`` uses the sibling field names (see
        ``mbatp.models.PaperOrderIntent``); quantity and limit price are
        decimal strings, the limit price is in GBP. Any change to a bound
        field changes the hash.
        """
        return compute_proposal_hash(self._intent_from_dict(intent))

    @staticmethod
    def _intent_from_dict(intent: dict[str, Any]) -> PaperOrderIntent:
        required = (
            "intent_id", "correlation_id", "broker_id", "account_id", "instrument", "side", "quantity",
            "limit_price", "currency", "proposer_id", "created_utc", "expires_utc", "quote_timestamp_utc",
            "config_version", "policy_version",
        )
        missing = [key for key in required if intent.get(key) in (None, "")]
        if missing:
            raise ValidationFailure("sibling intent is missing fields", details={"missing": missing})
        try:
            mode = TradingMode(str(intent.get("mode", "paper")))
            if mode == TradingMode.LIVE:
                raise ValidationFailure("live mode does not exist; only paper intents can be hashed")
            return PaperOrderIntent(
                intent_id=str(intent["intent_id"]),
                correlation_id=str(intent["correlation_id"]),
                mode=mode,
                broker_id=str(intent["broker_id"]),
                account_id=str(intent["account_id"]),
                instrument=str(intent["instrument"]),
                side=OrderSide(str(intent["side"])),
                quantity=sibling_to_decimal(intent["quantity"], "quantity"),
                order_type=SiblingOrderType(str(intent.get("order_type", "LIMIT"))),
                limit_price=sibling_to_decimal(intent["limit_price"], "limit_price"),
                currency=str(intent["currency"]),
                proposer_id=str(intent["proposer_id"]),
                proposer_role=PrincipalRole(str(intent.get("proposer_role", "research_agent"))),
                created_utc=str(intent["created_utc"]),
                expires_utc=str(intent["expires_utc"]),
                quote_timestamp_utc=str(intent["quote_timestamp_utc"]),
                evidence_ids=tuple(str(e) for e in intent.get("evidence_ids", ())),
                rationale=str(intent.get("rationale", "")),
                config_version=str(intent["config_version"]),
                policy_version=str(intent["policy_version"]),
            )
        except ValueError as exc:
            raise ValidationFailure(f"invalid sibling intent: {exc}") from exc

    def approval_binding_check(self) -> dict[str, Any]:
        """Prove the sibling approval is bound to the exact proposal terms.

        Queues the reference proposal, has a human approve it, then asks the
        sibling ``ApprovalService.verify`` / ``PaperOMS`` to accept the
        original, a quantity-tampered and a price-tampered intent, a
        model-role approval and an approval used after its TTL.
        """
        stack = self._stack()
        service: ApprovalService = stack["approval_service"]
        queued = stack["workflow"].run(
            correlation_id="CORR-FLAGSHIP-BIND",
            intent_id="INT-FLAGSHIP-BIND",
            instrument=_REFERENCE_INSTRUMENT,
            side=OrderSide.BUY,
            quantity=Decimal("100"),
            explicit_accounts=EXPLICIT_ACCOUNTS,
            approval_fn=None,
        )
        intent, decision, bundle = queued.intent, queued.policy_decision, queued.research_bundle
        if intent is None or decision is None or bundle is None or queued.final_state != SiblingState.APPROVAL:
            raise IntegrationFailure(f"{self.capability}: sibling did not queue the reference proposal")

        model_blocked, model_reason = False, ""
        try:
            service.decide(
                intent_id=intent.intent_id,
                approved=True,
                approver_id=intent.proposer_id,
                approver_role=PrincipalRole.RESEARCH_AGENT,
                reason="model attempts to approve its own proposal",
            )
        except PermissionError as exc:
            model_blocked, model_reason = True, str(exc)

        record = _approve(intent, decision, service)
        original_ok, original_msg = service.verify(intent, record)
        qty_ok, qty_msg = service.verify(replace(intent, quantity=Decimal("150")), record)
        price_ok, price_msg = service.verify(replace(intent, limit_price=Decimal("46.30")), record)

        stack["clock"].advance(seconds=stack["config"].approval_ttl_seconds + 1)
        expired_blocked, expired_reason = False, ""
        try:
            stack["paper_oms"].submit_approved_intent(
                intent=intent,
                policy_decision=decision,
                approval=record,
                pre_snapshot=bundle.snapshots[intent.broker_id],
            )
        except OMSExecutionBlockedError as exc:
            expired_blocked, expired_reason = True, str(exc)

        return {
            "proposal_hash": intent.proposal_hash(),
            "approval_id": record.approval_id,
            "approval_proposal_hash": record.proposal_hash,
            "approver_role": record.approver_role.value,
            "approval_ttl_seconds": stack["config"].approval_ttl_seconds,
            "original_verified": original_ok,
            "original_message": original_msg,
            "tampered_quantity_verified": qty_ok,
            "tampered_quantity_message": qty_msg,
            "tampered_price_verified": price_ok,
            "tampered_price_message": price_msg,
            "model_approval_blocked": model_blocked,
            "model_approval_message": model_reason,
            "expired_approval_blocked": expired_blocked,
            "expired_approval_message": expired_reason,
            "fixture": self._fixture_info(),
        }

    def sibling_instrument_id(self, instrument: Instrument) -> str:
        """Sibling id for a flagship instrument: ``venue_ids["mbatp"]`` or ``LSE:<symbol>`` for XLON listings."""
        explicit = instrument.venue_ids.get(VENUE_KEY)
        if explicit:
            return explicit
        if "XLON" in instrument.venue_ids:
            return f"LSE:{instrument.symbol}"
        raise CapabilityUnsupported(
            f"{instrument.instrument_id} has no sibling instrument id (venue_ids['{VENUE_KEY}'] or an XLON listing)",
            details={"instrument_id": instrument.instrument_id},
        )

    def compare_broker_allocations(self, instrument: Instrument, side: Side, quantity: Decimal) -> list[dict[str, Any]]:
        """Sibling two-broker allocation comparison for one hypothetical order.

        Prices, notionals and costs are GBP (pounds) from the sibling fixture;
        options are ordered eligible first, then cheapest. Nothing is routed.
        """
        if not isinstance(quantity, Decimal) or quantity <= 0:
            raise ValidationFailure("quantity must be a positive Decimal")
        sibling_id = self.sibling_instrument_id(instrument)
        fixture = self._fixture_info()
        if sibling_id not in fixture["instruments"]:
            raise CapabilityUnsupported(
                f"{sibling_id} is not quoted in the sibling fixture",
                details={"instrument_id": instrument.instrument_id, "available": fixture["instruments"]},
            )
        stack = self._stack()
        try:
            bundle = stack["research_agent"].collect_research_and_compare_brokers(
                correlation_id=f"CORR-FLAGSHIP-COMPARE-{instrument.instrument_id}",
                instrument=sibling_id,
                side=OrderSide(side.value),
                quantity=quantity,
                explicit_accounts=EXPLICIT_ACCOUNTS,
            )
        except Exception as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling allocation comparison raised {type(exc).__name__}: {exc}"
            ) from exc
        options = []
        for option in bundle.allocation_options:
            row = option.to_dict()
            row["quantity"] = dec_str(option.quantity)
            row["instrument_id"] = instrument.instrument_id
            row["price_unit"] = "GBP"
            row["fixture_clock_utc"] = fixture["clock_utc"]
            options.append(row)
        return options

    # -- contract -----------------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        approved = self.run_reference_workflow("approved")
        denied = self.run_reference_workflow("policy_denied")
        rejected = self.run_reference_workflow("human_rejected")
        binding = self.approval_binding_check()
        if approved["final_state"] != "COMPLETED" or not approved["fills"]:
            raise IntegrationFailure(f"{self.capability}: sibling approved scenario did not complete")
        if denied["fills"] or rejected["fills"]:
            raise IntegrationFailure(f"{self.capability}: a denied scenario produced a fill")
        transitions = self.allowed_transitions()
        summary = {
            "sibling_version": SIBLING_VERSION,
            "fixture_clock_utc": FIXED_DEMO_CLOCK_ISO,
            "states": len(transitions),
            "edges": sum(len(v) for v in transitions.values()),
            "approved": {
                "state_path": approved["sibling_state_path"],
                "flagship_state_path": approved["flagship_state_path"],
                "proposal_hash": approved["proposal_hash"],
                "policy_result": approved["policy"]["result"],
                "approval_decision": approved["approval"]["decision"],
                "fill": {k: approved["fills"][0][k] for k in ("broker_id", "instrument", "quantity", "price", "commission_gbp")},
                "reconciled": approved["reconciliation"]["matched"],
                "audit_entries": approved["audit"]["entries"],
                "audit_chain_valid": approved["audit"]["chain_valid"],
            },
            "policy_denied": {
                "final_state": denied["final_state"],
                "failed_rule_ids": denied["policy"]["failed_rule_ids"],
                "fills": len(denied["fills"]),
            },
            "human_rejected": {
                "final_state": rejected["final_state"],
                "approval_decision": rejected["approval"]["decision"],
                "fills": len(rejected["fills"]),
            },
            "approval_binding": {
                key: binding[key]
                for key in (
                    "original_verified", "tampered_quantity_verified", "tampered_price_verified",
                    "model_approval_blocked", "expired_approval_blocked",
                )
            },
            "result_hashes": {
                "approved": canonical_hash(approved),
                "policy_denied": canonical_hash(denied),
                "human_rejected": canonical_hash(rejected),
            },
        }
        return self.evidence(
            invoked=[
                "mbatp.state_machine.VALID_TRANSITIONS",
                "mbatp.demo.build_platform_stack",
                "mbatp.demo.run_happy_path_scenario",
                "mbatp.workflow.TradingPlatformWorkflow.run",
                "mbatp.approval.ApprovalService.decide",
                "mbatp.approval.ApprovalService.verify",
                "mbatp.paper_oms.PaperOMS.submit_approved_intent",
                "mbatp.paper_oms.PaperOMS.reconcile",
                "mbatp.audit.AuditTrail.verify_chain",
            ],
            summary=summary,
        )
