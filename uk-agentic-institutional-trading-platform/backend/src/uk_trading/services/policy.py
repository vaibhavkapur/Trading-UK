"""Authoritative, deterministic policy gate for proposals and submissions.

The sibling control engine (project 27) decides the pre-trade controls
(operational gate, strategy approval, restricted list, quote freshness, size,
notional, price collar, message rate, gross exposure). The flagship adds the
checks that need its own durable state: mode, proposal/policy/snapshot
binding, routing-envelope consistency, broker capability, cash feasibility,
post-trade concentration and risk-model coverage.

Everything fails closed: an unavailable policy store, missing valuation
inputs, an unknown instrument or an engine error yields a DENY decision with a
stable reason code. Agent explanations are advisory and never consulted here.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy.engine import Connection

from uk_trading.config import OFFLINE_SIMULATION, Settings
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingMarketData,
    PlatformError,
    StoreUnavailable,
    ValidationFailure,
)
from uk_trading.domain.hashing import utc_iso
from uk_trading.domain.models import (
    AssetClass,
    Instrument,
    OrderLeg,
    OrderProposal,
    PolicyDecision,
    PolicyResult,
    PortfolioSnapshot,
    Quote,
    RuleFinding,
    Side,
)
from uk_trading.domain.money import is_lot_aligned, is_tick_aligned, notional_in_settlement, round_money
from uk_trading.persistence.db import fetch_all, fetch_one
from uk_trading.persistence.store import Runtime, append_audit, append_event, put_document
from uk_trading.services.controls import KillSwitch, PolicyStore, Reservations, from_minor
from uk_trading.services.ledger import LedgerService
from uk_trading.services.market_data import MarketDataService
from uk_trading.services.security import Principal

ZERO = Decimal("0")
HUNDRED = Decimal("100")
STAGE_PROPOSAL = "proposal"
STAGE_PRE_SUBMISSION = "pre-submission"


def notional_bucket(account_id: str) -> str:
    return f"notional:{account_id}"


def cash_bucket(portfolio_id: str, currency: str) -> str:
    return f"cash:{portfolio_id}:{currency}"


def leg_notional(leg: OrderLeg, instrument: Instrument) -> Decimal:
    """Order notional at the limit price, in the settlement currency (rounded to pence)."""
    if leg.limit_price is None:
        raise ValidationFailure("a limit price is required to compute order notional")
    return round_money(notional_in_settlement(leg.quantity, leg.limit_price, instrument.quote_unit,
                                              instrument.multiplier))


def _finding(rule_id: str, passed: bool, reason_code: str, message: str, observed: Any = None,
             limit: Any = None) -> RuleFinding:
    return RuleFinding(
        rule_id=rule_id, passed=passed, reason_code="OK" if passed else reason_code, message=message,
        observed=None if observed is None else str(observed), limit=None if limit is None else str(limit),
    )


class PolicyService:
    def __init__(
        self,
        settings: Settings,
        runtime: Runtime,
        *,
        gate: Any,
        gateway: Any,
        router: Any,
        risk: Any,
        ledger: LedgerService,
        policy_store: PolicyStore,
        kill_switch: KillSwitch,
        reservations: Reservations,
    ) -> None:
        self.settings = settings
        self.runtime = runtime
        self.gate = gate
        self.gateway = gateway
        self.router = router
        self.risk = risk
        self.ledger = ledger
        self.policy_store = policy_store
        self.kill_switch = kill_switch
        self.reservations = reservations

    # -- policy lifecycle ------------------------------------------------------

    def activate(self, conn: Connection, policy: Dict[str, Any], *, principal: Optional[Principal],
                 correlation_id: str) -> str:
        """Validate a policy with the sibling control engine, then activate it (audited)."""
        from uk_trading.services.controls import validate_policy

        validated = validate_policy(policy)
        sibling_version = self.gate.policy_version(validated["pretrade_controls"])  # raises if unusable
        version = self.policy_store.activate(conn, validated, principal=principal, correlation_id=correlation_id)
        append_event(conn, self.runtime, event_type="PolicyActivated", aggregate_id="policy",
                     payload={"policy_version": version, "sibling_policy_checksum": sibling_version},
                     correlation_id=correlation_id)
        return version

    def current_version(self, conn: Connection) -> str:
        return str(self.policy_store.active(conn)["policy_version"])

    # -- inputs the gate needs -------------------------------------------------

    def exposure(self, conn: Connection, account_id: str, pretrade: Dict[str, Any]) -> Dict[str, Any]:
        """Reserved + executed order notional per book and firm, from the durable buckets."""
        book = ZERO
        firm = ZERO
        for row in fetch_all(conn, "SELECT bucket, reserved_minor, used_minor FROM limit_buckets"
                                   " WHERE bucket LIKE 'notional:%'"):
            amount = from_minor(int(row["reserved_minor"]) + int(row["used_minor"]))
            firm += amount
            if row["bucket"] == notional_bucket(account_id):
                book = amount
        now = self.runtime.now(conn)
        window_start = utc_iso(now - timedelta(seconds=int(pretrade.get("rate_limit_window_seconds", 60))))
        book_messages = fetch_one(
            conn, "SELECT COUNT(*) AS n FROM orders WHERE account_id = :a AND created_at >= :t",
            {"a": account_id, "t": window_start})
        firm_messages = fetch_one(conn, "SELECT COUNT(*) AS n FROM orders WHERE created_at >= :t",
                                  {"t": window_start})
        return {
            "book_gross_notional_gbp": str(round_money(book)),
            "firm_gross_notional_gbp": str(round_money(firm)),
            "book_messages_in_window": int(book_messages["n"]) if book_messages else 0,
            "firm_messages_in_window": int(firm_messages["n"]) if firm_messages else 0,
        }

    def held_cash(self, conn: Connection, portfolio_id: str, currency: str) -> Decimal:
        row = self.reservations.bucket(conn, cash_bucket(portfolio_id, currency))
        return from_minor(int(row["reserved_minor"])) if row else ZERO

    # -- evaluation ------------------------------------------------------------

    def evaluate(self, conn: Connection, proposal: OrderProposal, *, stage: str, market: MarketDataService,
                 actor: str = "policy-gate") -> PolicyDecision:
        """Evaluate every rule for ``proposal`` and persist the decision. Never raises for a denial."""
        now = self.runtime.now(conn)
        findings: List[RuleFinding] = []
        input_versions: Dict[str, str] = {
            "market_snapshot_id": market.snapshot.snapshot_id,
            "market_snapshot_hash": market.snapshot.snapshot_hash,
            "stage": stage,
        }
        policy_version = "unavailable"
        try:
            active = self.policy_store.active(conn)
            policy = active["policy"]
            policy_version = active["policy_version"]
            findings.extend(self._evaluate(conn, proposal, policy, policy_version, market, stage, input_versions))
        except StoreUnavailable as exc:
            findings.append(_finding("UKT-POL-00/policy_store", False, "POLICY_STORE_UNAVAILABLE",
                                     f"policy store unavailable; failing closed: {exc.message}"))
        except PlatformError as exc:
            findings.append(_finding("UKT-POL-00/policy_evaluation", False, "POLICY_EVALUATION_ERROR",
                                     f"policy evaluation failed closed: {exc.code}: {exc.message}"))
        except Exception as exc:  # any unexpected failure is a denial, never a pass
            findings.append(_finding("UKT-POL-00/policy_evaluation", False, "POLICY_EVALUATION_ERROR",
                                     f"policy evaluation failed closed: {exc.__class__.__name__}"))
        reason_codes = sorted({f.reason_code for f in findings if not f.passed})
        result = PolicyResult.PASS if findings and not reason_codes else PolicyResult.DENY
        decision = PolicyDecision(
            decision_id=self.runtime.new_id(conn, "pd"),
            proposal_id=proposal.proposal_id,
            proposal_hash=proposal.proposal_hash(),
            result=result,
            findings=findings,
            reason_codes=reason_codes,
            policy_version=policy_version,
            input_versions=input_versions,
            decided_at=now,
            expires_at=min(proposal.expires_at, now + timedelta(seconds=self.settings.approval_ttl_seconds)),
            stage=stage,
        )
        put_document(conn, self.runtime, kind="policy_decision", doc_id=decision.decision_id,
                     body=decision.model_dump(mode="json"), account_id=proposal.account_id,
                     correlation_id=proposal.correlation_id)
        append_event(conn, self.runtime, event_type="PolicyDecided", aggregate_id=proposal.proposal_id,
                     payload={"decision_id": decision.decision_id, "result": result.value, "stage": stage,
                              "reason_codes": reason_codes}, correlation_id=proposal.correlation_id)
        append_audit(conn, self.runtime, actor=actor, actor_role="policy_gate", action=f"policy.evaluate.{stage}",
                     object_type="proposal", object_id=proposal.proposal_id, outcome=result.value,
                     correlation_id=proposal.correlation_id,
                     payload={"decision_id": decision.decision_id, "policy_version": policy_version,
                              "reason_codes": reason_codes, "rules_evaluated": len(findings),
                              "proposal_hash": decision.proposal_hash, "input_versions": input_versions})
        return decision

    def _evaluate(self, conn: Connection, proposal: OrderProposal, policy: Dict[str, Any], policy_version: str,
                  market: MarketDataService, stage: str, input_versions: Dict[str, str]) -> List[RuleFinding]:
        now = self.runtime.now(conn)
        pretrade = policy["pretrade_controls"]
        portfolio_limits = policy["portfolio_limits"]
        execution = policy["execution"]
        findings: List[RuleFinding] = []

        # -- proposal-level bindings -------------------------------------------------
        findings.append(_finding(
            "UKT-MODE-01/offline_simulation_only",
            proposal.mode.value == OFFLINE_SIMULATION and self.settings.mode == OFFLINE_SIMULATION,
            "MODE_VIOLATION", "execution mode must be OFFLINE_SIMULATION", proposal.mode.value, OFFLINE_SIMULATION))
        findings.append(_finding(
            "UKT-BIND-01/proposal_not_expired", now < proposal.expires_at, "PROPOSAL_EXPIRED",
            "the proposal must not be expired", utc_iso(now), utc_iso(proposal.expires_at)))
        findings.append(_finding(
            "UKT-BIND-02/policy_version", proposal.policy_version == policy_version, "POLICY_VERSION_CHANGED",
            "the proposal must have been built under the active policy version; a changed policy needs a new proposal",
            proposal.policy_version, policy_version))
        findings.append(_finding(
            "UKT-BIND-03/market_snapshot", proposal.snapshot_hash == market.snapshot.snapshot_hash,
            "MARKET_SNAPSHOT_CHANGED", "the proposal must reference the current market snapshot",
            proposal.snapshot_hash[:16], market.snapshot.snapshot_hash[:16]))
        findings.append(_finding(
            "UKT-BIND-04/routing_envelope_live", now < proposal.routing_envelope.expires_at,
            "ROUTING_ENVELOPE_EXPIRED", "the approved routing envelope must not be expired",
            utc_iso(now), utc_iso(proposal.routing_envelope.expires_at)))

        kill_state = self.kill_switch.state(conn)
        findings.append(_finding(
            "UKT-KILL-01/kill_switch", not kill_state["active"], "KILL_SWITCH_ACTIVE",
            "the kill switch must be inactive", "ACTIVE" if kill_state["active"] else "INACTIVE", "INACTIVE"))

        # -- portfolio valuation and risk inputs ---------------------------------------
        snapshot: Optional[PortfolioSnapshot] = None
        try:
            snapshot = self.ledger.snapshot(conn, portfolio_id=proposal.portfolio_id, account_id=proposal.account_id,
                                            market=market)
            complete = snapshot.complete and snapshot.nav_base is not None
            findings.append(_finding(
                "UKT-VAL-01/valuation_complete", complete, "VALUATION_INCOMPLETE",
                "portfolio valuation needs every price and FX rate; missing inputs block dependent orders",
                ", ".join(snapshot.missing_inputs) or "complete", "complete"))
            if not complete:
                snapshot = None
        except PlatformError as exc:
            findings.append(_finding("UKT-VAL-01/valuation_complete", False, "VALUATION_INCOMPLETE",
                                     f"portfolio valuation failed: {exc.code}: {exc.message}"))
        if snapshot is not None:
            try:
                report = self.risk.risk_report(snapshot, market.instruments, report_id=f"rr-policy-{stage}",
                                               created_at=now)
                input_versions["risk_model"] = f"{report.model}:{report.model_version}"
                findings.append(_finding(
                    "UKT-RISK-01/risk_inputs_available", True, "OK",
                    "the risk engine produced a report on the current portfolio",
                    f"complete={report.complete}", None))
            except PlatformError as exc:
                findings.append(_finding("UKT-RISK-01/risk_inputs_available", False, "RISK_INPUTS_MISSING",
                                         f"risk engine could not evaluate the portfolio: {exc.code}: {exc.message}"))

        # -- per-leg checks ---------------------------------------------------------------
        exposure = self.exposure(conn, proposal.account_id, pretrade)
        gate_kill = {"global_halt": bool(kill_state["active"]), "reason": str(kill_state.get("reason") or "")}
        cumulative_notional = ZERO
        cumulative_buy_cash = ZERO
        bought_total = ZERO
        bought_uncovered = ZERO
        for leg in proposal.legs:
            prefix = f"{leg.leg_id}:"
            leg_findings, notional, buy_cash = self._evaluate_leg(
                conn, proposal, leg, market, pretrade, portfolio_limits, execution, exposure, gate_kill, snapshot,
                cumulative_notional, cumulative_buy_cash)
            cumulative_notional += notional
            cumulative_buy_cash += buy_cash
            if leg.side == Side.BUY and notional > 0:
                bought_total += notional
                if "risk_factor" not in market.instrument(leg.instrument_id).venue_ids:
                    bought_uncovered += notional
            findings.extend(f.model_copy(update={"rule_id": prefix + f.rule_id}) for f in leg_findings)
        if snapshot is not None:
            # Post-trade share of gross exposure the risk model covers, across every leg of the proposal.
            gross = sum(((p.market_value_base or ZERO).copy_abs() for p in snapshot.positions), ZERO) + bought_total
            uncovered = bought_uncovered + sum(
                ((p.market_value_base or ZERO).copy_abs() for p in snapshot.positions
                 if "risk_factor" not in market.instrument(p.instrument_id).venue_ids), ZERO)
            coverage = ((gross - uncovered) / gross * HUNDRED).quantize(Decimal("0.01")) if gross > 0 else HUNDRED
            minimum = Decimal(str(portfolio_limits["min_risk_model_coverage_pct"]))
            findings.append(_finding(
                "UKT-RISK-02/risk_model_coverage", coverage >= minimum, "RISK_MODEL_COVERAGE_TOO_LOW",
                "post-trade share of gross exposure covered by the risk model", f"{coverage}%", f"{minimum}%"))
        return findings

    def _evaluate_leg(
        self, conn: Connection, proposal: OrderProposal, leg: OrderLeg, market: MarketDataService,
        pretrade: Dict[str, Any], portfolio_limits: Dict[str, Any], execution: Dict[str, Any],
        exposure: Dict[str, Any], gate_kill: Dict[str, Any], snapshot: Optional[PortfolioSnapshot],
        prior_notional: Decimal, prior_buy_cash: Decimal,
    ) -> Tuple[List[RuleFinding], Decimal, Decimal]:
        now = self.runtime.now(conn)
        findings: List[RuleFinding] = []
        try:
            instrument = market.instrument(leg.instrument_id)
        except ValidationFailure:
            findings.append(_finding("UKT-REF-01/known_instrument", False, "UNKNOWN_INSTRUMENT",
                                     f"{leg.instrument_id} is not in the instrument master", leg.instrument_id))
            return findings, ZERO, ZERO
        findings.append(_finding("UKT-REF-01/known_instrument", True, "OK", "instrument is in the instrument master",
                                 leg.instrument_id))
        units_ok = (leg.quote_unit == instrument.quote_unit
                    and leg.settlement_currency == instrument.settlement_currency)
        findings.append(_finding(
            "UKT-REF-02/units_match_instrument", units_ok, "UNIT_MISMATCH",
            "leg quote unit and settlement currency must match the instrument master",
            f"{leg.quote_unit}/{leg.settlement_currency}",
            f"{instrument.quote_unit}/{instrument.settlement_currency}"))
        supported = (
            instrument.asset_class.value in execution["allowed_asset_classes"]
            and leg.order_type.value in execution["allowed_order_types"]
            and instrument.settlement_currency in execution["allowed_settlement_currencies"]
        )
        findings.append(_finding(
            "UKT-CAP-01/executable_product", supported, "CAPABILITY_UNSUPPORTED",
            "paper execution supports only the configured asset classes, order types and settlement currencies",
            f"{instrument.asset_class.value}/{leg.order_type.value}/{instrument.settlement_currency}",
            f"{execution['allowed_asset_classes']}/{execution['allowed_order_types']}"
            f"/{execution['allowed_settlement_currencies']}"))
        if not supported or not units_ok or leg.limit_price is None:
            return findings, ZERO, ZERO

        findings.append(_finding(
            "UKT-REF-03/tick_and_lot", is_tick_aligned(leg.limit_price, instrument.tick_size)
            and is_lot_aligned(leg.quantity, instrument.lot_size), "TICK_OR_LOT_MISALIGNED",
            "limit price must be on the tick grid and quantity a multiple of the lot size",
            f"{leg.limit_price}/{leg.quantity}", f"{instrument.tick_size}/{instrument.lot_size}"))

        quote: Optional[Quote]
        try:
            quote = market.quote(leg.instrument_id)
        except MissingMarketData:
            quote = None
        notional = leg_notional(leg, instrument)

        # Sibling control engine (project 27): every rule it evaluates is listed.
        leg_exposure = dict(exposure)
        leg_exposure["book_gross_notional_gbp"] = str(
            round_money(Decimal(exposure["book_gross_notional_gbp"]) + prior_notional))
        leg_exposure["firm_gross_notional_gbp"] = str(
            round_money(Decimal(exposure["firm_gross_notional_gbp"]) + prior_notional))
        try:
            findings.extend(self.gate.evaluate(
                leg, instrument, quote, limits=pretrade, exposure=leg_exposure, kill_switch=gate_kill, now=now,
                correlation_id=proposal.correlation_id, risk_reducing=False))
        except CapabilityUnsupported as exc:
            findings.append(_finding("FCA-GATE/supported_order", False, "CAPABILITY_UNSUPPORTED", exc.message))
        except StoreUnavailable as exc:
            findings.append(_finding("FCA-GATE/policy_store", False, "POLICY_STORE_UNAVAILABLE", exc.message))
        except (ValidationFailure, IntegrationFailure) as exc:
            findings.append(_finding("FCA-GATE/engine", False, "POLICY_ENGINE_ERROR", f"{exc.code}: {exc.message}"))

        # Routing envelope consistency: the approved envelope must contain this leg.
        envelope = proposal.routing_envelope
        within_bound = envelope.limit_price_bound is None or (
            leg.limit_price <= envelope.limit_price_bound if leg.side == Side.BUY
            else leg.limit_price >= envelope.limit_price_bound)
        total_notional = prior_notional + notional
        findings.append(_finding(
            "UKT-ENV-01/leg_within_envelope",
            leg.quantity <= envelope.max_quantity and within_bound and total_notional <= envelope.max_notional_base
            and bool(envelope.eligible_venues) and bool(envelope.eligible_brokers),
            "OUTSIDE_ROUTING_ENVELOPE", "order terms must sit inside the approved routing envelope",
            f"qty={leg.quantity} limit={leg.limit_price} notional={total_notional}",
            f"qty<={envelope.max_quantity} bound={envelope.limit_price_bound} notional<={envelope.max_notional_base}"))
        capable: List[str] = []
        reasons: List[str] = []
        for broker_id in envelope.eligible_brokers:
            try:
                self.gateway.ensure_supported(broker_id, instrument, leg.order_type)
                capable.append(broker_id)
            except PlatformError as exc:
                reasons.append(f"{broker_id}: {exc.message}")
        findings.append(_finding(
            "UKT-CAP-02/broker_capability", bool(capable), "NO_CAPABLE_BROKER",
            "at least one broker in the envelope must support the product and order type",
            ", ".join(capable) or "; ".join(reasons)[:300], ", ".join(envelope.eligible_brokers)))

        # The same deterministic router that will route the order must find a venue inside the envelope
        # now; otherwise an approved proposal could only ever be rejected at submission.
        if quote is not None and capable:
            try:
                plan = self.router.plan_route(leg, instrument, quote, envelope, now=now,
                                              fx_rates=market.fx_rates())
                findings.append(_finding(
                    "UKT-ROUTE-01/route_available", True, "OK",
                    "the smart order router found an eligible venue inside the routing envelope",
                    str(plan.get("chosen_venue")), ", ".join(envelope.eligible_venues)))
            except PlatformError as exc:
                reasons_by_venue = exc.details.get("reasons", {})
                findings.append(_finding(
                    "UKT-ROUTE-01/route_available", False, "NO_ELIGIBLE_ROUTE",
                    "no venue in the routing envelope can execute this order (for example below the venue "
                    "minimum size, or the all-in price is beyond the limit)",
                    f"{exc.code}: {reasons_by_venue or exc.message}"[:300], ", ".join(envelope.eligible_venues)))

        buy_cash = ZERO
        if snapshot is not None and snapshot.nav_base is not None:
            nav = snapshot.nav_base
            position = next((p for p in snapshot.positions if p.instrument_id == leg.instrument_id), None)
            held_value = (position.market_value_base or ZERO) if position else ZERO
            held_quantity = position.quantity if position else ZERO
            if leg.side == Side.BUY:
                cost_share = proposal.estimated_costs_base
                buy_cash = notional + cost_share
                gbp_cash = next((c.amount for c in snapshot.cash if c.currency == instrument.settlement_currency),
                                ZERO)
                held = self.held_cash(conn, proposal.portfolio_id, instrument.settlement_currency)
                buffer = Decimal(str(portfolio_limits["min_cash_buffer_gbp"]))
                remaining = gbp_cash - held - prior_buy_cash - buy_cash
                findings.append(_finding(
                    "UKT-CASH-01/cash_buffer_after_order", remaining >= buffer, "INSUFFICIENT_CASH_BUFFER",
                    "settlement-currency cash after reservations, this order and its estimated costs must stay "
                    "above the buffer", round_money(remaining), buffer))
                post_value = held_value + notional
            else:
                findings.append(_finding(
                    "UKT-POS-01/sufficient_position", held_quantity >= leg.quantity, "INSUFFICIENT_POSITION",
                    "a sell cannot exceed the settled long position (no short selling)", held_quantity,
                    leg.quantity))
                post_value = max(ZERO, held_value - notional)
            cap = Decimal(str(portfolio_limits["max_single_name_weight_pct"]))
            weight = (post_value / nav * HUNDRED).quantize(Decimal("0.0001")) if nav > 0 else HUNDRED
            findings.append(_finding(
                "UKT-CONC-01/single_name_weight", weight <= cap, "CONCENTRATION_LIMIT_EXCEEDED",
                "post-trade single-name market value as a share of NAV", f"{weight}%", f"{cap}%"))
        return findings, notional, buy_cash

    # -- lookups -----------------------------------------------------------------

    def decisions_for(self, conn: Connection, proposal_id: str) -> List[Dict[str, Any]]:
        rows = fetch_all(conn, "SELECT body FROM documents WHERE kind = 'policy_decision' ORDER BY created_at, doc_id")
        out = []
        for row in rows:
            body = json.loads(row["body"])
            if body["proposal_id"] == proposal_id:
                out.append(body)
        return out

    @staticmethod
    def asset_class_executable(policy: Dict[str, Any], asset_class: AssetClass) -> bool:
        return asset_class.value in policy["execution"]["allowed_asset_classes"]
