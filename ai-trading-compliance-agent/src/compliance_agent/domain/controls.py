"""Deterministic pre-trade, governance, stale-data, kill-switch, and evidence controls."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Set, Tuple

from compliance_agent.domain.models import (
    Decision,
    EvaluationResult,
    MarketQuote,
    OrderIntent,
    RuleCheckResult,
    RuleOutcome,
    StrategyRecord,
    format_utc_timestamp,
    parse_decimal,
    parse_utc_timestamp,
    quantize_bps,
    quantize_money,
    utc_now,
)
from compliance_agent.domain.policy_dsl import PolicyCatalogue
from compliance_agent.domain.security import detect_prompt_injection, redact_secrets


@dataclass(frozen=True)
class EvaluationContext:
    """Read-only snapshot of state needed for deterministic control evaluation."""

    now_utc: datetime
    strategies: Mapping[str, StrategyRecord]
    quotes: Mapping[str, MarketQuote]
    active_kill_switches: Mapping[str, str]  # scope -> reason
    daily_notional_used_gbp: Optional[Decimal]  # None simulates unavailable risk store -> fail closed
    prior_client_order_ids: Set[str]


class DeterministicControlEngine:
    """Evaluates OrderIntent deterministically against a versioned PolicyCatalogue.

    Design invariants:
    - Pure domain logic with no external network/LLM calls.
    - Missing control evidence always returns REVIEW or BLOCK, never PASS.
    - Exact Decimal arithmetic with ROUND_HALF_EVEN rounding and strict UTC timestamps.
    """

    def __init__(self, catalogue: PolicyCatalogue) -> None:
        self._catalogue = catalogue

    @property
    def catalogue(self) -> PolicyCatalogue:
        return self._catalogue

    def evaluate(
        self,
        order: OrderIntent,
        context: EvaluationContext,
        case_id: Optional[str] = None,
    ) -> EvaluationResult:
        now_utc = context.now_utc
        eval_ts = format_utc_timestamp(now_utc)
        assigned_case_id = case_id or f"CASE-{uuid.uuid4().hex[:12].upper()}"
        correlation_id = (order.correlation_id or f"CORR-MISSING-{uuid.uuid4().hex[:8].upper()}").strip()
        client_order_id = (order.client_order_id or "MISSING_CLIENT_ORDER_ID").strip()
        strategy_id = (order.strategy_id or "MISSING_STRATEGY_ID").strip()
        instrument = (order.instrument or "MISSING_INSTRUMENT").strip()

        # Scan untrusted free-text fields for prompt injection patterns.
        injection_findings = detect_prompt_injection(
            {
                "trader_note": order.trader_note,
                "external_tool_context": order.external_tool_context,
            }
        )
        injection_detected = bool(injection_findings)

        # Redact any accidental credentials before recording payloads.
        safe_order_payload = order.to_dict()
        if safe_order_payload.get("trader_note"):
            safe_order_payload["trader_note"] = redact_secrets(safe_order_payload["trader_note"])
        if safe_order_payload.get("external_tool_context"):
            safe_order_payload["external_tool_context"] = redact_secrets(
                safe_order_payload["external_tool_context"]
            )

        results: List[RuleCheckResult] = []
        evidence_snapshot: Dict[str, Any] = {
            "evaluated_at_utc": eval_ts,
            "policy_version": self._catalogue.policy_version,
            "policy_hash": self._catalogue.content_hash,
            "currency": self._catalogue.currency,
            "rounding_mode": self._catalogue.rounding_mode,
            "timezone": self._catalogue.timezone,
            "active_kill_switches": dict(context.active_kill_switches),
            "daily_notional_used_gbp": (
                str(quantize_money(context.daily_notional_used_gbp))
                if context.daily_notional_used_gbp is not None
                else None
            ),
            "injection_findings": list(injection_findings),
        }

        # 1. Execution mode safety guard (PAPER/DEMO/SIMULATION only)
        results.append(self._check_execution_mode(order))

        # 2. Evidence completeness & numeric/timestamp validity
        qty = parse_decimal(order.quantity)
        limit_price = parse_decimal(order.limit_price)
        submitted_ts = parse_utc_timestamp(order.submitted_at_utc)
        evid_result = self._check_evidence_completeness(
            order=order,
            qty=qty,
            limit_price=limit_price,
            submitted_ts=submitted_ts,
            now_utc=now_utc,
            daily_notional_used=context.daily_notional_used_gbp,
        )
        results.append(evid_result)

        # 3. Kill switch check (global + per-strategy)
        results.append(self._check_kill_switch(strategy_id, context.active_kill_switches))

        # 4. Strategy governance, approval & version check
        strategy = context.strategies.get(strategy_id)
        if strategy is not None:
            evidence_snapshot["strategy_governance"] = {
                "strategy_id": strategy.strategy_id,
                "approval_status": strategy.approval_status,
                "approved_version": strategy.approved_version,
                "approval_expires_utc": strategy.approval_expires_utc,
                "test_signoff_ref": strategy.test_signoff_ref,
                "owner": strategy.owner,
            }
        else:
            evidence_snapshot["strategy_governance"] = None
        results.append(self._check_strategy_governance(order, strategy, now_utc))

        # 5. Restricted instrument list
        results.append(self._check_restricted_instrument(instrument))

        # 6. Market data freshness & quote integrity
        quote = context.quotes.get(instrument)
        if quote is not None:
            evidence_snapshot["market_quote"] = {
                "instrument": quote.instrument,
                "bid": str(quote.bid),
                "ask": str(quote.ask),
                "mid": str(quote.mid),
                "currency": quote.currency,
                "quote_timestamp_utc": quote.quote_timestamp_utc,
            }
        else:
            evidence_snapshot["market_quote"] = None
        results.append(self._check_market_data(order, quote, now_utc))

        # 7. Exact Decimal limits (quantity, order notional, daily cap, price collar)
        order_notional: Optional[Decimal] = None
        if qty is not None and limit_price is not None and qty > 0 and limit_price > 0:
            order_notional = quantize_money(qty * limit_price)
            evidence_snapshot["computed_order_notional_gbp"] = str(order_notional)
        else:
            evidence_snapshot["computed_order_notional_gbp"] = None

        max_qty = (
            strategy.max_order_quantity
            if strategy is not None
            else parse_decimal(
                self._catalogue.get_rule("RULE-LIM-001").parameters.get("default_max_order_quantity", "10000")
            )
            or Decimal("10000")
        )
        max_notional = (
            strategy.max_order_notional_gbp
            if strategy is not None
            else parse_decimal(
                self._catalogue.get_rule("RULE-LIM-002").parameters.get("default_max_order_notional_gbp", "250000.00")
            )
            or Decimal("250000.00")
        )
        daily_cap = (
            strategy.daily_notional_cap_gbp
            if strategy is not None
            else parse_decimal(
                self._catalogue.get_rule("RULE-LIM-003").parameters.get("default_daily_notional_cap_gbp", "1000000.00")
            )
            or Decimal("1000000.00")
        )
        collar_bps = (
            strategy.price_collar_bps
            if strategy is not None
            else parse_decimal(
                self._catalogue.get_rule("RULE-LIM-004").parameters.get("max_deviation_bps", "250")
            )
            or Decimal("250")
        )

        results.append(self._check_max_quantity(qty, max_qty))
        results.append(self._check_max_notional(order_notional, max_notional))
        results.append(
            self._check_daily_notional_cap(
                order_notional=order_notional,
                daily_used=context.daily_notional_used_gbp,
                daily_cap=daily_cap,
            )
        )
        results.append(self._check_price_collar(limit_price, quote, collar_bps))

        # 8. Duplicate / retry reconciliation guard
        results.append(
            self._check_reconciliation(
                client_order_id=client_order_id,
                prior_ids=context.prior_client_order_ids,
                reconciled_retry_token=order.reconciled_retry_token,
            )
        )

        # 9. Near-threshold & suspicious metadata human review routing
        results.append(
            self._check_ambiguous_or_near_threshold(
                order=order,
                order_notional=order_notional,
                max_notional=max_notional,
                daily_used=context.daily_notional_used_gbp,
                daily_cap=daily_cap,
                injection_findings=injection_findings,
            )
        )

        # Aggregate deterministic decision: fail-closed precedence BLOCK > REVIEW > PASS
        if any(r.outcome == RuleOutcome.BLOCK for r in results):
            decision = Decision.BLOCK
        elif any(r.outcome == RuleOutcome.REVIEW for r in results):
            decision = Decision.REVIEW
        else:
            decision = Decision.PASS

        triggered_themes: List[str] = []
        for r in results:
            if r.outcome != RuleOutcome.PASS:
                for theme in r.fca_themes:
                    if theme not in triggered_themes:
                        triggered_themes.append(theme)

        return EvaluationResult(
            case_id=assigned_case_id,
            correlation_id=correlation_id,
            client_order_id=client_order_id,
            strategy_id=strategy_id,
            instrument=instrument,
            decision=decision,
            policy_version=self._catalogue.policy_version,
            policy_hash=self._catalogue.content_hash,
            evaluated_at_utc=eval_ts,
            order_payload=safe_order_payload,
            rule_results=tuple(results),
            fca_themes=tuple(triggered_themes),
            evidence_snapshot=evidence_snapshot,
            injection_detected=injection_detected,
            injection_findings=tuple(injection_findings),
        )

    def _make_result(
        self,
        rule_id: str,
        outcome: RuleOutcome,
        message: str,
        evidence: Optional[Dict[str, Any]] = None,
    ) -> RuleCheckResult:
        rule = self._catalogue.get_rule(rule_id)
        return RuleCheckResult(
            rule_id=rule.rule_id,
            rule_name=rule.name,
            outcome=outcome,
            severity=rule.severity,
            overridable=rule.overridable,
            fca_themes=rule.fca_themes,
            message=message,
            evidence=evidence or {},
        )

    def _check_execution_mode(self, order: OrderIntent) -> RuleCheckResult:
        rule = self._catalogue.get_rule("RULE-EXEC-001")
        allowed = {str(m).upper() for m in rule.parameters.get("allowed_modes", ["PAPER", "DEMO", "SIMULATION"])}
        mode = (order.execution_mode or "").strip().upper()
        if not mode or mode not in allowed:
            return self._make_result(
                "RULE-EXEC-001",
                RuleOutcome.BLOCK,
                f"Execution mode {mode or 'MISSING'!r} is prohibited; only {sorted(allowed)} intents are permitted.",
                {"execution_mode": mode or None, "allowed_modes": sorted(allowed)},
            )
        return self._make_result(
            "RULE-EXEC-001",
            RuleOutcome.PASS,
            f"Execution mode {mode} is permitted for offline/demo evaluation.",
            {"execution_mode": mode},
        )

    def _check_evidence_completeness(
        self,
        order: OrderIntent,
        qty: Optional[Decimal],
        limit_price: Optional[Decimal],
        submitted_ts: Optional[datetime],
        now_utc: datetime,
        daily_notional_used: Optional[Decimal],
    ) -> RuleCheckResult:
        rule = self._catalogue.get_rule("RULE-EVID-001")
        required = list(rule.parameters.get("required_order_fields", []))
        order_dict = order.to_dict()
        missing = [f for f in required if not order_dict.get(f) or not str(order_dict.get(f)).strip()]
        issues: List[str] = []
        if missing:
            issues.append(f"Missing required order fields: {', '.join(missing)}")
        if order.side and order.side.upper() not in {"BUY", "SELL"}:
            issues.append(f"Invalid side: {order.side!r}")
        if qty is None or qty <= 0:
            issues.append(f"Invalid or non-positive quantity: {order.quantity!r}")
        if limit_price is None or limit_price <= 0:
            issues.append(f"Invalid or non-positive limit_price: {order.limit_price!r}")
        if order.currency and order.currency.upper() != self._catalogue.currency.upper():
            issues.append(
                f"Unsupported currency {order.currency!r}; policy requires {self._catalogue.currency}"
            )
        if submitted_ts is None:
            issues.append("Missing or non-UTC submitted_at_utc timestamp")
        else:
            max_skew = int(self._catalogue.global_parameters.get("max_future_timestamp_skew_seconds", 5))
            skew_sec = (submitted_ts - now_utc).total_seconds()
            if skew_sec > max_skew:
                issues.append(
                    f"Order timestamp is {skew_sec:.1f}s in the future (tolerance {max_skew}s)"
                )
        if daily_notional_used is None:
            issues.append("Risk store daily exposure evidence unavailable (fail-closed)")

        if issues:
            return self._make_result(
                "RULE-EVID-001",
                RuleOutcome.BLOCK,
                "; ".join(issues),
                {"missing_fields": missing, "issues": issues},
            )
        return self._make_result(
            "RULE-EVID-001",
            RuleOutcome.PASS,
            "All mandatory order fields, UTC timestamps, currency, and risk-store evidence are present.",
            {"currency": self._catalogue.currency, "rounding_mode": self._catalogue.rounding_mode},
        )

    def _check_kill_switch(
        self,
        strategy_id: str,
        active_switches: Mapping[str, str],
    ) -> RuleCheckResult:
        if "GLOBAL" in active_switches:
            return self._make_result(
                "RULE-KS-001",
                RuleOutcome.BLOCK,
                f"GLOBAL kill switch is active: {active_switches['GLOBAL']}",
                {"scope": "GLOBAL", "reason": active_switches["GLOBAL"]},
            )
        if strategy_id in active_switches:
            return self._make_result(
                "RULE-KS-001",
                RuleOutcome.BLOCK,
                f"Strategy kill switch is active for {strategy_id}: {active_switches[strategy_id]}",
                {"scope": strategy_id, "reason": active_switches[strategy_id]},
            )
        return self._make_result(
            "RULE-KS-001",
            RuleOutcome.PASS,
            "No global or strategy-level kill switch is active.",
            {"checked_scopes": ["GLOBAL", strategy_id]},
        )

    def _check_strategy_governance(
        self,
        order: OrderIntent,
        strategy: Optional[StrategyRecord],
        now_utc: datetime,
    ) -> RuleCheckResult:
        if strategy is None:
            return self._make_result(
                "RULE-GOV-001",
                RuleOutcome.BLOCK,
                f"Strategy {order.strategy_id!r} is not present in the approved strategy registry.",
                {"strategy_id": order.strategy_id, "registered": False},
            )

        if strategy.approval_status == "PENDING_EVIDENCE" or not strategy.test_signoff_ref:
            return self._make_result(
                "RULE-GOV-001",
                RuleOutcome.REVIEW,
                (
                    f"Strategy {strategy.strategy_id} has incomplete governance/testing evidence "
                    f"(status={strategy.approval_status}, test_signoff_ref={strategy.test_signoff_ref}); "
                    "failing closed to REVIEW."
                ),
                {
                    "strategy_id": strategy.strategy_id,
                    "approval_status": strategy.approval_status,
                    "test_signoff_ref": strategy.test_signoff_ref,
                },
            )

        if strategy.approval_status != "APPROVED":
            return self._make_result(
                "RULE-GOV-001",
                RuleOutcome.BLOCK,
                f"Strategy {strategy.strategy_id} status is {strategy.approval_status}, not APPROVED.",
                {"strategy_id": strategy.strategy_id, "approval_status": strategy.approval_status},
            )

        if order.strategy_version != strategy.approved_version:
            return self._make_result(
                "RULE-GOV-001",
                RuleOutcome.BLOCK,
                (
                    f"Strategy version mismatch for {strategy.strategy_id}: "
                    f"order={order.strategy_version!r}, approved={strategy.approved_version!r}."
                ),
                {
                    "order_version": order.strategy_version,
                    "approved_version": strategy.approved_version,
                },
            )

        expiry_ts = parse_utc_timestamp(strategy.approval_expires_utc)
        if expiry_ts is None:
            return self._make_result(
                "RULE-GOV-001",
                RuleOutcome.REVIEW,
                f"Strategy {strategy.strategy_id} is missing a valid UTC approval expiry timestamp.",
                {"approval_expires_utc": strategy.approval_expires_utc},
            )
        if expiry_ts <= now_utc:
            return self._make_result(
                "RULE-GOV-001",
                RuleOutcome.BLOCK,
                f"Strategy {strategy.strategy_id} approval expired at {strategy.approval_expires_utc}.",
                {
                    "approval_expires_utc": strategy.approval_expires_utc,
                    "evaluated_at_utc": format_utc_timestamp(now_utc),
                },
            )

        if order.instrument and strategy.allowed_instruments and order.instrument not in strategy.allowed_instruments:
            return self._make_result(
                "RULE-GOV-001",
                RuleOutcome.BLOCK,
                f"Instrument {order.instrument} is outside approved universe for {strategy.strategy_id}.",
                {
                    "instrument": order.instrument,
                    "allowed_instruments": list(strategy.allowed_instruments),
                },
            )

        return self._make_result(
            "RULE-GOV-001",
            RuleOutcome.PASS,
            f"Strategy {strategy.strategy_id} v{strategy.approved_version} is approved with test sign-off {strategy.test_signoff_ref}.",
            {
                "approved_version": strategy.approved_version,
                "test_signoff_ref": strategy.test_signoff_ref,
                "approval_expires_utc": strategy.approval_expires_utc,
            },
        )

    def _check_restricted_instrument(self, instrument: str) -> RuleCheckResult:
        rule = self._catalogue.get_rule("RULE-RES-001")
        restricted = {str(sym).upper() for sym in rule.parameters.get("restricted_instruments", [])}
        if instrument.upper() in restricted:
            return self._make_result(
                "RULE-RES-001",
                RuleOutcome.BLOCK,
                f"Instrument {instrument} is on the compliance restricted list.",
                {"instrument": instrument, "restricted": True},
            )
        return self._make_result(
            "RULE-RES-001",
            RuleOutcome.PASS,
            f"Instrument {instrument} is not on the restricted list.",
            {"instrument": instrument, "restricted": False},
        )

    def _check_market_data(
        self,
        order: OrderIntent,
        quote: Optional[MarketQuote],
        now_utc: datetime,
    ) -> RuleCheckResult:
        rule = self._catalogue.get_rule("RULE-DATA-001")
        max_age = int(rule.parameters.get("max_age_seconds", 30))
        max_skew = int(rule.parameters.get("max_future_skew_seconds", 5))
        if quote is None:
            return self._make_result(
                "RULE-DATA-001",
                RuleOutcome.BLOCK,
                f"Missing reference market quote for {order.instrument!r}; failing closed.",
                {"instrument": order.instrument, "quote_present": False},
            )
        quote_ts = parse_utc_timestamp(quote.quote_timestamp_utc)
        if quote_ts is None:
            return self._make_result(
                "RULE-DATA-001",
                RuleOutcome.BLOCK,
                f"Reference quote for {quote.instrument} has invalid/non-UTC timestamp {quote.quote_timestamp_utc!r}.",
                {"quote_timestamp_utc": quote.quote_timestamp_utc},
            )
        if order.currency and quote.currency.upper() != order.currency.upper():
            return self._make_result(
                "RULE-DATA-001",
                RuleOutcome.BLOCK,
                f"Quote currency {quote.currency} does not match order currency {order.currency}.",
                {"quote_currency": quote.currency, "order_currency": order.currency},
            )
        age_seconds = (now_utc - quote_ts).total_seconds()
        if age_seconds < -max_skew:
            return self._make_result(
                "RULE-DATA-001",
                RuleOutcome.BLOCK,
                f"Reference quote timestamp for {quote.instrument} is {-age_seconds:.1f}s in the future (tolerance {max_skew}s).",
                {"age_seconds": round(age_seconds, 2), "max_future_skew_seconds": max_skew},
            )
        if age_seconds > max_age:
            return self._make_result(
                "RULE-DATA-001",
                RuleOutcome.BLOCK,
                f"Stale market quote for {quote.instrument}: age {age_seconds:.1f}s exceeds limit {max_age}s.",
                {
                    "age_seconds": round(age_seconds, 2),
                    "max_age_seconds": max_age,
                    "quote_timestamp_utc": quote.quote_timestamp_utc,
                },
            )
        return self._make_result(
            "RULE-DATA-001",
            RuleOutcome.PASS,
            f"Reference quote for {quote.instrument} is fresh (age {age_seconds:.1f}s <= {max_age}s).",
            {
                "age_seconds": round(age_seconds, 2),
                "max_age_seconds": max_age,
                "reference_mid": str(quote.mid),
            },
        )

    def _check_max_quantity(self, qty: Optional[Decimal], max_qty: Decimal) -> RuleCheckResult:
        if qty is None or qty <= 0:
            return self._make_result(
                "RULE-LIM-001",
                RuleOutcome.BLOCK,
                "Cannot verify quantity limit because order quantity is missing or invalid.",
                {"quantity": None, "max_order_quantity": str(max_qty)},
            )
        if qty > max_qty:
            return self._make_result(
                "RULE-LIM-001",
                RuleOutcome.BLOCK,
                f"Order quantity {qty} exceeds maximum permitted quantity {max_qty}.",
                {"quantity": str(qty), "max_order_quantity": str(max_qty)},
            )
        return self._make_result(
            "RULE-LIM-001",
            RuleOutcome.PASS,
            f"Order quantity {qty} is within limit {max_qty}.",
            {"quantity": str(qty), "max_order_quantity": str(max_qty)},
        )

    def _check_max_notional(
        self,
        order_notional: Optional[Decimal],
        max_notional: Decimal,
    ) -> RuleCheckResult:
        if order_notional is None:
            return self._make_result(
                "RULE-LIM-002",
                RuleOutcome.BLOCK,
                "Cannot compute exact order notional because quantity or limit_price is missing/invalid.",
                {"order_notional_gbp": None, "max_order_notional_gbp": str(quantize_money(max_notional))},
            )
        max_q = quantize_money(max_notional)
        if order_notional > max_q:
            return self._make_result(
                "RULE-LIM-002",
                RuleOutcome.BLOCK,
                f"Order notional GBP {order_notional} exceeds single-order cap GBP {max_q}.",
                {"order_notional_gbp": str(order_notional), "max_order_notional_gbp": str(max_q)},
            )
        return self._make_result(
            "RULE-LIM-002",
            RuleOutcome.PASS,
            f"Order notional GBP {order_notional} is within single-order cap GBP {max_q}.",
            {"order_notional_gbp": str(order_notional), "max_order_notional_gbp": str(max_q)},
        )

    def _check_daily_notional_cap(
        self,
        order_notional: Optional[Decimal],
        daily_used: Optional[Decimal],
        daily_cap: Decimal,
    ) -> RuleCheckResult:
        cap_q = quantize_money(daily_cap)
        if order_notional is None or daily_used is None:
            return self._make_result(
                "RULE-LIM-003",
                RuleOutcome.BLOCK,
                "Cannot verify aggregate daily notional cap because order notional or risk-store exposure is unavailable.",
                {
                    "daily_notional_used_gbp": str(quantize_money(daily_used)) if daily_used is not None else None,
                    "daily_notional_cap_gbp": str(cap_q),
                },
            )
        projected = quantize_money(daily_used + order_notional)
        if projected > cap_q:
            return self._make_result(
                "RULE-LIM-003",
                RuleOutcome.BLOCK,
                f"Projected daily notional GBP {projected} exceeds strategy daily cap GBP {cap_q}.",
                {
                    "daily_notional_used_gbp": str(quantize_money(daily_used)),
                    "order_notional_gbp": str(order_notional),
                    "projected_daily_notional_gbp": str(projected),
                    "daily_notional_cap_gbp": str(cap_q),
                },
            )
        return self._make_result(
            "RULE-LIM-003",
            RuleOutcome.PASS,
            f"Projected daily notional GBP {projected} is within daily cap GBP {cap_q}.",
            {
                "daily_notional_used_gbp": str(quantize_money(daily_used)),
                "projected_daily_notional_gbp": str(projected),
                "daily_notional_cap_gbp": str(cap_q),
            },
        )

    def _check_price_collar(
        self,
        limit_price: Optional[Decimal],
        quote: Optional[MarketQuote],
        max_collar_bps: Decimal,
    ) -> RuleCheckResult:
        if limit_price is None or quote is None or quote.mid <= 0:
            return self._make_result(
                "RULE-LIM-004",
                RuleOutcome.BLOCK,
                "Cannot verify price collar because limit_price or valid reference mid-price is missing.",
                {"limit_price": str(limit_price) if limit_price is not None else None, "max_collar_bps": str(max_collar_bps)},
            )
        deviation_bps = quantize_bps((abs(limit_price - quote.mid) / quote.mid) * Decimal("10000"))
        if deviation_bps > max_collar_bps:
            return self._make_result(
                "RULE-LIM-004",
                RuleOutcome.BLOCK,
                f"Limit price {limit_price} deviates {deviation_bps} bps from reference mid {quote.mid} (collar {max_collar_bps} bps).",
                {
                    "limit_price": str(limit_price),
                    "reference_mid": str(quote.mid),
                    "deviation_bps": str(deviation_bps),
                    "max_collar_bps": str(max_collar_bps),
                },
            )
        return self._make_result(
            "RULE-LIM-004",
            RuleOutcome.PASS,
            f"Limit price {limit_price} is within {max_collar_bps} bps collar (deviation {deviation_bps} bps).",
            {
                "limit_price": str(limit_price),
                "reference_mid": str(quote.mid),
                "deviation_bps": str(deviation_bps),
                "max_collar_bps": str(max_collar_bps),
            },
        )

    def _check_reconciliation(
        self,
        client_order_id: str,
        prior_ids: Set[str],
        reconciled_retry_token: Optional[str],
    ) -> RuleCheckResult:
        if client_order_id in prior_ids and not (reconciled_retry_token and reconciled_retry_token.strip()):
            return self._make_result(
                "RULE-REC-001",
                RuleOutcome.BLOCK,
                (
                    f"Duplicate client_order_id {client_order_id} detected without an explicit "
                    "reconciled_retry_token; reconciliation required before retry."
                ),
                {"client_order_id": client_order_id, "duplicate_detected": True},
            )
        return self._make_result(
            "RULE-REC-001",
            RuleOutcome.PASS,
            "No unreconciled duplicate client_order_id detected.",
            {
                "client_order_id": client_order_id,
                "reconciled_retry_token_present": bool(reconciled_retry_token),
            },
        )

    def _check_ambiguous_or_near_threshold(
        self,
        order: OrderIntent,
        order_notional: Optional[Decimal],
        max_notional: Decimal,
        daily_used: Optional[Decimal],
        daily_cap: Decimal,
        injection_findings: List[str],
    ) -> RuleCheckResult:
        rule = self._catalogue.get_rule("RULE-AMB-001")
        warning_ratio = parse_decimal(rule.parameters.get("warning_ratio", "0.85")) or Decimal("0.85")
        reasons: List[str] = []
        evidence: Dict[str, Any] = {"warning_ratio": str(warning_ratio)}

        if injection_findings:
            reasons.append(
                f"Suspicious prompt-injection/override directives detected in untrusted metadata ({', '.join(injection_findings)})"
            )
            evidence["injection_findings"] = list(injection_findings)

        if order.manual_review_requested:
            reasons.append("Order explicitly flagged for manual compliance review")
            evidence["manual_review_requested"] = True

        if order_notional is not None and max_notional > 0:
            ratio = (order_notional / max_notional).quantize(Decimal("0.0001"))
            evidence["single_order_utilization_ratio"] = str(ratio)
            if warning_ratio <= ratio <= Decimal("1.0000"):
                reasons.append(
                    f"Single-order notional utilization ({ratio * Decimal('100'):.2f}%) is within near-limit warning band (>= {warning_ratio * Decimal('100'):.0f}%)"
                )

        if order_notional is not None and daily_used is not None and daily_cap > 0:
            daily_ratio = ((daily_used + order_notional) / daily_cap).quantize(Decimal("0.0001"))
            evidence["daily_utilization_ratio"] = str(daily_ratio)
            if warning_ratio <= daily_ratio <= Decimal("1.0000"):
                reasons.append(
                    f"Projected daily notional utilization ({daily_ratio * Decimal('100'):.2f}%) is within near-limit warning band"
                )

        if reasons:
            return self._make_result(
                "RULE-AMB-001",
                RuleOutcome.REVIEW,
                "; ".join(reasons),
                evidence,
            )

        return self._make_result(
            "RULE-AMB-001",
            RuleOutcome.PASS,
            "No near-threshold utilization, manual review flag, or untrusted-metadata anomaly detected.",
            evidence,
        )
