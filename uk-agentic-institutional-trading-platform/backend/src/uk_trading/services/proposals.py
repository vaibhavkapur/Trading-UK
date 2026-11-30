"""Builds immutable, typed order proposals and runs them through the policy gate.

A proposal is never an instruction to execute. It fixes the exact legs, the
snapshot it was priced on, the policy version, the evidence behind it and a
bounded routing envelope; the deterministic policy gate then decides whether
it may go to an independent human approver.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.engine import Connection

from uk_trading.config import Settings
from uk_trading.domain.errors import PlatformError, StoreUnavailable, ValidationFailure
from uk_trading.domain.models import (
    Instrument,
    Order,
    OrderLeg,
    OrderProposal,
    OrderType,
    PolicyDecision,
    PolicyResult,
    RoutingEnvelope,
    Side,
)
from uk_trading.domain.money import notional_in_settlement, round_money
from uk_trading.integrations.base import CapabilityRegistry
from uk_trading.persistence.store import Runtime, append_audit
from uk_trading.services.approvals import (
    PROPOSAL_AWAITING_APPROVAL,
    PROPOSAL_POLICY_REJECTED,
    ProposalRepository,
)
from uk_trading.services.controls import PolicyStore
from uk_trading.services.market_data import MarketDataService
from uk_trading.services.oms import FILL_TYPES
from uk_trading.services.policy import STAGE_PROPOSAL, PolicyService
from uk_trading.services.security import PROPOSAL_CREATE, Principal

ZERO = Decimal("0")
LIMIT_HEADROOM_TICKS = 3
BROKER_PREFERENCE = ("ibkr", "trading212", "saxo", "ig", "oanda")
BROKER_CAPABILITY = {
    "ibkr": "IBKRBrokerAdapter",
    "trading212": "Trading212BrokerAdapter",
    "ig": "IGBrokerAdapter",
    "saxo": "SaxoBrokerAdapter",
    "oanda": "OandaBrokerAdapter",
}
MAX_LEGS = 10


class ProposalBuilder:
    def __init__(self, settings: Settings, runtime: Runtime, *, registry: CapabilityRegistry,
                 market: MarketDataService, proposals: ProposalRepository, policy: PolicyService,
                 policy_store: PolicyStore) -> None:
        self.settings = settings
        self.runtime = runtime
        self.registry = registry
        self.market = market
        self.proposals = proposals
        self.policy = policy
        self.policy_store = policy_store
        self.gateway = registry.by_capability("BrokerGateway")
        self.router = registry.by_capability("SmartRouterAdapter")

    # -- pricing helpers ---------------------------------------------------------

    def default_limit(self, instrument: Instrument, side: Side) -> Decimal:
        """A marketable limit a few ticks through the touch.

        The router compares its all-in price (touch plus venue fees) with the
        limit, so a limit exactly at the touch would never route.
        """
        quote = self.market.quote(instrument.instrument_id)
        tick = instrument.tick_size
        if side == Side.BUY:
            if quote.ask is None:
                raise ValidationFailure(f"no ask for {instrument.instrument_id}")
            ticks = (quote.ask / tick).to_integral_value(rounding=ROUND_CEILING) + LIMIT_HEADROOM_TICKS
        else:
            if quote.bid is None:
                raise ValidationFailure(f"no bid for {instrument.instrument_id}")
            ticks = (quote.bid / tick).to_integral_value(rounding=ROUND_FLOOR) - LIMIT_HEADROOM_TICKS
        return ticks * tick

    def eligible_brokers(self, instrument: Instrument, order_type: OrderType) -> List[str]:
        eligible = []
        for broker_id in BROKER_PREFERENCE:
            try:
                self.gateway.ensure_supported(broker_id, instrument, order_type)
                eligible.append(broker_id)
            except PlatformError:
                continue
        return eligible

    def eligible_venues(self, instrument: Instrument) -> List[str]:
        reference = self.router.venue_reference()
        known = set(reference.get("venues", {}))
        return sorted(v for v in instrument.venue_ids if v in known)

    def estimate_costs(self, leg: OrderLeg, instrument: Instrument, brokers: List[str], venues: List[str],
                       envelope: RoutingEnvelope) -> Dict[str, Any]:
        """Estimated all-in explicit costs from the sibling broker simulator and router."""
        estimate: Dict[str, Any] = {"broker_fees": ZERO, "venue_fees": ZERO, "broker_id": None, "venue_id": None,
                                    "notes": []}
        try:
            quote = self.market.quote(instrument.instrument_id)
        except PlatformError as exc:
            # No quote: the proposal is still recorded so the policy gate can deny it with its reason.
            estimate["notes"].append(f"cost estimate unavailable: {exc.code}")
            return estimate
        probe = Order(
            order_id="estimate", client_order_id="ESTIMATE", proposal_id="estimate", leg_id=leg.leg_id,
            account_id="estimate", portfolio_id="estimate", broker_id=brokers[0] if brokers else "none",
            venue_id=venues[0] if venues else "none", instrument_id=leg.instrument_id, side=leg.side,
            quantity=leg.quantity, order_type=leg.order_type, limit_price=leg.limit_price,
            quote_unit=leg.quote_unit, settlement_currency=leg.settlement_currency, created_at=quote.as_of,
            correlation_id="estimate")
        if brokers:
            try:
                broker = self.registry.by_capability(BROKER_CAPABILITY[brokers[0]])
                reports = broker.execute_paper_order(probe, instrument, quote, clock=quote.as_of, fill_schedule=None)
                estimate["broker_fees"] = sum((r.fee_amount for r in reports if r.exec_type in FILL_TYPES), ZERO)
                estimate["broker_id"] = brokers[0]
            except PlatformError as exc:
                estimate["notes"].append(f"broker fee estimate unavailable: {exc.code}")
        if venues:
            try:
                plan = self.router.plan_route(leg, instrument, quote, envelope, now=quote.as_of,
                                              fx_rates=self.market.fx_rates())
                chosen = plan.get("chosen") or {}
                estimate["venue_fees"] = Decimal(str(chosen.get("fees_base", "0")))
                estimate["venue_id"] = plan.get("chosen_venue")
                estimate["route_candidates"] = [
                    {"venue_id": c["venue_id"], "eligible": c["eligible"], "reason": c.get("reason"),
                     "fees_base": c.get("fees_base"), "avg_net_price_quote_unit": c.get("avg_net_price_quote_unit")}
                    for c in plan.get("candidates", [])]
                estimate["baseline"] = plan.get("baseline")
            except PlatformError as exc:
                estimate["notes"].append(f"route estimate unavailable: {exc.code}")
        return estimate

    # -- build -----------------------------------------------------------------------

    def build(
        self,
        conn: Connection,
        principal: Principal,
        *,
        account_id: str,
        portfolio_id: str,
        trades: List[Dict[str, Any]],
        evidence_ids: List[str],
        rationale: str,
        correlation_id: str,
        workflow_id: Optional[str] = None,
        assumptions: Optional[List[str]] = None,
    ) -> Tuple[OrderProposal, PolicyDecision, Dict[str, Any]]:
        """Create a proposal, evaluate it, persist both. Returns (proposal, decision, cost estimate)."""
        principal.require(PROPOSAL_CREATE)
        principal.require_account(account_id)
        if not trades or len(trades) > MAX_LEGS:
            raise ValidationFailure(f"a proposal needs between 1 and {MAX_LEGS} legs")
        now = self.runtime.now(conn)
        expires = now + timedelta(seconds=self.settings.proposal_ttl_seconds)
        try:
            policy_version = self.policy.current_version(conn)
            cost_buffer = Decimal(str(self.policy_store.active(conn)["policy"]["execution"]["cost_buffer_pct"]))
        except StoreUnavailable:
            policy_version = "unavailable"
            cost_buffer = Decimal("25")
        legs: List[OrderLeg] = []
        venues: List[str] = []
        brokers: List[str] = []
        total_notional = ZERO
        envelope_notional = ZERO
        max_quantity = ZERO
        bound: Optional[Decimal] = None
        for index, trade in enumerate(trades, start=1):
            instrument = self.market.instrument(str(trade["instrument_id"]))   # unknown ids fail here
            side = Side(trade["side"])
            order_type = OrderType(trade.get("order_type", "LIMIT"))
            quantity = Decimal(str(trade["quantity"]))
            limit = trade.get("limit_price")
            limit_price = Decimal(str(limit)) if limit is not None else (
                self.default_limit(instrument, side) if order_type == OrderType.LIMIT else None)
            leg = OrderLeg(leg_id=f"leg-{index}", instrument_id=instrument.instrument_id, side=side,
                           quantity=quantity, order_type=order_type, limit_price=limit_price,
                           quote_unit=instrument.quote_unit, settlement_currency=instrument.settlement_currency)
            legs.append(leg)
            leg_venues = self.eligible_venues(instrument)
            leg_brokers = self.eligible_brokers(instrument, order_type)
            venues = leg_venues if index == 1 else [v for v in venues if v in leg_venues]
            brokers = leg_brokers if index == 1 else [b for b in brokers if b in leg_brokers]
            if limit_price is not None:
                total_notional += round_money(notional_in_settlement(quantity, limit_price, instrument.quote_unit,
                                                                     instrument.multiplier))
                # A sell can fill above its limit, so the envelope's notional bound uses the offer side.
                ceiling = limit_price
                if side == Side.SELL:
                    try:
                        ask = self.market.quote(instrument.instrument_id).ask
                        ceiling = max(limit_price, ask) if ask is not None else limit_price
                    except PlatformError:
                        ceiling = limit_price
                envelope_notional += round_money(notional_in_settlement(quantity, ceiling, instrument.quote_unit,
                                                                        instrument.multiplier))
                bound = limit_price if len(trades) == 1 else None
            max_quantity = max(max_quantity, quantity)
        provisional = RoutingEnvelope(
            eligible_venues=venues or ["NONE"], eligible_brokers=brokers or ["none"], max_quantity=max_quantity,
            max_notional_base=envelope_notional, max_cost_base=envelope_notional, limit_price_bound=bound,
            expires_at=expires)
        estimate: Dict[str, Any] = {"broker_fees": ZERO, "venue_fees": ZERO, "notes": [], "legs": []}
        for leg in legs:
            leg_estimate = self.estimate_costs(leg, self.market.instrument(leg.instrument_id), brokers, venues,
                                               provisional)
            estimate["broker_fees"] += leg_estimate["broker_fees"]
            estimate["venue_fees"] += leg_estimate["venue_fees"]
            estimate["notes"].extend(leg_estimate["notes"])
            estimate["legs"].append(dict(leg_estimate, leg_id=leg.leg_id))
        estimated_costs = round_money(estimate["broker_fees"] + estimate["venue_fees"])
        envelope = provisional.model_copy(update={
            "max_cost_base": round_money(estimated_costs * (Decimal("1") + cost_buffer / Decimal("100")))})
        proposal = OrderProposal(
            proposal_id=self.runtime.new_id(conn, "prop"),
            account_id=account_id,
            portfolio_id=portfolio_id,
            proposer_id=principal.user_id,
            created_at=now,
            expires_at=expires,
            snapshot_id=self.market.snapshot.snapshot_id,
            snapshot_hash=self.market.snapshot.snapshot_hash,
            legs=legs,
            evidence_ids=sorted(set(evidence_ids)),
            estimated_notional_base=total_notional,
            estimated_costs_base=estimated_costs,
            policy_version=policy_version,
            routing_envelope=envelope,
            rationale=rationale[:2000],
            assumptions=list(assumptions or []) + [
                "estimated costs come from the sibling broker and router simulators on synthetic fee schedules",
                "limit prices are set a few ticks through the touch so the router's all-in price can fit",
            ],
            correlation_id=correlation_id,
        )
        # Persist first (status decided by the gate), then evaluate against the stored terms.
        self.proposals.save(conn, proposal, workflow_id=workflow_id, status=PROPOSAL_POLICY_REJECTED)
        decision = self.policy.evaluate(conn, proposal, stage=STAGE_PROPOSAL, market=self.market,
                                        actor="policy-gate")
        status = PROPOSAL_AWAITING_APPROVAL if decision.result == PolicyResult.PASS else PROPOSAL_POLICY_REJECTED
        self.proposals.set_status(conn, proposal.proposal_id, status)
        append_audit(conn, self.runtime, actor=principal.user_id, actor_role=principal.role.value,
                     action="proposal.create", object_type="proposal", object_id=proposal.proposal_id,
                     outcome=status, correlation_id=correlation_id,
                     payload={"proposal_hash": proposal.proposal_hash(), "legs": len(legs),
                              "estimated_notional_base": str(total_notional),
                              "estimated_costs_base": str(estimated_costs), "decision_id": decision.decision_id,
                              "reason_codes": decision.reason_codes, "evidence_ids": proposal.evidence_ids})
        return proposal, decision, estimate
