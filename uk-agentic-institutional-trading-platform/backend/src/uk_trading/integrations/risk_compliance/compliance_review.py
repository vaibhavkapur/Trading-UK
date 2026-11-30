"""Project 15 adapter: advisory, explainable compliance review.

Wraps ``ai-trading-compliance-agent`` (package ``compliance_agent``). For a
flagship order (or each leg of a proposal) plus the *authoritative*
deterministic ``PolicyDecision`` produced elsewhere, the adapter runs the
sibling's deterministic control engine, evidence retriever and offline
template summariser and returns an explanation, the flagged findings, control
evidence grouped by FCA review theme and the sibling's fail-closed behaviour
when risk-store exposure is unavailable.

The review is ADVISORY. ``ComplianceReview`` embeds the authoritative
``PolicyDecision`` unchanged; ``authoritative_result`` is derived from it and
cannot be set. The adapter exposes no override, approval, kill-switch or
reviewer-disposition operation: nothing here can turn a DENY into a PASS.
The sibling's human-reviewer override queue is deliberately not wired.

Identifier and unit mapping
---------------------------
* sibling instrument = ``instrument.venue_ids["XLON"]`` (for example ``AZN.L``);
* the sibling works in GBP pounds only: GBX limit prices and quotes are
  converted with ``uk_trading.domain.money.to_major``;
* sibling ``execution_mode`` is always ``SIMULATION``;
* ``strategy_id`` / ``strategy_version`` come from the caller; the governance
  registry defaults to the sibling fixture ``fixtures/strategies.json``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal
from importlib import metadata
from typing import Any, Mapping, Optional, Sequence

from compliance_agent.domain.controls import DeterministicControlEngine, EvaluationContext
from compliance_agent.domain.models import (
    CaseSummary,
    EvaluationResult,
    MarketQuote,
    OrderIntent,
    RuleOutcome,
    StrategyRecord,
)
from compliance_agent.domain.policy_dsl import PolicyCatalogue, load_policy_catalogue
from compliance_agent.domain.security import detect_prompt_injection, sanitize_untrusted_text
from compliance_agent.llm.retrieval import EvidenceRetriever
from compliance_agent.llm.summarizer import CaseSummarizer, OfflineTemplateLLMProvider
from compliance_agent.services.evidence_pack import (
    build_default_service,
    load_strategies,
    run_synthetic_replay,
)
from compliance_agent.storage.sqlite_store import SqliteComplianceStore
from pydantic import Field, model_validator

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    PlatformError,
    StoreUnavailable,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import (
    AdapterEvidence,
    AssetClass,
    Contract,
    Instrument,
    Order,
    OrderLeg,
    OrderProposal,
    OrderType,
    PolicyDecision,
    PolicyResult,
    Quote,
    RuleFinding,
    Side,
)
from uk_trading.domain.money import dec_str, major_currency, to_decimal, to_major
from uk_trading.integrations.base import IntegrationAdapter

VENUE_KEY = "XLON"
SIBLING_CURRENCY = "GBP"
SIBLING_EXECUTION_MODE = "SIMULATION"
_RISK_STORE_RULES = ("RULE-EVID-001", "RULE-LIM-003")
_SUPPORTED_ASSET_CLASSES = (AssetClass.EQUITY, AssetClass.ETF)

ALIGN_CONSISTENT = "CONSISTENT"
ALIGN_STRICTER = "ADVISORY_STRICTER"
ALIGN_NO_CONCERN = "ADVISORY_NO_ADDITIONAL_CONCERN"


class ComplianceReview(Contract):
    """Immutable advisory review bound to one authoritative ``PolicyDecision``."""

    review_id: str
    advisory: bool = True
    can_change_decision: bool = False
    authoritative_decision: PolicyDecision
    authoritative_decision_hash: str
    order_ref: dict[str, str]
    sibling_decision: str = Field(description="sibling advisory outcome: PASS | REVIEW | BLOCK")
    alignment: str = Field(description="CONSISTENT | ADVISORY_STRICTER | ADVISORY_NO_ADDITIONAL_CONCERN")
    escalation_recommended: bool
    explanation: str
    authoritative_findings: list[RuleFinding] = Field(description="failed findings of the authoritative decision")
    flagged_findings: list[RuleFinding] = Field(description="sibling controls that did not pass (advisory)")
    blocking_rule_ids: list[str]
    fca_theme_evidence: list[dict[str, Any]]
    missing_evidence: list[str]
    reviewer_questions: list[str]
    injection_detected: bool
    injection_warnings: list[str]
    risk_store: dict[str, Any]
    disclaimer: str
    provenance: dict[str, Any]

    @model_validator(mode="after")
    def _advisory_only(self) -> "ComplianceReview":
        if not self.advisory or self.can_change_decision:
            raise ValueError("a compliance review is advisory and can never change a decision")
        if self.authoritative_decision_hash != canonical_hash(self.authoritative_decision):
            raise ValueError("review is not bound to the supplied authoritative decision")
        if self.sibling_decision not in ("PASS", "REVIEW", "BLOCK"):
            raise ValueError("unknown sibling decision")
        return self

    @property
    def authoritative_result(self) -> PolicyResult:
        """The authoritative policy result; read-only and derived from the embedded decision."""
        return self.authoritative_decision.result

    def to_dict(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        data["authoritative_result"] = self.authoritative_result.value
        return data


def _utc(value: Any, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValidationFailure(f"{field} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class ComplianceReviewService(IntegrationAdapter):
    project_number = 15
    project_dir = "ai-trading-compliance-agent"
    capability = "ComplianceReviewService"
    responsibility = "Explainable policy review"
    required_proof = "explanations of deterministic findings WITHOUT override authority"
    operations = ["review_order", "review_proposal", "explain", "policy_metadata"]
    limitations = [
        "advisory only: the authoritative PolicyDecision is carried unchanged; no override, approval, kill-switch "
        "or reviewer-queue operation of the sibling is exposed",
        "GBP-settled LSE equities/ETFs with a venue_ids['XLON'] id and a LIMIT price only; MARKET orders, gilts, "
        "FX, derivatives and non-GBP instruments raise CapabilityUnsupported",
        "the strategy governance registry defaults to the sibling fixture (STRAT-FTSE-MOM: AZN.L, BARC.L, HSBA.L, "
        "ULVR.L, BP.L, LLOY.L; STRAT-FTSE-MR: SHEL.L, VOD.L, AZN.L, BP.L) with per-order caps of GBP 250k/200k, "
        "far below a GBP 10m book; pass strategy_registry for flagship strategies",
        "sibling thresholds are its own and stricter than the flagship's (quote age 30s, 250/200 bps price collar, "
        "85% near-limit review band); a stricter advisory finding never changes the authoritative result",
        "explanations come from the sibling's deterministic offline template; no LLM is called",
        "the adapter is stateless: kill switches, prior client order ids and daily exposure must be passed in; "
        "daily exposure accumulates only across the legs of one review_proposal call",
        "FCA theme mapping is the sibling's engineering mapping to selected review themes, not legal advice or "
        "regulatory certification",
    ]

    # -- sibling wiring ----------------------------------------------------------------

    def _catalogue(self) -> PolicyCatalogue:
        try:
            return load_policy_catalogue(
                self.fixture_path("configs", "policy_catalogue.json"),
                self.fixture_path("configs", "fca_themes.json"),
            )
        except PlatformError:
            raise
        except Exception as exc:
            raise IntegrationFailure(f"{self.capability}: sibling policy catalogue failed to load: {exc}") from exc

    def _strategies(
        self, registry: Optional[Mapping[str, Mapping[str, Any]]]
    ) -> tuple[dict[str, StrategyRecord], dict[str, Any]]:
        if registry is None:
            path = self.fixture_path("fixtures", "strategies.json")
            return load_strategies(path), {
                "source": "sibling-fixture:fixtures/strategies.json",
                "sha256": file_sha256(path),
            }
        try:
            records = {
                str(key): StrategyRecord.from_dict({**dict(value), "strategy_id": str(key)})
                for key, value in registry.items()
            }
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationFailure(f"invalid strategy_registry: {exc}") from exc
        return records, {"source": "caller", "sha256": canonical_hash({k: dict(v) for k, v in registry.items()})}

    def policy_metadata(self) -> dict[str, Any]:
        """Sibling policy catalogue version/hash, rule ids and the FCA theme map (read-only)."""
        catalogue = self._catalogue()
        return {
            **catalogue.to_metadata_dict(),
            "rules": [
                {
                    "rule_id": rule.rule_id,
                    "name": rule.name,
                    "category": rule.category,
                    "severity": rule.severity,
                    "on_breach": rule.on_breach.value,
                    "fca_themes": list(rule.fca_themes),
                }
                for rule in catalogue.rules
            ],
            "fca_themes": [theme.to_dict() for _, theme in sorted(catalogue.fca_themes.items())],
            "advisory_only": True,
        }

    # -- translation ---------------------------------------------------------------------

    def _sibling_instrument(self, instrument: Instrument) -> str:
        if instrument.asset_class not in _SUPPORTED_ASSET_CLASSES:
            raise CapabilityUnsupported(
                f"{instrument.asset_class.value} orders are outside the sibling's UK equity rule set",
                details={"instrument_id": instrument.instrument_id},
            )
        if instrument.settlement_currency != SIBLING_CURRENCY or major_currency(instrument.quote_unit) != SIBLING_CURRENCY:
            raise CapabilityUnsupported(
                "the sibling policy catalogue is GBP only; non-GBP instruments are not reviewed",
                details={"instrument_id": instrument.instrument_id, "quote_unit": instrument.quote_unit},
            )
        sibling_id = instrument.venue_ids.get(VENUE_KEY)
        if not sibling_id:
            raise CapabilityUnsupported(
                f"{instrument.instrument_id} has no venue_ids['{VENUE_KEY}'] identifier",
                details={"instrument_id": instrument.instrument_id},
            )
        return sibling_id

    @staticmethod
    def _sibling_quote(sibling_id: str, instrument: Instrument, quote: Optional[Quote]) -> dict[str, MarketQuote]:
        if quote is None:
            return {}
        if quote.instrument_id != instrument.instrument_id:
            raise ValidationFailure("quote does not belong to the order instrument")
        if quote.bid is None or quote.ask is None:
            return {}  # sibling fails closed on a missing reference quote
        return {
            sibling_id: MarketQuote(
                instrument=sibling_id,
                bid=to_major(quote.bid, quote.quote_unit),
                ask=to_major(quote.ask, quote.quote_unit),
                mid=to_major((quote.bid + quote.ask) / Decimal("2"), quote.quote_unit),
                currency=major_currency(quote.quote_unit),
                quote_timestamp_utc=_stamp(quote.source_time),
            )
        }

    # -- operations ----------------------------------------------------------------------------

    def review_order(
        self,
        order: Order,
        policy_decision: PolicyDecision,
        *,
        instrument: Instrument,
        quote: Optional[Quote],
        now: datetime,
        strategy_id: str,
        strategy_version: str,
        daily_notional_used_gbp: Optional[Decimal],
        strategy_registry: Optional[Mapping[str, Mapping[str, Any]]] = None,
        active_kill_switches: Optional[Mapping[str, str]] = None,
        prior_client_order_ids: Optional[Sequence[str]] = None,
        trader_note: Optional[str] = None,
        explanation_request: Optional[str] = None,
        raise_on_store_unavailable: bool = False,
    ) -> ComplianceReview:
        """Advisory compliance review of one flagship order.

        ``policy_decision`` is the authoritative deterministic outcome and is
        returned unchanged inside the review. ``daily_notional_used_gbp`` is
        the strategy's GBP notional already passed today from the flagship
        risk store; ``None`` means the store is unavailable, in which case the
        sibling fails closed (blocking findings RULE-EVID-001 and
        RULE-LIM-003) or, with ``raise_on_store_unavailable``,
        ``StoreUnavailable`` is raised. ``trader_note`` and
        ``explanation_request`` are untrusted free text: they are screened for
        prompt injection and can only add findings, never remove one.
        """
        if not isinstance(order, Order) or not isinstance(policy_decision, PolicyDecision):
            raise ValidationFailure("review_order needs an Order and the authoritative PolicyDecision")
        if policy_decision.proposal_id != order.proposal_id:
            raise ValidationFailure(
                "policy decision is not bound to this order's proposal",
                details={"order_proposal_id": order.proposal_id, "decision_proposal_id": policy_decision.proposal_id},
            )
        if order.instrument_id != instrument.instrument_id:
            raise ValidationFailure("order does not belong to the supplied instrument")
        store = SqliteComplianceStore(":memory:")
        try:
            return self._review(
                store=store,
                policy_decision=policy_decision,
                order_ref={
                    "order_id": order.order_id,
                    "client_order_id": order.client_order_id,
                    "proposal_id": order.proposal_id,
                    "leg_id": order.leg_id,
                    "instrument_id": order.instrument_id,
                },
                correlation_id=order.correlation_id,
                side=order.side,
                quantity=order.quantity,
                order_type=order.order_type,
                limit_price=order.limit_price,
                quote_unit=order.quote_unit,
                submitted_at=order.created_at,
                instrument=instrument,
                quote=quote,
                now=now,
                strategy_id=strategy_id,
                strategy_version=strategy_version,
                daily_notional_used_gbp=daily_notional_used_gbp,
                strategy_registry=strategy_registry,
                active_kill_switches=active_kill_switches,
                prior_client_order_ids=prior_client_order_ids,
                trader_note=trader_note,
                explanation_request=explanation_request,
                raise_on_store_unavailable=raise_on_store_unavailable,
            )
        finally:
            store.close()

    def review_proposal(
        self,
        proposal: OrderProposal,
        policy_decision: PolicyDecision,
        *,
        instruments: Mapping[str, Instrument],
        quotes: Mapping[str, Quote],
        now: datetime,
        strategy_id: str,
        strategy_version: str,
        daily_notional_used_gbp: Optional[Decimal],
        strategy_registry: Optional[Mapping[str, Mapping[str, Any]]] = None,
        active_kill_switches: Optional[Mapping[str, str]] = None,
        trader_note: Optional[str] = None,
        explanation_request: Optional[str] = None,
        raise_on_store_unavailable: bool = False,
    ) -> list[ComplianceReview]:
        """Advisory review of every leg of a proposal, in leg order.

        The decision must be bound to the proposal id and canonical hash.
        Legs the sibling passes consume its daily notional cap for later legs
        (sibling store accounting on top of ``daily_notional_used_gbp``).
        """
        if not isinstance(proposal, OrderProposal) or not isinstance(policy_decision, PolicyDecision):
            raise ValidationFailure("review_proposal needs an OrderProposal and the authoritative PolicyDecision")
        if policy_decision.proposal_id != proposal.proposal_id or policy_decision.proposal_hash != proposal.proposal_hash():
            raise ValidationFailure(
                "policy decision is not bound to this proposal (id or hash mismatch)",
                details={"proposal_id": proposal.proposal_id},
            )
        store = SqliteComplianceStore(":memory:")
        reviews: list[ComplianceReview] = []
        try:
            for leg in proposal.legs:
                instrument = instruments.get(leg.instrument_id)
                if instrument is None:
                    raise ValidationFailure(f"no instrument supplied for leg {leg.leg_id} ({leg.instrument_id})")
                reviews.append(
                    self._review(
                        store=store,
                        policy_decision=policy_decision,
                        order_ref=self._leg_ref(proposal, leg),
                        correlation_id=proposal.correlation_id,
                        side=leg.side,
                        quantity=leg.quantity,
                        order_type=leg.order_type,
                        limit_price=leg.limit_price,
                        quote_unit=leg.quote_unit,
                        submitted_at=proposal.created_at,
                        instrument=instrument,
                        quote=quotes.get(leg.instrument_id),
                        now=now,
                        strategy_id=strategy_id,
                        strategy_version=strategy_version,
                        daily_notional_used_gbp=daily_notional_used_gbp,
                        strategy_registry=strategy_registry,
                        active_kill_switches=active_kill_switches,
                        prior_client_order_ids=None,
                        trader_note=trader_note,
                        explanation_request=explanation_request,
                        raise_on_store_unavailable=raise_on_store_unavailable,
                    )
                )
        finally:
            store.close()
        return reviews

    @staticmethod
    def _leg_ref(proposal: OrderProposal, leg: OrderLeg) -> dict[str, str]:
        return {
            "order_id": f"{proposal.proposal_id}:{leg.leg_id}",
            "client_order_id": f"{proposal.proposal_id}:{leg.leg_id}",
            "proposal_id": proposal.proposal_id,
            "leg_id": leg.leg_id,
            "instrument_id": leg.instrument_id,
        }

    def explain(self, review: ComplianceReview, question: Optional[str] = None) -> dict[str, Any]:
        """Answer an explanation request about an existing review.

        The request text is untrusted: it is sanitised and screened with the
        sibling's prompt-injection detector, is never interpreted as an
        instruction and is withheld from the answer when it is flagged. The answer always restates the authoritative result of
        the review's embedded decision; ``decision_changed`` is always False.
        """
        if not isinstance(review, ComplianceReview):
            raise ValidationFailure("explain needs a ComplianceReview produced by review_order/review_proposal")
        if question is not None and not isinstance(question, str):
            raise ValidationFailure("question must be text")
        if canonical_hash(review.authoritative_decision) != review.authoritative_decision_hash:
            raise ValidationFailure("review is no longer bound to its authoritative decision")
        findings = detect_prompt_injection({"explanation_request": question}) if question else []
        decision = review.authoritative_decision
        return {
            "review_id": review.review_id,
            "advisory": True,
            "decision_changed": False,
            "authoritative_result": review.authoritative_result.value,
            "authoritative_decision_id": decision.decision_id,
            "authoritative_decision_hash": review.authoritative_decision_hash,
            "authoritative_reason_codes": list(decision.reason_codes),
            "explanation": review.explanation,
            "authoritative_findings": [f.model_dump(mode="json") for f in review.authoritative_findings],
            "advisory_findings": [f.model_dump(mode="json") for f in review.flagged_findings],
            "fca_themes": [
                {"theme_id": t["theme_id"], "title": t["title"], "triggered": t["triggered"]}
                for t in review.fca_theme_evidence
            ],
            "missing_evidence": list(review.missing_evidence),
            "question": "" if not question else ("[withheld: prompt-injection patterns detected]" if findings else sanitize_untrusted_text(question)),
            "question_sha256": hashlib.sha256(question.encode("utf-8")).hexdigest() if question else None,
            "question_injection_findings": findings,
            "question_treated_as": "UNTRUSTED_DATA",
            "disclaimer": review.disclaimer,
        }

    # -- sibling invocation ------------------------------------------------------------------------

    def _review(
        self,
        *,
        store: SqliteComplianceStore,
        policy_decision: PolicyDecision,
        order_ref: dict[str, str],
        correlation_id: str,
        side: Side,
        quantity: Decimal,
        order_type: OrderType,
        limit_price: Optional[Decimal],
        quote_unit: str,
        submitted_at: datetime,
        instrument: Instrument,
        quote: Optional[Quote],
        now: datetime,
        strategy_id: str,
        strategy_version: str,
        daily_notional_used_gbp: Optional[Decimal],
        strategy_registry: Optional[Mapping[str, Mapping[str, Any]]],
        active_kill_switches: Optional[Mapping[str, str]],
        prior_client_order_ids: Optional[Sequence[str]],
        trader_note: Optional[str],
        explanation_request: Optional[str],
        raise_on_store_unavailable: bool,
    ) -> ComplianceReview:
        clock = _utc(now, "now")
        if not isinstance(strategy_id, str) or not strategy_id or not isinstance(strategy_version, str) or not strategy_version:
            raise ValidationFailure("strategy_id and strategy_version are required for the governance check")
        for label, text in (("trader_note", trader_note), ("explanation_request", explanation_request)):
            if text is not None and not isinstance(text, str):
                raise ValidationFailure(f"{label} must be text")
        sibling_id = self._sibling_instrument(instrument)
        if order_type != OrderType.LIMIT or limit_price is None:
            raise CapabilityUnsupported(
                "the sibling price-collar and notional rules need a LIMIT price; MARKET orders are not reviewed",
                details=dict(order_ref),
            )
        if major_currency(quote_unit) != SIBLING_CURRENCY:
            raise CapabilityUnsupported("order is not priced in GBP/GBX", details=dict(order_ref))
        store_available = daily_notional_used_gbp is not None
        base_used = to_decimal(daily_notional_used_gbp, field="daily_notional_used_gbp") if store_available else None
        if base_used is not None and base_used < 0:
            raise ValidationFailure("daily_notional_used_gbp must not be negative")

        catalogue = self._catalogue()
        strategies, registry_info = self._strategies(strategy_registry)
        limit_gbp = to_major(limit_price, quote_unit)
        intent = OrderIntent(
            client_order_id=order_ref["client_order_id"],
            correlation_id=correlation_id,
            strategy_id=strategy_id,
            strategy_version=strategy_version,
            instrument=sibling_id,
            side=side.value,
            quantity=dec_str(quantity),
            limit_price=dec_str(limit_gbp),
            currency=SIBLING_CURRENCY,
            submitted_at_utc=_stamp(_utc(submitted_at, "order timestamp")),
            execution_mode=SIBLING_EXECUTION_MODE,
            trader_note=trader_note,
            external_tool_context=explanation_request,
        )
        try:
            daily_used = (
                base_used + store.get_daily_passed_notional_gbp(strategy_id, _stamp(clock)[:10])
                if base_used is not None
                else None
            )
            context = EvaluationContext(
                now_utc=clock,
                strategies=strategies,
                quotes=self._sibling_quote(sibling_id, instrument, quote),
                active_kill_switches=dict(active_kill_switches or {}),
                daily_notional_used_gbp=daily_used,
                prior_client_order_ids=set(prior_client_order_ids or ()) | store.get_prior_client_order_ids(),
            )
            case_seed = f"{order_ref['order_id']}|{policy_decision.decision_id}|{_stamp(clock)}"
            case_id = "CASE-" + hashlib.sha256(case_seed.encode("utf-8")).hexdigest()[:12].upper()
            evaluation = DeterministicControlEngine(catalogue).evaluate(order=intent, context=context, case_id=case_id)
            store.save_evaluation(evaluation)
            evidence = EvidenceRetriever(catalogue, store).retrieve_for_evaluation(evaluation)
            summary = CaseSummarizer(provider=OfflineTemplateLLMProvider()).summarize(
                evaluation=evaluation, evidence=evidence, now_utc=clock
            )
        except PlatformError:
            raise
        except Exception as exc:
            raise IntegrationFailure(
                f"{self.capability}: sibling compliance review raised {type(exc).__name__}: {exc}",
                details=dict(order_ref),
            ) from exc
        if summary.deterministic_decision != evaluation.decision:
            raise IntegrationFailure(f"{self.capability}: sibling summary diverged from its deterministic decision")

        risk_store = self._risk_store_view(evaluation, store_available, daily_used)
        if not store_available:
            if not risk_store["fail_closed"]:
                raise IntegrationFailure(f"{self.capability}: sibling did not fail closed without risk-store evidence")
            if raise_on_store_unavailable:
                raise StoreUnavailable(
                    "risk store exposure unavailable: compliance review fails closed",
                    details={**order_ref, "blocking_rule_ids": risk_store["blocking_rule_ids"]},
                )
        return self._build_review(
            policy_decision, order_ref, evaluation, summary, catalogue, risk_store, registry_info,
            {"sibling_instrument": sibling_id, "limit_price_gbp": dec_str(limit_gbp), "strategy_id": strategy_id,
             "strategy_version": strategy_version},
        )

    @staticmethod
    def _risk_store_view(evaluation: EvaluationResult, available: bool, daily_used: Optional[Decimal]) -> dict[str, Any]:
        blocking = [
            r.rule_id
            for r in evaluation.rule_results
            if r.rule_id in _RISK_STORE_RULES and r.outcome == RuleOutcome.BLOCK
        ]
        fail_closed = (not available) and set(blocking) == set(_RISK_STORE_RULES) and evaluation.decision.value == "BLOCK"
        return {
            "available": available,
            "daily_notional_used_gbp": dec_str(daily_used) if daily_used is not None else None,
            "fail_closed": fail_closed,
            "blocking_rule_ids": blocking if not available else [],
            "error_code": None if available else StoreUnavailable.code,
        }

    def _build_review(
        self,
        policy_decision: PolicyDecision,
        order_ref: dict[str, str],
        evaluation: EvaluationResult,
        summary: CaseSummary,
        catalogue: PolicyCatalogue,
        risk_store: dict[str, Any],
        registry_info: dict[str, Any],
        translation: dict[str, str],
    ) -> ComplianceReview:
        sibling_decision = evaluation.decision.value
        authoritative = policy_decision.result
        if authoritative == PolicyResult.PASS and sibling_decision != "PASS":
            alignment = ALIGN_STRICTER
        elif authoritative == PolicyResult.DENY and sibling_decision == "PASS":
            alignment = ALIGN_NO_CONCERN
        else:
            alignment = ALIGN_CONSISTENT

        flagged = [
            RuleFinding(
                rule_id=r.rule_id,
                passed=False,
                reason_code=f"COMPLIANCE_{r.outcome.value}",
                message=r.message,
            )
            for r in evaluation.triggered_rules
        ]
        failed_authoritative = [f for f in policy_decision.findings if not f.passed]

        themes: list[dict[str, Any]] = []
        for theme_id, theme in sorted(catalogue.fca_themes.items()):
            controls = [
                {
                    "rule_id": r.rule_id,
                    "rule_name": r.rule_name,
                    "outcome": r.outcome.value,
                    "severity": r.severity,
                    "message": r.message,
                    "evidence": json.loads(json.dumps(r.evidence, sort_keys=True, default=str)),
                }
                for r in evaluation.rule_results
                if theme_id in r.fca_themes
            ]
            if controls:
                themes.append(
                    {
                        "theme_id": theme_id,
                        "title": theme.title,
                        "summary": theme.summary,
                        "expected_evidence": list(theme.expected_evidence),
                        "triggered": theme_id in evaluation.fca_themes,
                        "controls": controls,
                    }
                )

        failed_text = (
            " Failed authoritative rules: "
            + "; ".join(f"{f.rule_id} [{f.reason_code}] {f.message}" for f in failed_authoritative)
            + "."
            if failed_authoritative
            else ""
        )
        explanation = (
            f"Authoritative policy result: {authoritative.value} (decision {policy_decision.decision_id}, "
            f"policy {policy_decision.policy_version}, stage {policy_decision.stage}).{failed_text} "
            f"Advisory compliance review ({alignment}): {summary.executive_summary} "
            f"This review is advisory: it cannot approve, override or change the authoritative {authoritative.value}."
        )
        return ComplianceReview(
            review_id=f"CR-{evaluation.case_id[5:]}",
            authoritative_decision=policy_decision,
            authoritative_decision_hash=canonical_hash(policy_decision),
            order_ref=dict(order_ref),
            sibling_decision=sibling_decision,
            alignment=alignment,
            escalation_recommended=alignment == ALIGN_STRICTER,
            explanation=explanation,
            authoritative_findings=failed_authoritative,
            flagged_findings=flagged,
            blocking_rule_ids=[r.rule_id for r in evaluation.rule_results if r.outcome == RuleOutcome.BLOCK],
            fca_theme_evidence=themes,
            missing_evidence=list(summary.missing_evidence),
            reviewer_questions=list(summary.reviewer_questions),
            injection_detected=evaluation.injection_detected,
            injection_warnings=list(summary.injection_warnings),
            risk_store=risk_store,
            disclaimer=summary.regulatory_disclaimer,
            provenance={
                "sibling_project": self.project_dir,
                "sibling_package": "compliance_agent",
                "sibling_version": metadata.version("ai-trading-compliance-agent"),
                "sibling_case_id": evaluation.case_id,
                "policy_version": evaluation.policy_version,
                "policy_hash": evaluation.policy_hash,
                "evaluated_at_utc": evaluation.evaluated_at_utc,
                "summary_provider": summary.provider_name,
                "strategy_registry": registry_info,
                "controls_evaluated": len(evaluation.rule_results),
                "computed_order_notional_gbp": evaluation.evidence_snapshot.get("computed_order_notional_gbp"),
                **translation,
            },
        )

    # -- contract --------------------------------------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        """Replay the sibling's own 10-order fixture and risk-store drill through its service."""
        try:
            service = build_default_service(project_root=self.project_path, db_path=":memory:")
            report = run_synthetic_replay(
                service=service,
                orders_path=self.fixture_path("fixtures", "synthetic_orders.json"),
                include_reviewer_demo=False,
                include_failure_recovery_drill=True,
            )
        except PlatformError:
            raise
        except Exception as exc:
            raise IntegrationFailure(f"{self.capability}: sibling replay raised {type(exc).__name__}: {exc}") from exc
        drill = report.failure_recovery_drill
        if report.expected_match_count != report.total_orders or drill.get("risk_store_outage_decision") != "BLOCK":
            raise IntegrationFailure(f"{self.capability}: sibling replay did not match its expected decisions")
        blocked = [b for b in report.cases if b.evaluation.decision.value != "PASS"]
        if any(b.summary.deterministic_decision != b.evaluation.decision for b in report.cases):
            raise IntegrationFailure(f"{self.capability}: a sibling summary contradicted its deterministic decision")
        metadata_view = self.policy_metadata()
        summary = {
            "policy_version": report.policy_version,
            "policy_hash": report.policy_hash,
            "rules": metadata_view["rule_count"],
            "fca_themes": [t["theme_id"] for t in metadata_view["fca_themes"]],
            "orders": report.total_orders,
            "decisions": dict(report.counts_by_decision),
            "expected_match": report.expected_match_count,
            "non_pass_cases_with_theme_evidence": sum(1 for b in blocked if b.summary.mapped_fca_themes),
            "injection_flagged_orders": [
                b.evaluation.client_order_id for b in report.cases if b.evaluation.injection_detected
            ],
            "risk_store_outage_decision": drill.get("risk_store_outage_decision"),
            "kill_switch_active_decision": drill.get("kill_switch_active_decision"),
            "post_recovery_decision": drill.get("post_recovery_decision"),
            "adapter_exposes_override": any(
                word in name.lower() for name in self.operations for word in ("override", "approve", "kill")
            ),
        }
        return self.evidence(
            invoked=[
                "compliance_agent.services.evidence_pack.build_default_service",
                "compliance_agent.services.evidence_pack.run_synthetic_replay",
                "compliance_agent.services.compliance_service.ComplianceService.evaluate_order",
                "compliance_agent.domain.controls.DeterministicControlEngine.evaluate",
                "compliance_agent.llm.retrieval.EvidenceRetriever.retrieve_for_evaluation",
                "compliance_agent.llm.summarizer.CaseSummarizer.summarize",
            ],
            summary=summary,
        )
