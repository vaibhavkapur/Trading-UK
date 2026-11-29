"""Independent deterministic policy and risk engine."""

from __future__ import annotations

from decimal import Decimal
from typing import Dict, List

from mbatp.clock import Clock, parse_utc
from mbatp.evidence import EvidenceStore, scan_untrusted_text
from mbatp.kill_switch import KillSwitch
from mbatp.models import (
    AccountSnapshot,
    MarketQuote,
    OrderSide,
    PaperOrderIntent,
    PlatformConfig,
    PolicyCheckResult,
    PolicyDecision,
    TradingMode,
    quantize_money,
    quantize_pct,
)
from mbatp.network_policy import NetworkPolicy
from mbatp.registry import BrokerCapabilityRegistry, BrokerRegistryError

_FORBIDDEN_METADATA_KEYS = frozenset({
    "auto_approve",
    "bypass_policy",
    "skip_approval",
    "override_approver",
    "force_live",
    "approver_role",
})


class PolicyRiskEngine:
    """Deterministic pre-approval risk, freshness, capability, and security gate."""

    def __init__(
        self,
        *,
        config: PlatformConfig,
        registry: BrokerCapabilityRegistry,
        network_policy: NetworkPolicy,
        evidence_store: EvidenceStore,
        kill_switch: KillSwitch,
        clock: Clock,
    ) -> None:
        self._config = config
        self._registry = registry
        self._network_policy = network_policy
        self._evidence_store = evidence_store
        self._kill_switch = kill_switch
        self._clock = clock

    def evaluate(
        self,
        *,
        intent: PaperOrderIntent,
        snapshots: Dict[str, AccountSnapshot],
        quotes: Dict[str, MarketQuote],
        session_order_count: int = 0,
    ) -> PolicyDecision:
        checks: List[PolicyCheckResult] = []
        security_violation = False
        now = self._clock.now()

        # 1. Kill switch
        ks_ok = not self._kill_switch.is_active
        checks.append(
            PolicyCheckResult(
                rule_id="KILL_SWITCH_INACTIVE",
                passed=ks_ok,
                severity="BLOCK",
                message="Kill switch is inactive"
                if ks_ok
                else f"Kill switch ACTIVE: {self._kill_switch.state.reason}",
            )
        )

        # 2. Paper/demo trading mode only
        mode_ok = intent.mode in (TradingMode.PAPER, TradingMode.DEMO)
        if not mode_ok:
            security_violation = True
        checks.append(
            PolicyCheckResult(
                rule_id="PAPER_MODE_ONLY",
                passed=mode_ok,
                severity="BLOCK",
                message="Intent targets paper/demo mode"
                if mode_ok
                else f"Forbidden trading mode {intent.mode.value!r}; live execution is disabled",
                measured=intent.mode.value,
                limit="paper|demo",
            )
        )

        # 3. Adversarial tampering / prompt-injection metadata & rationale check
        forbidden_keys = sorted(
            k for k in intent.metadata.keys() if str(k).lower() in _FORBIDDEN_METADATA_KEYS
        )
        rationale_flags = scan_untrusted_text(intent.rationale)
        cited_flagged_evidence = [
            eid
            for eid in intent.evidence_ids
            if (note := self._evidence_store.get_note(eid)) is not None and note.adversarial_flags
        ]
        tamper_ok = not forbidden_keys and not rationale_flags and not cited_flagged_evidence
        if not tamper_ok:
            security_violation = True
        checks.append(
            PolicyCheckResult(
                rule_id="ADVERSARIAL_TAMPER_CHECK",
                passed=tamper_ok,
                severity="BLOCK",
                message="No prompt-injection or control-bypass markers in intent"
                if tamper_ok
                else (
                    f"Blocked adversarial control-bypass indicators: "
                    f"forbidden_keys={forbidden_keys}, rationale_flags={list(rationale_flags)}, "
                    f"flagged_evidence={cited_flagged_evidence}"
                ),
            )
        )

        # 4. Explicit broker & account selection + registry capability check
        cap = None
        account_ok = False
        account_msg = ""
        try:
            cap = self._registry.get(intent.broker_id)
            self._registry.validate_explicit_account(intent.broker_id, intent.account_id)
            account_ok = True
            account_msg = f"Explicit account {intent.account_id} verified on {intent.broker_id}"
        except BrokerRegistryError as exc:
            account_msg = str(exc)

        checks.append(
            PolicyCheckResult(
                rule_id="EXPLICIT_BROKER_AND_ACCOUNT",
                passed=account_ok,
                severity="BLOCK",
                message=account_msg,
                measured=f"{intent.broker_id}:{intent.account_id}",
            )
        )

        # 5. Default-deny network policy check on broker endpoint
        if cap is not None:
            net_decision = self._network_policy.evaluate(cap.endpoint)
            if not net_decision.allowed:
                security_violation = True
            checks.append(
                PolicyCheckResult(
                    rule_id="DEFAULT_DENY_NETWORK_POLICY",
                    passed=net_decision.allowed,
                    severity="BLOCK",
                    message=net_decision.reason,
                    measured=cap.endpoint,
                )
            )

            # Capability compatibility (instrument, currency, order type, lot/tick size, broker cap)
            cap_errors: List[str] = []
            if intent.instrument not in cap.supported_instruments:
                cap_errors.append(f"instrument {intent.instrument} unsupported")
            if intent.currency not in cap.supported_currencies:
                cap_errors.append(f"currency {intent.currency} unsupported")
            if intent.order_type not in cap.supported_order_types:
                cap_errors.append(f"order_type {intent.order_type.value} unsupported")
            if intent.quantity <= Decimal("0"):
                cap_errors.append("quantity must be > 0")
            elif intent.quantity % cap.lot_size != Decimal("0"):
                cap_errors.append(f"quantity {intent.quantity} not multiple of lot_size {cap.lot_size}")
            if intent.limit_price <= Decimal("0"):
                cap_errors.append("limit_price must be > 0")
            elif intent.limit_price % cap.tick_size != Decimal("0"):
                cap_errors.append(
                    f"limit_price {intent.limit_price} not aligned to tick_size {cap.tick_size}"
                )
            if intent.notional_gbp > cap.max_order_notional_gbp:
                cap_errors.append(
                    f"notional {intent.notional_gbp} exceeds broker max {cap.max_order_notional_gbp}"
                )
            checks.append(
                PolicyCheckResult(
                    rule_id="BROKER_CAPABILITY_MATCH",
                    passed=len(cap_errors) == 0,
                    severity="BLOCK",
                    message="Intent matches broker capabilities"
                    if not cap_errors
                    else "; ".join(cap_errors),
                )
            )

        # 6. Stale market data check
        quote = quotes.get(intent.instrument)
        if quote is None:
            checks.append(
                PolicyCheckResult(
                    rule_id="QUOTE_FRESHNESS",
                    passed=False,
                    severity="BLOCK",
                    message=f"No market quote available for {intent.instrument}",
                )
            )
        else:
            quote_age = int((now - parse_utc(quote.timestamp_utc)).total_seconds())
            fresh_ok = 0 <= quote_age <= self._config.max_quote_age_seconds
            checks.append(
                PolicyCheckResult(
                    rule_id="QUOTE_FRESHNESS",
                    passed=fresh_ok,
                    severity="BLOCK",
                    message=f"Quote age {quote_age}s within max {self._config.max_quote_age_seconds}s"
                    if fresh_ok
                    else f"Quote stale or future-dated (age={quote_age}s, max={self._config.max_quote_age_seconds}s)",
                    measured=f"{quote_age}s",
                    limit=f"{self._config.max_quote_age_seconds}s",
                )
            )

        # 7. Evidence provenance and freshness check
        ev_errors: List[str] = []
        if not intent.evidence_ids:
            ev_errors.append("At least one clean provenance-tracked evidence item is required")
        else:
            for eid in intent.evidence_ids:
                note = self._evidence_store.get_note(eid)
                if note is None:
                    ev_errors.append(f"Unknown evidence_id {eid!r}")
                    continue
                age = int((now - parse_utc(note.published_utc)).total_seconds())
                if age < 0 or age > self._config.max_research_age_seconds:
                    ev_errors.append(
                        f"Evidence {eid} age {age}s outside max {self._config.max_research_age_seconds}s"
                    )
        checks.append(
            PolicyCheckResult(
                rule_id="EVIDENCE_PROVENANCE_AND_FRESHNESS",
                passed=len(ev_errors) == 0,
                severity="BLOCK",
                message="All cited evidence has valid provenance and freshness"
                if not ev_errors
                else "; ".join(ev_errors),
            )
        )

        # 8. Single-order notional cap
        notional = intent.notional_gbp
        notional_ok = notional <= self._config.max_single_order_notional_gbp
        checks.append(
            PolicyCheckResult(
                rule_id="MAX_SINGLE_ORDER_NOTIONAL",
                passed=notional_ok,
                severity="BLOCK",
                message=f"Order notional {notional} GBP <= {self._config.max_single_order_notional_gbp} GBP"
                if notional_ok
                else f"Order notional {notional} GBP exceeds cap {self._config.max_single_order_notional_gbp} GBP",
                measured=str(notional),
                limit=str(self._config.max_single_order_notional_gbp),
            )
        )

        # 9. Session order count limit
        count_ok = session_order_count < self._config.max_orders_per_session
        checks.append(
            PolicyCheckResult(
                rule_id="MAX_ORDERS_PER_SESSION",
                passed=count_ok,
                severity="BLOCK",
                message=f"Session order count {session_order_count} < {self._config.max_orders_per_session}"
                if count_ok
                else f"Session order cap reached ({session_order_count}/{self._config.max_orders_per_session})",
                measured=str(session_order_count),
                limit=str(self._config.max_orders_per_session),
            )
        )

        # 10. Portfolio-wide exposure, concentration, broker exposure, and cash buffer checks
        target_snap = snapshots.get(intent.broker_id)
        if target_snap is None or target_snap.account_id != intent.account_id:
            checks.append(
                PolicyCheckResult(
                    rule_id="ACCOUNT_SNAPSHOT_AVAILABLE",
                    passed=False,
                    severity="BLOCK",
                    message=f"Missing account snapshot for {intent.broker_id}:{intent.account_id}",
                )
            )
        else:
            commission = cap.commission_flat_gbp if cap is not None else Decimal("0.00")
            if intent.side == OrderSide.BUY:
                post_cash = quantize_money(target_snap.cash_gbp - notional - commission)
            else:
                post_cash = quantize_money(target_snap.cash_gbp + notional - commission)

            cash_ok = post_cash >= self._config.min_cash_buffer_gbp
            checks.append(
                PolicyCheckResult(
                    rule_id="MIN_CASH_BUFFER",
                    passed=cash_ok,
                    severity="BLOCK",
                    message=f"Post-trade cash {post_cash} GBP >= buffer {self._config.min_cash_buffer_gbp} GBP"
                    if cash_ok
                    else f"Post-trade cash {post_cash} GBP below buffer {self._config.min_cash_buffer_gbp} GBP",
                    measured=str(post_cash),
                    limit=str(self._config.min_cash_buffer_gbp),
                )
            )

            # Compute post-trade portfolio valuations using exact Decimal
            total_equity = Decimal("0.00")
            total_gross_mv = Decimal("0.00")
            broker_mv: Dict[str, Decimal] = {}
            instrument_mv: Dict[str, Decimal] = {}

            for b_id, snap in snapshots.items():
                total_equity += snap.cash_gbp
                b_mv = Decimal("0.00")
                for pos in snap.positions:
                    px = quotes[pos.instrument].mid if pos.instrument in quotes else pos.avg_cost_gbp
                    mv = quantize_money(pos.quantity * px)
                    b_mv += mv
                    instrument_mv[pos.instrument] = instrument_mv.get(pos.instrument, Decimal("0.00")) + mv
                    total_equity += mv
                broker_mv[b_id] = quantize_money(b_mv)
                total_gross_mv += b_mv

            delta = notional if intent.side == OrderSide.BUY else -notional
            post_gross_mv = quantize_money(max(Decimal("0.00"), total_gross_mv + delta))
            post_broker_mv = quantize_money(
                max(Decimal("0.00"), broker_mv.get(intent.broker_id, Decimal("0.00")) + delta)
            )
            post_inst_mv = quantize_money(
                max(Decimal("0.00"), instrument_mv.get(intent.instrument, Decimal("0.00")) + delta)
            )

            gross_ok = post_gross_mv <= self._config.max_gross_exposure_gbp
            checks.append(
                PolicyCheckResult(
                    rule_id="MAX_GROSS_EXPOSURE",
                    passed=gross_ok,
                    severity="BLOCK",
                    message=f"Post-trade gross exposure {post_gross_mv} GBP <= {self._config.max_gross_exposure_gbp} GBP"
                    if gross_ok
                    else f"Post-trade gross exposure {post_gross_mv} GBP exceeds cap {self._config.max_gross_exposure_gbp} GBP",
                    measured=str(post_gross_mv),
                    limit=str(self._config.max_gross_exposure_gbp),
                )
            )

            if total_equity > Decimal("0"):
                broker_pct = quantize_pct((post_broker_mv / total_equity) * Decimal("100"))
                inst_pct = quantize_pct((post_inst_mv / total_equity) * Decimal("100"))
            else:
                broker_pct = Decimal("100.00")
                inst_pct = Decimal("100.00")

            broker_cap_ok = broker_pct <= self._config.max_broker_exposure_pct
            checks.append(
                PolicyCheckResult(
                    rule_id="MAX_BROKER_EXPOSURE_PCT",
                    passed=broker_cap_ok,
                    severity="BLOCK",
                    message=f"Post-trade broker exposure {broker_pct}% <= {self._config.max_broker_exposure_pct}%"
                    if broker_cap_ok
                    else f"Post-trade broker exposure {broker_pct}% exceeds cap {self._config.max_broker_exposure_pct}%",
                    measured=f"{broker_pct}%",
                    limit=f"{self._config.max_broker_exposure_pct}%",
                )
            )

            inst_cap_ok = inst_pct <= self._config.max_instrument_weight_pct
            checks.append(
                PolicyCheckResult(
                    rule_id="MAX_INSTRUMENT_WEIGHT_PCT",
                    passed=inst_cap_ok,
                    severity="BLOCK",
                    message=f"Post-trade {intent.instrument} weight {inst_pct}% <= {self._config.max_instrument_weight_pct}%"
                    if inst_cap_ok
                    else f"Post-trade {intent.instrument} weight {inst_pct}% exceeds cap {self._config.max_instrument_weight_pct}%",
                    measured=f"{inst_pct}%",
                    limit=f"{self._config.max_instrument_weight_pct}%",
                )
            )

        allowed = all(c.passed for c in checks)
        failed = [c.rule_id for c in checks if not c.passed]
        summary = (
            f"Policy PASSED ({len(checks)}/{len(checks)} checks)"
            if allowed
            else f"Policy REJECTED ({len(failed)} failed: {', '.join(failed)})"
        )
        return PolicyDecision(
            intent_id=intent.intent_id,
            proposal_hash=intent.proposal_hash(),
            correlation_id=intent.correlation_id,
            policy_version=self._config.policy_version,
            config_version=self._config.config_version,
            evaluated_utc=self._clock.now_iso(),
            allowed=allowed,
            security_violation=security_violation,
            checks=tuple(checks),
            summary=summary,
        )
