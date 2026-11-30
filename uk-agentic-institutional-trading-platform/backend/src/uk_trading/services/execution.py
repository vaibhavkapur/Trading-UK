"""The privileged, deterministic paper-execution boundary.

Nothing outside this module can create an order. ``execute`` is an in-process
call that requires the ``execution_service`` principal; there is no HTTP route
to it. In one transaction it re-verifies the proposal hash, the independent
approval and its one-use nonce, the mode, the kill switch and a fresh policy
decision, reserves exposure and cash atomically and persists the orders. Only
then is anything "sent" -- and "sent" means the sibling router (29), FIX
simulator (25) and broker simulator (1-5); there is no network transport.

Submission rules:

* the send attempt is recorded before the venue is called;
* an ambiguous acknowledgement moves the order to ``UNKNOWN``; reservations
  stay held and nothing is resent automatically;
* reconciliation reads the venue-side record and applies missing reports
  idempotently before any further action is allowed;
* the actual route must lie inside the approved routing envelope, otherwise
  the order is rejected and a new proposal and approval are required.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.engine import Connection

from uk_trading.config import OFFLINE_SIMULATION, Settings
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    Conflict,
    IntegrationFailure,
    IntegrationTimeout,
    KillSwitchActive,
    ModeViolation,
    NotFound,
    PlatformError,
    PolicyDenied,
    ReconciliationRequired,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_json, to_canonical, utc_iso
from uk_trading.domain.models import (
    ExecutionReport,
    Instrument,
    Order,
    OrderProposal,
    OrderStatus,
    PolicyResult,
    Side,
)
from uk_trading.integrations.base import CapabilityRegistry
from uk_trading.persistence.db import Database, execute, fetch_one
from uk_trading.persistence.store import (
    OutboxDispatcher,
    Runtime,
    append_audit,
    append_event,
    put_document,
)
from uk_trading.services.approvals import (
    PROPOSAL_APPROVED,
    PROPOSAL_EXECUTION_ACCEPTED,
    ApprovalService,
    ProposalRepository,
)
from uk_trading.services.controls import KillSwitch, PolicyStore, Reservations, to_minor
from uk_trading.services.ledger import LedgerService
from uk_trading.services.market_data import MarketDataService
from uk_trading.services.oms import EXEC_REJECTED, FILL_TYPES, TERMINAL, OrderManagementSystem
from uk_trading.services.policy import (
    STAGE_PRE_SUBMISSION,
    PolicyService,
    cash_bucket,
    leg_notional,
    notional_bucket,
)
from uk_trading.services.security import EXECUTION_COMMAND, ORDER_CANCEL, ORDER_RECONCILE, Principal

ZERO = Decimal("0")
UNROUTED = "UNROUTED"
BROKER_CAPABILITY = {
    "ibkr": "IBKRBrokerAdapter",
    "trading212": "Trading212BrokerAdapter",
    "ig": "IGBrokerAdapter",
    "saxo": "SaxoBrokerAdapter",
    "oanda": "OandaBrokerAdapter",
}


@dataclass
class SimulationProfile:
    """Deterministic behaviour of the simulated venue for one submission.

    This is fault injection for scenarios and tests. It can only make the
    simulated venue behave worse (reject, go quiet, repeat itself); it cannot
    bypass any check on the platform side.
    """

    fill_schedule: Optional[List[Decimal]] = None  # None -> split 40/60 when divisible, else one fill
    leave_working: bool = False                     # acknowledge only; no fills
    venue_reject: Optional[str] = None              # venue rejects with this reason
    outage_before_send: bool = False                # venue unreachable: it never sees the order
    ambiguous_ack: bool = False                     # venue processes the order but the ack is lost
    duplicate_reports: bool = False                 # every report is delivered twice
    drop_reports_after: Optional[int] = None        # only the first N reports reach the platform
    per_leg: Dict[str, "SimulationProfile"] = field(default_factory=dict)

    def for_leg(self, leg_id: str) -> "SimulationProfile":
        return self.per_leg.get(leg_id, self)


class ExecutionService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        runtime: Runtime,
        *,
        registry: CapabilityRegistry,
        market: MarketDataService,
        proposals: ProposalRepository,
        approvals: ApprovalService,
        policy: PolicyService,
        policy_store: PolicyStore,
        kill_switch: KillSwitch,
        reservations: Reservations,
        oms: OrderManagementSystem,
        ledger: LedgerService,
        dispatcher: OutboxDispatcher,
    ) -> None:
        self.settings = settings
        self.db = db
        self.runtime = runtime
        self.registry = registry
        self.market = market
        self.proposals = proposals
        self.approvals = approvals
        self.policy = policy
        self.policy_store = policy_store
        self.kill_switch = kill_switch
        self.reservations = reservations
        self.oms = oms
        self.ledger = ledger
        self.dispatcher = dispatcher
        self.profile = SimulationProfile()
        self.router = registry.by_capability("SmartRouterAdapter")
        self.fix = registry.by_capability("FIXExecutionAdapter")
        self.gateway = registry.by_capability("BrokerGateway")

    # -- helpers ---------------------------------------------------------------

    def set_profile(self, profile: Optional[SimulationProfile]) -> None:
        self.profile = profile or SimulationProfile()

    def broker(self, broker_id: str) -> Any:
        try:
            return self.registry.by_capability(BROKER_CAPABILITY[broker_id])
        except KeyError as exc:
            raise CapabilityUnsupported(f"unknown broker {broker_id!r}", details={"broker_id": broker_id}) from exc

    def _audit(self, conn: Connection, principal: Principal, action: str, object_type: str, object_id: str,
               outcome: str, correlation_id: str, payload: Optional[Dict[str, Any]] = None) -> None:
        append_audit(conn, self.runtime, actor=principal.user_id, actor_role=principal.role.value, action=action,
                     object_type=object_type, object_id=object_id, outcome=outcome, correlation_id=correlation_id,
                     payload=payload or {})

    def estimate_costs(self, order: Order, instrument: Instrument) -> Dict[str, Any]:
        """Cost estimate from the sibling broker simulator and router (no state is changed)."""
        quote = self.market.quote(instrument.instrument_id)
        now = quote.as_of
        broker = self.broker(order.broker_id)
        reports = broker.execute_paper_order(order, instrument, quote, clock=now, fill_schedule=None)
        broker_fees = sum((r.fee_amount for r in reports if r.exec_type in FILL_TYPES), ZERO)
        return {"broker_id": order.broker_id, "broker_fees": broker_fees,
                "fee_currency": instrument.settlement_currency}

    # -- the privileged command --------------------------------------------------

    def execute(self, *, principal: Principal, proposal_id: str, approval_id: str, nonce: str,
                idempotency_key: str, submit: bool = True) -> Dict[str, Any]:
        """Accept an approved proposal for paper execution (privileged, in-process only)."""
        principal.require(EXECUTION_COMMAND)
        if not idempotency_key or len(idempotency_key) > 200:
            raise ValidationFailure("an idempotency key (1-200 characters) is required")
        correlation_id = "unknown"
        try:
            with self.db.transaction() as conn:
                previous = fetch_one(conn, "SELECT * FROM execution_commands WHERE idempotency_key = :k",
                                     {"k": idempotency_key})
                if previous:
                    if previous["proposal_id"] != proposal_id or previous["approval_id"] != approval_id:
                        raise Conflict("idempotency key was used for a different command",
                                       details={"reason_code": "IDEMPOTENCY_KEY_REUSED"})
                    body = json.loads(previous["body"])
                    body["replayed"] = True
                    return body
                row = self.proposals.row(conn, proposal_id)
                correlation_id = row["correlation_id"]
                principal.require_account(row["account_id"])
                proposal = self.proposals.load(conn, proposal_id)
                if self.settings.mode != OFFLINE_SIMULATION or proposal.mode.value != OFFLINE_SIMULATION:
                    raise ModeViolation("execution is only possible in OFFLINE_SIMULATION",
                                        details={"mode": self.settings.mode})
                if row["status"] != PROPOSAL_APPROVED:
                    raise Conflict(f"proposal is {row['status']}; only an APPROVED proposal can be executed",
                                   details={"reason_code": "PROPOSAL_NOT_APPROVED", "status": row["status"]})
                if self.kill_switch.is_active(conn):
                    raise KillSwitchActive("kill switch is active; no new submissions",
                                           details={"reason_code": "KILL_SWITCH_ACTIVE"})
                command_id = self.runtime.new_id(conn, "cmd")
                approval = self.approvals.verify_and_consume(conn, proposal, approval_id=approval_id, nonce=nonce,
                                                             command_id=command_id)
                decision = self.policy.evaluate(conn, proposal, stage=STAGE_PRE_SUBMISSION, market=self.market,
                                                actor=principal.user_id)
                if decision.result != PolicyResult.PASS:
                    raise PolicyDenied(
                        "pre-submission policy recheck denied the order",
                        details={"reason_codes": decision.reason_codes, "decision_id": decision.decision_id,
                                 "reason_code": decision.reason_codes[0] if decision.reason_codes else "DENIED"})
                orders = self._reserve_and_create_orders(conn, proposal, decision.policy_version)
                body = {
                    "command_id": command_id,
                    "proposal_id": proposal_id,
                    "approval_id": approval.approval_id,
                    "decision_id": decision.decision_id,
                    "order_ids": [o.order_id for o in orders],
                    "status": "ACCEPTED",
                    "replayed": False,
                }
                execute(
                    conn,
                    "INSERT INTO execution_commands (command_id, idempotency_key, proposal_id, approval_id, status,"
                    " created_at, body) VALUES (:c, :k, :p, :a, 'ACCEPTED', :t, :b)",
                    {"c": command_id, "k": idempotency_key, "p": proposal_id, "a": approval_id,
                     "t": utc_iso(self.runtime.now(conn)), "b": canonical_json(body)},
                )
                self.proposals.set_status(conn, proposal_id, PROPOSAL_EXECUTION_ACCEPTED)
                append_event(conn, self.runtime, event_type="ExecutionCommandAccepted", aggregate_id=proposal_id,
                             payload=body, correlation_id=correlation_id)
                self._audit(conn, principal, "execution.command", "proposal", proposal_id, "ACCEPTED",
                            correlation_id, dict(body, proposal_hash=proposal.proposal_hash(),
                                                 approver_id=approval.approver_id))
        except PlatformError as exc:
            # The command transaction rolled back completely: no order, no reservation,
            # no consumed nonce. Record the denial in its own transaction.
            with self.db.transaction() as conn:
                self._audit(conn, principal, "execution.command", "proposal", proposal_id, "DENIED", correlation_id,
                            {"code": exc.code, "message": exc.message,
                             "reason_code": exc.details.get("reason_code", exc.code),
                             "reason_codes": exc.details.get("reason_codes", [])})
            raise
        self.dispatcher.dispatch_pending()
        if submit:
            for order_id in body["order_ids"]:
                self.submit(order_id)
            self.dispatcher.dispatch_pending()
        return body

    def _reserve_and_create_orders(self, conn: Connection, proposal: OrderProposal, policy_version: str) -> List[Order]:
        policy = self.policy_store.active(conn)["policy"]
        pretrade = policy["pretrade_controls"]
        buffer = Decimal(str(policy["portfolio_limits"]["min_cash_buffer_gbp"]))
        now = self.runtime.now(conn)
        self.reservations.ensure_bucket(conn, notional_bucket(proposal.account_id),
                                        to_minor(Decimal(str(pretrade["max_gross_notional_gbp"]))), policy_version)
        orders: List[Order] = []
        for leg in proposal.legs:
            instrument = self.market.instrument(leg.instrument_id)
            notional = leg_notional(leg, instrument)
            order_id = self.runtime.new_id(conn, "ord")
            order = Order(
                order_id=order_id,
                client_order_id="CL" + order_id.split("-", 1)[1].upper(),
                proposal_id=proposal.proposal_id,
                leg_id=leg.leg_id,
                account_id=proposal.account_id,
                portfolio_id=proposal.portfolio_id,
                broker_id=UNROUTED,
                venue_id=UNROUTED,
                instrument_id=leg.instrument_id,
                side=leg.side,
                quantity=leg.quantity,
                order_type=leg.order_type,
                limit_price=leg.limit_price,
                quote_unit=leg.quote_unit,
                settlement_currency=leg.settlement_currency,
                created_at=now,
                correlation_id=proposal.correlation_id,
            )
            # Atomic conditional reservations: concurrent commands cannot jointly exceed a cap.
            self.reservations.reserve(conn, bucket=notional_bucket(proposal.account_id), order_ref=order_id,
                                      amount_minor=to_minor(notional))
            if leg.side == Side.BUY:
                currency = instrument.settlement_currency
                cash = self.ledger.cash_balance(conn, proposal.portfolio_id, proposal.account_id, self.market,
                                                currency)
                self.reservations.ensure_bucket(conn, cash_bucket(proposal.portfolio_id, currency),
                                                to_minor(max(ZERO, cash - buffer)), policy_version)
                per_leg_cost = proposal.estimated_costs_base / Decimal(len(proposal.legs))
                self.reservations.reserve(conn, bucket=cash_bucket(proposal.portfolio_id, currency),
                                          order_ref=order_id, amount_minor=to_minor(notional + per_leg_cost))
            self.oms.create(conn, order)
            orders.append(order)
        return orders

    # -- submission ----------------------------------------------------------------

    def _default_schedule(self, order: Order, instrument: Instrument) -> List[Decimal]:
        first = (order.quantity * Decimal("0.4")).quantize(Decimal("1"))
        if first > 0 and first < order.quantity and (first % instrument.lot_size) == 0:
            return [first, order.quantity - first]
        return [order.quantity]

    def _choose_broker(self, order: Order, instrument: Instrument, eligible: List[str], schedule: List[Decimal],
                       ) -> Tuple[str, List[str]]:
        reasons: List[str] = []
        for broker_id in eligible:
            try:
                self.gateway.ensure_supported(broker_id, instrument, order.order_type)
                capabilities = self.broker(broker_id).capabilities()
                if len(schedule) > 1 and not capabilities.supports_partial_fills:
                    raise CapabilityUnsupported(f"{broker_id} cannot simulate a partial-fill schedule")
                return broker_id, reasons
            except PlatformError as exc:
                reasons.append(f"{broker_id}: {exc.message}")
        raise CapabilityUnsupported("no broker in the approved envelope can take this order",
                                    details={"reasons": reasons})

    def submit(self, order_id: str) -> Order:
        """Route and send one accepted order. Safe to call again after a crash."""
        with self.db.transaction() as conn:
            order = self.oms.get(conn, order_id)
            if order.status != OrderStatus.PENDING_SUBMIT:
                return order
            proposal = self.proposals.load(conn, order.proposal_id)
            instrument = self.market.instrument(order.instrument_id)
            profile = self.profile.for_leg(order.leg_id)
            rejection: Optional[str] = None
            plan: Dict[str, Any] = {}
            broker_id = venue_id = UNROUTED
            schedule: List[Decimal] = []
            if self.kill_switch.is_active(conn):
                rejection = "KILL_SWITCH_ACTIVE"          # final deterministic boundary
            else:
                try:
                    quote = self.market.quote(order.instrument_id)
                    policy = self.policy_store.active(conn)["policy"]
                    self.market.assert_fresh(quote, self.runtime.now(conn),
                                             int(policy["pretrade_controls"]["max_quote_age_seconds"]))
                    plan = self.router.plan_route(order, instrument, quote, proposal.routing_envelope,
                                                  now=self.runtime.now(conn), fx_rates=self.market.fx_rates())
                    venue_id = str(plan["chosen_venue"])
                    if venue_id not in proposal.routing_envelope.eligible_venues:
                        raise CapabilityUnsupported("router chose a venue outside the approved envelope",
                                                    details={"venue_id": venue_id})
                    schedule = (list(profile.fill_schedule) if profile.fill_schedule is not None
                                else self._default_schedule(order, instrument))
                    broker_id, _ = self._choose_broker(order, instrument,
                                                       list(proposal.routing_envelope.eligible_brokers), schedule)
                except PlatformError as exc:
                    rejection = f"{exc.code}: {exc.message}"
            if rejection is not None:
                self.oms.mark_rejected(conn, order_id, reason=rejection)
                rejected = self.oms.mark_reconciled(conn, order_id, observation={
                    "never_sent": True, "reason": rejection})
                append_audit(conn, self.runtime, actor="svc.paper-execution", actor_role="execution_service",
                             action="order.submit", object_type="order", object_id=order_id, outcome="REJECTED",
                             correlation_id=order.correlation_id, payload={"reason": rejection})
            else:
                routed = self.oms.mark_submitted(conn, order_id, broker_id=broker_id, venue_id=venue_id)
                put_document(conn, self.runtime, kind="route_plan", doc_id=order_id,
                             body=to_canonical(plan), account_id=order.account_id,
                             correlation_id=order.correlation_id)
                append_audit(conn, self.runtime, actor="svc.paper-execution", actor_role="execution_service",
                             action="order.submit", object_type="order", object_id=order_id, outcome="SUBMITTED",
                             correlation_id=order.correlation_id,
                             payload={"broker_id": broker_id, "venue_id": venue_id,
                                      "selection_basis": plan.get("selection_basis"),
                                      "eligible_venues": plan.get("eligible_venues"),
                                      "envelope_venues": list(proposal.routing_envelope.eligible_venues)})
        if rejection is not None:
            self.dispatcher.dispatch_pending()
            return rejected
        return self._send(routed, instrument, schedule, profile)

    def _send(self, order: Order, instrument: Instrument, schedule: List[Decimal],
              profile: SimulationProfile) -> Order:
        """Call the simulated broker and venue; apply what comes back."""
        try:
            reports = self._venue_round_trip(order, instrument, schedule, profile)
        except Exception as exc:
            # Whatever went wrong after the send attempt was recorded, the outcome at the venue is
            # not known to us. The order becomes UNKNOWN and must be reconciled; nothing is resent.
            if not isinstance(exc, PlatformError):
                exc = IntegrationFailure(f"unexpected {exc.__class__.__name__} during submission")
            with self.db.transaction() as conn:
                unknown = self.oms.mark_unknown(conn, order.order_id, reason=f"{exc.code}: {exc.message}")
                append_audit(conn, self.runtime, actor="svc.paper-execution", actor_role="execution_service",
                             action="order.acknowledgement", object_type="order", object_id=order.order_id,
                             outcome="UNKNOWN", correlation_id=order.correlation_id,
                             payload={"reason": exc.message, "policy": "no automatic resend; reconcile first"})
            self.dispatcher.dispatch_pending()
            return unknown
        self._apply_reports(order.order_id, instrument, reports, duplicate=profile.duplicate_reports)
        return self._settle_if_terminal(order.order_id)

    def _venue_round_trip(self, order: Order, instrument: Instrument, schedule: List[Decimal],
                          profile: SimulationProfile) -> List[ExecutionReport]:
        if profile.outage_before_send:
            raise IntegrationTimeout("simulated broker/venue outage: no acknowledgement received",
                                     details={"venue_received": False})
        with self.db.transaction() as conn:
            now = self.runtime.tick(conn)
            existing = fetch_one(conn, "SELECT 1 AS x FROM venue_sim_orders WHERE client_order_id = :c",
                                 {"c": order.client_order_id})
        if existing:
            raise ReconciliationRequired("the venue already holds this client order id; reconcile, do not resend",
                                         details={"order_id": order.order_id})
        quote = self.market.quote(order.instrument_id)
        broker = self.broker(order.broker_id)
        if profile.venue_reject:
            fix_reports = [ExecutionReport(
                exec_id=f"{order.client_order_id}/REJECT-000001", order_id=order.order_id,
                client_order_id=order.client_order_id, broker_id=order.broker_id, venue_id=order.venue_id,
                sequence=1, exec_type=EXEC_REJECTED, leaves_quantity=ZERO, quote_unit=order.quote_unit,
                fee_currency=order.settlement_currency, settlement_currency=order.settlement_currency,
                executed_at=now, reject_reason=profile.venue_reject, source="simulated venue reject")]
            broker_reports: List[ExecutionReport] = []
            fix_summary: Dict[str, Any] = {"note": "venue reject injected by the simulation profile"}
        else:
            fill_schedule = [] if profile.leave_working else schedule
            if fill_schedule:
                broker_reports = broker.execute_paper_order(order, instrument, quote, clock=now,
                                                            fill_schedule=fill_schedule)
            else:
                broker_reports = []
            broker_fills = [r for r in broker_reports if r.exec_type in FILL_TYPES]
            if any(r.exec_type == EXEC_REJECTED for r in broker_reports):
                reason = next(r.reject_reason for r in broker_reports if r.exec_type == EXEC_REJECTED)
                raise IntegrationFailure(f"simulated broker rejected the order: {reason}")
            fills = [(r.last_quantity, r.last_price) for r in broker_fills]
            fees = [r.fee_amount for r in broker_fills]
            fix_result = self.fix.execute_order(order, instrument, fills=fills, clock=now, fill_fees=fees,
                                                reference_price=quote.mid)
            fix_reports = list(fix_result["execution_reports"])
            fix_fills = [r for r in fix_reports if r.exec_type in FILL_TYPES]
            consistent = len(fix_fills) == len(broker_fills) and all(
                f.last_quantity == b.last_quantity and f.last_price == b.last_price and f.fee_amount == b.fee_amount
                for f, b in zip(fix_fills, broker_fills))
            if not consistent:
                raise IntegrationFailure("FIX lifecycle and broker simulation disagree on fills")
            fix_summary = {"session": fix_result["session"], "order_state": fix_result["order_state"],
                           "fix_details": fix_result["fix_details"], "raw_messages": fix_result["raw_messages"],
                           "notice": fix_result["notice"]}
        # The venue-side record: what reconciliation will find after a lost acknowledgement.
        with self.db.transaction() as conn:
            execute(
                conn,
                "INSERT INTO venue_sim_orders (client_order_id, broker_id, venue_id, recorded_at, reports)"
                " VALUES (:c, :b, :v, :t, :r)",
                {"c": order.client_order_id, "b": order.broker_id, "v": order.venue_id,
                 "t": utc_iso(self.runtime.now(conn)),
                 "r": canonical_json({"fix_reports": fix_reports, "broker_reports": broker_reports,
                                      "fix": fix_summary})},
            )
        if profile.ambiguous_ack:
            raise IntegrationTimeout("simulated lost acknowledgement: the venue processed the order",
                                     details={"venue_received": True})
        if profile.drop_reports_after is not None:
            return fix_reports[: profile.drop_reports_after]
        return fix_reports

    def _apply_reports(self, order_id: str, instrument: Instrument, reports: List[ExecutionReport],
                       *, duplicate: bool = False) -> Dict[str, int]:
        outcome = {"applied": 0, "duplicate": 0}
        for report in sorted(reports, key=lambda r: r.sequence):
            for _ in range(2 if duplicate else 1):
                with self.db.transaction() as conn:
                    result = self.oms.apply_execution_report(conn, report, instrument)
                outcome["applied" if result == "APPLIED" else "duplicate"] += 1
            self.dispatcher.dispatch_pending()
        return outcome

    def _settle_if_terminal(self, order_id: str) -> Order:
        with self.db.transaction() as conn:
            order = self.oms.get(conn, order_id)
        if order.status in TERMINAL and not order.reconciled:
            try:
                return self.reconcile(order_id)
            except ReconciliationRequired:
                with self.db.transaction() as conn:
                    return self.oms.get(conn, order_id)
        return order

    # -- reconciliation ------------------------------------------------------------

    def venue_record(self, conn: Connection, client_order_id: str) -> Optional[Dict[str, Any]]:
        row = fetch_one(conn, "SELECT * FROM venue_sim_orders WHERE client_order_id = :c", {"c": client_order_id})
        if row is None:
            return None
        data = json.loads(row["reports"])
        return {
            "broker_id": row["broker_id"],
            "venue_id": row["venue_id"],
            "fix_reports": [ExecutionReport.model_validate(r) for r in data["fix_reports"]],
            "broker_reports": [ExecutionReport.model_validate(r) for r in data["broker_reports"]],
            "fix": data.get("fix", {}),
        }

    def reconcile(self, order_id: str, principal: Optional[Principal] = None) -> Order:
        """Compare our order with the venue-side record and repair what is provably missing.

        Raises ``ReconciliationRequired`` when the two cannot be made to agree;
        that needs a human and nothing is retried or rerouted automatically.
        """
        if principal is not None:
            principal.require(ORDER_RECONCILE)
        with self.db.transaction() as conn:
            order = self.oms.get(conn, order_id)
            if principal is not None:
                principal.require_account(order.account_id)
            record = self.venue_record(conn, order.client_order_id)
        instrument = self.market.instrument(order.instrument_id)
        if order.status == OrderStatus.PENDING_SUBMIT:
            raise ReconciliationRequired("order was never sent; nothing to reconcile",
                                         details={"order_id": order_id})
        if record is None:
            # Verified: the venue never received the order. It is safe to close it, never to resend it here.
            with self.db.transaction() as conn:
                current = self.oms.get(conn, order_id)
                if current.status not in TERMINAL:
                    self.oms.mark_rejected(conn, order_id, reason="NOT_RECEIVED_BY_VENUE (verified by reconciliation)")
                closed = self.oms.mark_reconciled(conn, order_id, observation={"venue_record": None})
                append_audit(conn, self.runtime, actor=principal.user_id if principal else "svc.paper-execution",
                             actor_role=principal.role.value if principal else "execution_service",
                             action="order.reconcile", object_type="order", object_id=order_id,
                             outcome="CLOSED_NOT_RECEIVED", correlation_id=order.correlation_id, payload={})
            self.dispatcher.dispatch_pending()
            return closed
        self._apply_reports(order_id, instrument, record["fix_reports"])
        with self.db.transaction() as conn:
            order = self.oms.get(conn, order_id)
            applied = self.oms.reports(conn, order_id)
        venue_cumulative = max((r.cumulative_quantity for r in record["fix_reports"]), default=ZERO)
        observation: Dict[str, Any] = {"venue_cumulative_quantity": str(venue_cumulative),
                                       "venue_reports": len(record["fix_reports"]), "applied_reports": len(applied)}
        if record["broker_reports"]:
            status = self.broker(order.broker_id).order_status(order, record["broker_reports"])
            native = str(status.get("native_status"))
            normalised = self.gateway.normalise_status(order.broker_id, native)
            observation.update({"broker_native_status": native, "broker_normalised_status": normalised.value,
                                "broker_cumulative_quantity": str(status.get("cumulative_quantity"))})
            broker_cumulative = Decimal(str(status.get("cumulative_quantity") or "0"))
            agrees = broker_cumulative == order.filled_quantity and (
                normalised == order.status
                or (normalised == OrderStatus.FILLED and order.status == OrderStatus.FILLED))
        else:
            agrees = True
        agrees = agrees and venue_cumulative == order.filled_quantity and len(applied) == len(record["fix_reports"])
        with self.db.transaction() as conn:
            actor = principal.user_id if principal else "svc.paper-execution"
            role = principal.role.value if principal else "execution_service"
            if not agrees:
                append_audit(conn, self.runtime, actor=actor, actor_role=role, action="order.reconcile",
                             object_type="order", object_id=order_id, outcome="DISCREPANCY",
                             correlation_id=order.correlation_id, payload=observation)
            else:
                reconciled = self.oms.mark_reconciled(conn, order_id, observation=observation)
                append_audit(conn, self.runtime, actor=actor, actor_role=role, action="order.reconcile",
                             object_type="order", object_id=order_id, outcome="MATCHED",
                             correlation_id=order.correlation_id, payload=observation)
        if not agrees:
            raise ReconciliationRequired("order and venue record disagree; human review required",
                                         details=dict(observation, order_id=order_id,
                                                      order_status=order.status.value,
                                                      order_filled=str(order.filled_quantity)))
        self.dispatcher.dispatch_pending()
        return reconciled

    # -- cancellation ----------------------------------------------------------------

    def cancel(self, order_id: str, principal: Principal) -> Order:
        """Authorised paper cancellation. Unknown orders must be reconciled first."""
        principal.require(ORDER_CANCEL)
        with self.db.transaction() as conn:
            order = self.oms.get(conn, order_id)
            principal.require_account(order.account_id)
            record = self.venue_record(conn, order.client_order_id)
        if order.status == OrderStatus.UNKNOWN:
            raise ReconciliationRequired("order status is unknown; reconcile before cancelling",
                                         details={"order_id": order_id})
        if order.status in TERMINAL:
            raise Conflict(f"order is already {order.status.value}", details={"status": order.status.value})
        instrument = self.market.instrument(order.instrument_id)
        if order.status == OrderStatus.PENDING_SUBMIT or record is None:
            with self.db.transaction() as conn:
                current = self.oms.get(conn, order_id)
                if current.status != OrderStatus.PENDING_SUBMIT:
                    raise ReconciliationRequired("no venue record for a sent order; reconcile before cancelling",
                                                 details={"order_id": order_id})
                cancelled = self.oms._transition(  # noqa: SLF001 - OMS-internal transition for a never-sent order
                    conn, current, OrderStatus.CANCELLED, event_type="OrderCancelled",
                    payload={"origin": "platform", "reason": "cancelled before submission",
                             "portfolio_id": current.portfolio_id, "account_id": current.account_id})
                self._audit(conn, principal, "order.cancel", "order", order_id, "CANCELLED", order.correlation_id,
                            {"stage": "before submission"})
            self.dispatcher.dispatch_pending()
            return cancelled
        fills = [(r.last_quantity, r.last_price) for r in record["fix_reports"] if r.exec_type in FILL_TYPES]
        fees = [r.fee_amount for r in record["fix_reports"] if r.exec_type in FILL_TYPES]
        with self.db.transaction() as conn:
            now = self.runtime.tick(conn)
        # The FIX simulator replays the session from the original NewOrderSingle, so it gets the order as sent.
        as_sent = order.model_copy(update={"filled_quantity": ZERO, "status": OrderStatus.PENDING_SUBMIT})
        result = self.fix.cancel_order(as_sent, instrument, clock=now, fills=fills, fill_fees=fees,
                                       reference_price=self.market.quote(order.instrument_id).mid)
        cancel_reports = [r for r in result["execution_reports"] if r.exec_type == "CANCELLED"]
        if not cancel_reports:
            raise IntegrationFailure("the FIX simulator did not confirm the cancel")
        sequence = max((r.sequence for r in record["fix_reports"]), default=0) + 1
        cancel_report = cancel_reports[-1].model_copy(update={
            "sequence": sequence, "cumulative_quantity": order.filled_quantity,
            "leaves_quantity": order.quantity - order.filled_quantity})
        with self.db.transaction() as conn:
            updated = record["fix_reports"] + [cancel_report]
            execute(conn, "UPDATE venue_sim_orders SET reports = :r WHERE client_order_id = :c",
                    {"c": order.client_order_id,
                     "r": canonical_json({"fix_reports": updated, "broker_reports": [],
                                          "fix": record["fix"]})})
            self._audit(conn, principal, "order.cancel", "order", order_id, "CANCEL_SENT", order.correlation_id,
                        {"leaves_quantity": str(order.quantity - order.filled_quantity)})
        self._apply_reports(order_id, instrument, [cancel_report])
        return self._settle_if_terminal(order_id)

    # -- recovery --------------------------------------------------------------------

    def recover(self) -> Dict[str, List[str]]:
        """Bring the platform to a consistent state after a restart.

        * drains the outbox (events committed but not yet delivered);
        * submits orders that were accepted but never sent (``PENDING_SUBMIT``);
        * marks orders whose send attempt was recorded but have no reports as
          ``UNKNOWN`` -- they need reconciliation, never a blind resend.
        """
        self.dispatcher.dispatch_pending()
        outcome: Dict[str, List[str]] = {"submitted": [], "marked_unknown": [], "left_working": []}
        with self.db.transaction() as conn:
            pending = self.oms.list(conn, statuses=[OrderStatus.PENDING_SUBMIT])
            in_flight = self.oms.list(conn, statuses=[OrderStatus.SUBMITTED])
            to_mark = []
            for order in in_flight:
                if self.oms.reports(conn, order.order_id):
                    outcome["left_working"].append(order.order_id)
                else:
                    to_mark.append(order)
            for order in to_mark:
                self.oms.mark_unknown(conn, order.order_id, reason="restart: send attempted, no acknowledgement recorded")
                outcome["marked_unknown"].append(order.order_id)
        for order in pending:
            self.submit(order.order_id)
            outcome["submitted"].append(order.order_id)
        self.dispatcher.dispatch_pending()
        return outcome

    def get_order(self, order_id: str, principal: Principal) -> Order:
        with self.db.transaction() as conn:
            order = self.oms.get(conn, order_id)
        principal.require_account(order.account_id)
        return order

    def not_found(self, order_id: str) -> NotFound:
        return NotFound(f"order {order_id!r} not found")
