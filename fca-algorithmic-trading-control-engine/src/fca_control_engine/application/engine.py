from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import threading
from typing import Any, Dict, List, Optional, Tuple
import uuid

from fca_control_engine.domain.controls import evaluate_stateless_checks
from fca_control_engine.domain.governance import ControlMatrix, PolicyRegistry, StrategyRegistry
from fca_control_engine.domain.models import (
    AlertEvent,
    AlertSeverity,
    CheckResult,
    ControlDecision,
    DecisionStatus,
    EngineMode,
    ExecutionResult,
    ExecutionStatus,
    ExposureReservation,
    HaltRecord,
    OrderIntent,
    PolicyVersion,
    ReservationStatus,
    RestartAuthorisation,
    StrategyStatus,
    format_utc,
    serialize_value,
    utc_now,
)
from fca_control_engine.domain.state_machine import ControlStateMachine
from fca_control_engine.ports.interfaces import (
    AlertDispatcher,
    AuditSink,
    ExecutionSimulator,
    MarketDataProvider,
    MarketDataUnavailableError,
    RiskStore,
    RiskStoreUnavailableError,
    TelemetryTracer,
)


class ControlEngine:
    """Deterministic FCA-oriented pre-trade control engine orchestrator."""

    def __init__(
        self,
        policy_registry: PolicyRegistry,
        strategy_registry: StrategyRegistry,
        control_matrix: ControlMatrix,
        risk_store: RiskStore,
        market_data: MarketDataProvider,
        audit_sink: AuditSink,
        alert_dispatcher: AlertDispatcher,
        tracer: TelemetryTracer,
        execution_simulator: ExecutionSimulator,
        state_machine: Optional[ControlStateMachine] = None,
    ) -> None:
        self.policy_registry = policy_registry
        self.strategy_registry = strategy_registry
        self.control_matrix = control_matrix
        self.risk_store = risk_store
        self.market_data = market_data
        self.audit_sink = audit_sink
        self.alert_dispatcher = alert_dispatcher
        self.tracer = tracer
        self.execution_simulator = execution_simulator
        self.state_machine = state_machine or ControlStateMachine()
        self._state_lock = threading.RLock()
        self._restore_operational_state()

    def _restore_operational_state(self) -> None:
        try:
            mode, global_halt, strategy_halts, degraded_reason = self.risk_store.load_operational_state()
            self.state_machine.restore_state(mode, global_halt, strategy_halts, degraded_reason)
        except RiskStoreUnavailableError as exc:
            self.state_machine.enter_degraded_fail_closed(str(exc), utc_now())

    def _emit_alert(
        self,
        timestamp_utc: datetime,
        severity: AlertSeverity,
        control_id: str,
        code: str,
        message: str,
        correlation_id: str,
        strategy_id: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> AlertEvent:
        alert = AlertEvent(
            alert_id=f"ALT-{uuid.uuid4().hex[:10].upper()}",
            timestamp_utc=timestamp_utc,
            severity=severity,
            control_id=control_id,
            code=code,
            message=message,
            correlation_id=correlation_id,
            strategy_id=strategy_id,
            metadata=metadata or {},
        )
        self.alert_dispatcher.emit(alert)
        return alert

    def _record_decision(self, intent: OrderIntent, decision: ControlDecision) -> ControlDecision:
        self.audit_sink.append(
            timestamp_utc=decision.decided_utc,
            event_type="ORDER_DECISION",
            correlation_id=decision.correlation_id,
            policy_version=decision.policy_version,
            actor=f"strategy:{intent.strategy_id}",
            payload={
                "intent": serialize_value(intent),
                "decision": serialize_value(decision),
            },
        )
        return decision

    def submit_intent(self, intent: OrderIntent, now_utc: Optional[datetime] = None) -> ControlDecision:
        """Evaluate all pre-trade controls, atomically reserve exposure, and dispatch to offline simulator."""
        eval_utc = now_utc or intent.timestamp_utc
        policy: PolicyVersion = self.policy_registry.active_policy
        strategy_record = self.strategy_registry.get(intent.strategy_id)
        strategy_version = strategy_record.strategy_version if strategy_record else None

        with self.tracer.span(
            "control_engine.submit_intent",
            {
                "intent_id": intent.intent_id,
                "correlation_id": intent.correlation_id,
                "strategy_id": intent.strategy_id,
                "instrument": intent.instrument,
                "policy_version": policy.policy_version,
            },
        ) as span_attrs:
            checks: List[CheckResult] = []

            # 1. Operational state gate (kill switch / degraded fail-closed)
            with self._state_lock:
                gate_check = self.state_machine.evaluate_operational_gate(
                    strategy_id=intent.strategy_id,
                    risk_reducing=intent.risk_reducing,
                )
                current_mode = self.state_machine.mode
            checks.append(gate_check)
            if not gate_check.passed:
                self._emit_alert(
                    timestamp_utc=eval_utc,
                    severity=AlertSeverity.HIGH,
                    control_id=gate_check.control_id,
                    code=gate_check.code,
                    message=f"Blocked intent {intent.intent_id}: {gate_check.message}",
                    correlation_id=intent.correlation_id,
                    strategy_id=intent.strategy_id,
                )
                span_attrs["decision_status"] = DecisionStatus.BLOCKED_FAIL_CLOSED.value
                decision = ControlDecision(
                    intent_id=intent.intent_id,
                    idempotency_key=intent.idempotency_key,
                    correlation_id=intent.correlation_id,
                    policy_version=policy.policy_version,
                    policy_checksum=policy.checksum_sha256,
                    strategy_id=intent.strategy_id,
                    strategy_version=strategy_version,
                    status=DecisionStatus.BLOCKED_FAIL_CLOSED,
                    notional_gbp=None,
                    reservation_id=None,
                    execution_result=None,
                    checks=tuple(checks),
                    decided_utc=eval_utc,
                    engine_mode=current_mode,
                )
                return self._record_decision(intent, decision)

            # 2. Idempotency & ambiguous-retry reconciliation guard
            try:
                existing = self.risk_store.get_reservation_by_idempotency_key(intent.idempotency_key)
            except RiskStoreUnavailableError as exc:
                return self._handle_risk_store_outage(intent, policy, strategy_version, checks, eval_utc, exc, span_attrs)

            if existing is not None:
                if existing.status == ReservationStatus.AMBIGUOUS_PENDING_RECONCILIATION:
                    checks.append(
                        CheckResult(
                            control_id="FCA-AUD-01",
                            check_name="reconciliation_guard",
                            passed=False,
                            code="AMBIGUOUS_RETRY_BLOCKED_PENDING_RECONCILIATION",
                            message=(
                                f"Prior reservation {existing.reservation_id} for idempotency_key "
                                f"{intent.idempotency_key!r} is AMBIGUOUS_PENDING_RECONCILIATION; "
                                "explicit reconciliation is required before any retry."
                            ),
                            details={"reservation_id": existing.reservation_id},
                        )
                    )
                    self._emit_alert(
                        timestamp_utc=eval_utc,
                        severity=AlertSeverity.HIGH,
                        control_id="FCA-AUD-01",
                        code="AMBIGUOUS_RETRY_BLOCKED",
                        message=f"Blocked retry for ambiguous reservation {existing.reservation_id}.",
                        correlation_id=intent.correlation_id,
                        strategy_id=intent.strategy_id,
                    )
                    span_attrs["decision_status"] = DecisionStatus.RECONCILIATION_REQUIRED.value
                    decision = ControlDecision(
                        intent_id=intent.intent_id,
                        idempotency_key=intent.idempotency_key,
                        correlation_id=intent.correlation_id,
                        policy_version=policy.policy_version,
                        policy_checksum=policy.checksum_sha256,
                        strategy_id=intent.strategy_id,
                        strategy_version=strategy_version,
                        status=DecisionStatus.RECONCILIATION_REQUIRED,
                        notional_gbp=existing.notional_gbp,
                        reservation_id=existing.reservation_id,
                        execution_result=None,
                        checks=tuple(checks),
                        decided_utc=eval_utc,
                        engine_mode=current_mode,
                    )
                    return self._record_decision(intent, decision)

                checks.append(
                    CheckResult(
                        control_id="FCA-AUD-01",
                        check_name="idempotency_guard",
                        passed=False,
                        code="DUPLICATE_IDEMPOTENCY_KEY",
                        message=(
                            f"Duplicate idempotency_key {intent.idempotency_key!r} already processed "
                            f"(reservation={existing.reservation_id}, status={existing.status.value})."
                        ),
                        details={"reservation_id": existing.reservation_id, "prior_status": existing.status.value},
                    )
                )
                span_attrs["decision_status"] = DecisionStatus.REJECTED.value
                decision = ControlDecision(
                    intent_id=intent.intent_id,
                    idempotency_key=intent.idempotency_key,
                    correlation_id=intent.correlation_id,
                    policy_version=policy.policy_version,
                    policy_checksum=policy.checksum_sha256,
                    strategy_id=intent.strategy_id,
                    strategy_version=strategy_version,
                    status=DecisionStatus.REJECTED,
                    notional_gbp=existing.notional_gbp,
                    reservation_id=existing.reservation_id,
                    execution_result=None,
                    checks=tuple(checks),
                    decided_utc=eval_utc,
                    engine_mode=current_mode,
                )
                return self._record_decision(intent, decision)

            # 3. Market data retrieval (fail closed on outage)
            try:
                quote = self.market_data.get_quote(intent.instrument)
            except MarketDataUnavailableError as exc:
                checks.append(
                    CheckResult(
                        control_id="FCA-REL-01",
                        check_name="market_data_availability",
                        passed=False,
                        code="MARKET_DATA_FEED_UNAVAILABLE",
                        message=f"Market data provider unavailable: {exc}",
                    )
                )
                self._emit_alert(
                    timestamp_utc=eval_utc,
                    severity=AlertSeverity.CRITICAL,
                    control_id="FCA-REL-01",
                    code="MARKET_DATA_FEED_UNAVAILABLE",
                    message=f"Market data feed unavailable for {intent.instrument}; blocking intent {intent.intent_id}.",
                    correlation_id=intent.correlation_id,
                    strategy_id=intent.strategy_id,
                )
                span_attrs["decision_status"] = DecisionStatus.BLOCKED_FAIL_CLOSED.value
                decision = ControlDecision(
                    intent_id=intent.intent_id,
                    idempotency_key=intent.idempotency_key,
                    correlation_id=intent.correlation_id,
                    policy_version=policy.policy_version,
                    policy_checksum=policy.checksum_sha256,
                    strategy_id=intent.strategy_id,
                    strategy_version=strategy_version,
                    status=DecisionStatus.BLOCKED_FAIL_CLOSED,
                    notional_gbp=None,
                    reservation_id=None,
                    execution_result=None,
                    checks=tuple(checks),
                    decided_utc=eval_utc,
                    engine_mode=current_mode,
                )
                return self._record_decision(intent, decision)

            # 4. Pure deterministic pre-trade checks
            stateless_checks, notional_gbp = evaluate_stateless_checks(
                intent=intent,
                strategy_record=strategy_record,
                quote=quote,
                policy=policy,
                now_utc=eval_utc,
            )
            checks.extend(stateless_checks)

            stateless_failed = [c for c in stateless_checks if not c.passed]
            if stateless_failed:
                # Record message attempt for approved strategies so rejected bursts still trip message-rate controls
                if strategy_record is not None and strategy_record.status == StrategyStatus.APPROVED:
                    if hasattr(self.risk_store, "record_message_attempt"):
                        try:
                            rate_check = self.risk_store.record_message_attempt(
                                strategy_id=intent.strategy_id,
                                correlation_id=intent.correlation_id,
                                policy=policy,
                                now_utc=eval_utc,
                            )
                            checks.append(rate_check)
                            if not rate_check.passed:
                                self._emit_alert(
                                    timestamp_utc=eval_utc,
                                    severity=AlertSeverity.HIGH,
                                    control_id="FCA-PTC-04",
                                    code=rate_check.code,
                                    message=rate_check.message,
                                    correlation_id=intent.correlation_id,
                                    strategy_id=intent.strategy_id,
                                )
                        except RiskStoreUnavailableError as exc:
                            return self._handle_risk_store_outage(
                                intent, policy, strategy_version, checks, eval_utc, exc, span_attrs
                            )

                only_freshness_fail = any(c.control_id == "FCA-REL-01" and not c.passed for c in stateless_failed)
                if only_freshness_fail and not intent.risk_reducing:
                    status = DecisionStatus.BLOCKED_FAIL_CLOSED
                    self._emit_alert(
                        timestamp_utc=eval_utc,
                        severity=AlertSeverity.HIGH,
                        control_id="FCA-REL-01",
                        code="STALE_OR_MISSING_MARKET_DATA",
                        message=f"Blocked risk-increasing intent {intent.intent_id} due to stale/missing quote for {intent.instrument}.",
                        correlation_id=intent.correlation_id,
                        strategy_id=intent.strategy_id,
                    )
                else:
                    status = DecisionStatus.REJECTED

                span_attrs["decision_status"] = status.value
                decision = ControlDecision(
                    intent_id=intent.intent_id,
                    idempotency_key=intent.idempotency_key,
                    correlation_id=intent.correlation_id,
                    policy_version=policy.policy_version,
                    policy_checksum=policy.checksum_sha256,
                    strategy_id=intent.strategy_id,
                    strategy_version=strategy_version,
                    status=status,
                    notional_gbp=notional_gbp,
                    reservation_id=None,
                    execution_result=None,
                    checks=tuple(checks),
                    decided_utc=eval_utc,
                    engine_mode=current_mode,
                    reference_quote_utc=quote.timestamp_utc if quote else None,
                    reference_mid_price=quote.mid if quote else None,
                )
                return self._record_decision(intent, decision)

            # 5. Atomic stateful rate-limit + aggregate exposure cap reservation
            assert notional_gbp is not None
            try:
                reserved_ok, store_checks, reservation = self.risk_store.atomic_check_and_reserve(
                    intent=intent,
                    notional_gbp=notional_gbp,
                    policy=policy,
                    now_utc=eval_utc,
                )
            except RiskStoreUnavailableError as exc:
                return self._handle_risk_store_outage(intent, policy, strategy_version, checks, eval_utc, exc, span_attrs)

            checks.extend(store_checks)
            if not reserved_ok or reservation is None:
                for failed in store_checks:
                    if not failed.passed:
                        self._emit_alert(
                            timestamp_utc=eval_utc,
                            severity=AlertSeverity.HIGH,
                            control_id=failed.control_id,
                            code=failed.code,
                            message=failed.message,
                            correlation_id=intent.correlation_id,
                            strategy_id=intent.strategy_id,
                        )
                span_attrs["decision_status"] = DecisionStatus.REJECTED.value
                decision = ControlDecision(
                    intent_id=intent.intent_id,
                    idempotency_key=intent.idempotency_key,
                    correlation_id=intent.correlation_id,
                    policy_version=policy.policy_version,
                    policy_checksum=policy.checksum_sha256,
                    strategy_id=intent.strategy_id,
                    strategy_version=strategy_version,
                    status=DecisionStatus.REJECTED,
                    notional_gbp=notional_gbp,
                    reservation_id=None,
                    execution_result=None,
                    checks=tuple(checks),
                    decided_utc=eval_utc,
                    engine_mode=current_mode,
                    reference_quote_utc=quote.timestamp_utc if quote else None,
                    reference_mid_price=quote.mid if quote else None,
                )
                return self._record_decision(intent, decision)

            # 6. Dispatch to offline simulated venue and finalize/release/mark-ambiguous
            exec_result: ExecutionResult = self.execution_simulator.submit_order(intent, reservation)
            try:
                if exec_result.status == ExecutionStatus.FILLED:
                    self.risk_store.finalize_reservation(
                        reservation_id=reservation.reservation_id,
                        new_status=ReservationStatus.COMMITTED,
                        updated_utc=eval_utc,
                        committed_notional_gbp=exec_result.filled_notional_gbp,
                        venue_order_id=exec_result.venue_order_id,
                        notes=exec_result.message,
                    )
                    final_status = DecisionStatus.APPROVED
                elif exec_result.status == ExecutionStatus.PARTIALLY_FILLED:
                    self.risk_store.finalize_reservation(
                        reservation_id=reservation.reservation_id,
                        new_status=ReservationStatus.COMMITTED,
                        updated_utc=eval_utc,
                        committed_notional_gbp=exec_result.filled_notional_gbp,
                        venue_order_id=exec_result.venue_order_id,
                        notes=exec_result.message,
                    )
                    final_status = DecisionStatus.APPROVED
                elif exec_result.status == ExecutionStatus.REJECTED:
                    self.risk_store.finalize_reservation(
                        reservation_id=reservation.reservation_id,
                        new_status=ReservationStatus.RELEASED,
                        updated_utc=eval_utc,
                        committed_notional_gbp=Decimal("0.00"),
                        venue_order_id=exec_result.venue_order_id,
                        notes=exec_result.message,
                    )
                    final_status = DecisionStatus.REJECTED
                else:
                    self.risk_store.finalize_reservation(
                        reservation_id=reservation.reservation_id,
                        new_status=ReservationStatus.AMBIGUOUS_PENDING_RECONCILIATION,
                        updated_utc=eval_utc,
                        venue_order_id=exec_result.venue_order_id,
                        notes=exec_result.message,
                    )
                    self._emit_alert(
                        timestamp_utc=eval_utc,
                        severity=AlertSeverity.HIGH,
                        control_id="FCA-AUD-01",
                        code="AMBIGUOUS_EXECUTION_OUTCOME",
                        message=(
                            f"Reservation {reservation.reservation_id} marked AMBIGUOUS_PENDING_RECONCILIATION "
                            "after simulated execution timeout; exposure held until reconciled."
                        ),
                        correlation_id=intent.correlation_id,
                        strategy_id=intent.strategy_id,
                        metadata={"reservation_id": reservation.reservation_id},
                    )
                    final_status = DecisionStatus.RECONCILIATION_REQUIRED
            except RiskStoreUnavailableError as exc:
                return self._handle_risk_store_outage(intent, policy, strategy_version, checks, eval_utc, exc, span_attrs)

            span_attrs["decision_status"] = final_status.value
            span_attrs["reservation_id"] = reservation.reservation_id
            decision = ControlDecision(
                intent_id=intent.intent_id,
                idempotency_key=intent.idempotency_key,
                correlation_id=intent.correlation_id,
                policy_version=policy.policy_version,
                policy_checksum=policy.checksum_sha256,
                strategy_id=intent.strategy_id,
                strategy_version=strategy_version,
                status=final_status,
                notional_gbp=notional_gbp,
                reservation_id=reservation.reservation_id,
                execution_result=exec_result,
                checks=tuple(checks),
                decided_utc=eval_utc,
                engine_mode=current_mode,
                reference_quote_utc=quote.timestamp_utc if quote else None,
                reference_mid_price=quote.mid if quote else None,
            )
            return self._record_decision(intent, decision)

    def _handle_risk_store_outage(
        self,
        intent: OrderIntent,
        policy: PolicyVersion,
        strategy_version: Optional[str],
        checks: List[CheckResult],
        eval_utc: datetime,
        exc: RiskStoreUnavailableError,
        span_attrs: Dict[str, Any],
    ) -> ControlDecision:
        with self._state_lock:
            self.state_machine.enter_degraded_fail_closed(str(exc), eval_utc)
            degraded_mode = self.state_machine.mode
        checks.append(
            CheckResult(
                control_id="FCA-REL-01",
                check_name="risk_store_availability",
                passed=False,
                code="RISK_STORE_UNAVAILABLE_FAIL_CLOSED",
                message=f"Risk store unavailable ({exc}); engine transitioned to DEGRADED_FAIL_CLOSED.",
            )
        )
        self._emit_alert(
            timestamp_utc=eval_utc,
            severity=AlertSeverity.CRITICAL,
            control_id="FCA-REL-01",
            code="RISK_STORE_UNAVAILABLE_FAIL_CLOSED",
            message=f"Risk store failure detected during intent {intent.intent_id}; failing closed.",
            correlation_id=intent.correlation_id,
            strategy_id=intent.strategy_id,
        )
        span_attrs["decision_status"] = DecisionStatus.BLOCKED_FAIL_CLOSED.value
        decision = ControlDecision(
            intent_id=intent.intent_id,
            idempotency_key=intent.idempotency_key,
            correlation_id=intent.correlation_id,
            policy_version=policy.policy_version,
            policy_checksum=policy.checksum_sha256,
            strategy_id=intent.strategy_id,
            strategy_version=strategy_version,
            status=DecisionStatus.BLOCKED_FAIL_CLOSED,
            notional_gbp=None,
            reservation_id=None,
            execution_result=None,
            checks=tuple(checks),
            decided_utc=eval_utc,
            engine_mode=degraded_mode,
        )
        return self._record_decision(intent, decision)

    def halt_strategy(
        self,
        strategy_id: str,
        actor: str,
        reason: str,
        incident_ticket: str,
        correlation_id: str,
        timestamp_utc: Optional[datetime] = None,
    ) -> HaltRecord:
        ts = timestamp_utc or utc_now()
        policy = self.policy_registry.active_policy
        with self._state_lock:
            record = self.state_machine.trigger_strategy_halt(
                strategy_id=strategy_id,
                actor=actor,
                reason=reason,
                incident_ticket=incident_ticket,
                correlation_id=correlation_id,
                timestamp_utc=ts,
            )
            self._persist_state_best_effort()
        self._emit_alert(
            timestamp_utc=ts,
            severity=AlertSeverity.CRITICAL,
            control_id="FCA-REL-02",
            code="STRATEGY_HALT_ACTIVATED",
            message=f"Kill switch activated for strategy {strategy_id!r} by {actor} (ticket={incident_ticket}): {reason}",
            correlation_id=correlation_id,
            strategy_id=strategy_id,
            metadata={"incident_ticket": incident_ticket, "actor": actor},
        )
        self.audit_sink.append(
            timestamp_utc=ts,
            event_type="STRATEGY_HALT",
            correlation_id=correlation_id,
            policy_version=policy.policy_version,
            actor=actor,
            payload=serialize_value(record),
        )
        return record

    def halt_global(
        self,
        actor: str,
        reason: str,
        incident_ticket: str,
        correlation_id: str,
        timestamp_utc: Optional[datetime] = None,
    ) -> HaltRecord:
        ts = timestamp_utc or utc_now()
        policy = self.policy_registry.active_policy
        with self._state_lock:
            record = self.state_machine.trigger_global_halt(
                actor=actor,
                reason=reason,
                incident_ticket=incident_ticket,
                correlation_id=correlation_id,
                timestamp_utc=ts,
            )
            self._persist_state_best_effort()
        self._emit_alert(
            timestamp_utc=ts,
            severity=AlertSeverity.CRITICAL,
            control_id="FCA-REL-02",
            code="GLOBAL_KILL_SWITCH_ACTIVATED",
            message=f"GLOBAL kill switch activated by {actor} (ticket={incident_ticket}): {reason}",
            correlation_id=correlation_id,
            metadata={"incident_ticket": incident_ticket, "actor": actor},
        )
        self.audit_sink.append(
            timestamp_utc=ts,
            event_type="GLOBAL_HALT",
            correlation_id=correlation_id,
            policy_version=policy.policy_version,
            actor=actor,
            payload=serialize_value(record),
        )
        return record

    def request_restart(self, auth: RestartAuthorisation) -> Tuple[bool, str]:
        policy = self.policy_registry.active_policy
        if not self.risk_store.check_health():
            msg = "RESTART_BLOCKED_RISK_STORE_UNHEALTHY: risk store health check failed."
            self._emit_alert(
                timestamp_utc=auth.requested_utc,
                severity=AlertSeverity.HIGH,
                control_id="FCA-REL-02",
                code="RESTART_DENIED",
                message=msg,
                correlation_id=auth.correlation_id,
                strategy_id=auth.strategy_id,
            )
            self.audit_sink.append(
                timestamp_utc=auth.requested_utc,
                event_type="RESTART_DENIED",
                correlation_id=auth.correlation_id,
                policy_version=policy.policy_version,
                actor=auth.requested_by,
                payload={"authorisation": serialize_value(auth), "reason": msg},
            )
            return False, msg

        try:
            open_ambiguous = self.risk_store.count_ambiguous_reservations()
        except RiskStoreUnavailableError as exc:
            msg = f"RESTART_BLOCKED_RISK_STORE_UNAVAILABLE: {exc}"
            self.audit_sink.append(
                timestamp_utc=auth.requested_utc,
                event_type="RESTART_DENIED",
                correlation_id=auth.correlation_id,
                policy_version=policy.policy_version,
                actor=auth.requested_by,
                payload={"authorisation": serialize_value(auth), "reason": msg},
            )
            return False, msg

        with self._state_lock:
            accepted, message = self.state_machine.validate_and_apply_restart(
                auth=auth,
                open_ambiguous_count=open_ambiguous,
            )
            if accepted:
                self._persist_state_best_effort()

        if accepted:
            self._emit_alert(
                timestamp_utc=auth.requested_utc,
                severity=AlertSeverity.INFO,
                control_id="FCA-REL-02",
                code="CONTROLLED_RESTART_AUTHORISED",
                message=message,
                correlation_id=auth.correlation_id,
                strategy_id=auth.strategy_id,
                metadata={
                    "requested_by": auth.requested_by,
                    "approved_by": auth.approved_by,
                    "incident_ticket": auth.incident_ticket,
                },
            )
            self.audit_sink.append(
                timestamp_utc=auth.requested_utc,
                event_type="RESTART_AUTHORISED",
                correlation_id=auth.correlation_id,
                policy_version=policy.policy_version,
                actor=f"{auth.requested_by} (approved_by={auth.approved_by})",
                payload={"authorisation": serialize_value(auth), "outcome": message},
            )
        else:
            self._emit_alert(
                timestamp_utc=auth.requested_utc,
                severity=AlertSeverity.HIGH,
                control_id="FCA-REL-02",
                code="UNAUTHORISED_OR_INVALID_RESTART",
                message=message,
                correlation_id=auth.correlation_id,
                strategy_id=auth.strategy_id,
                metadata={"requested_by": auth.requested_by, "approved_by": auth.approved_by},
            )
            self.audit_sink.append(
                timestamp_utc=auth.requested_utc,
                event_type="RESTART_DENIED",
                correlation_id=auth.correlation_id,
                policy_version=policy.policy_version,
                actor=auth.requested_by,
                payload={"authorisation": serialize_value(auth), "reason": message},
            )
        return accepted, message

    def reconcile_reservation(
        self,
        reservation_id: str,
        final_status: ReservationStatus,
        actor: str,
        notes: str,
        correlation_id: str,
        reconciled_notional_gbp: Optional[Decimal] = None,
        timestamp_utc: Optional[datetime] = None,
    ) -> ExposureReservation:
        if final_status not in (ReservationStatus.COMMITTED, ReservationStatus.RELEASED):
            raise ValueError("Reconciliation final_status must be COMMITTED or RELEASED")
        ts = timestamp_utc or utc_now()
        policy = self.policy_registry.active_policy
        final_notional = (
            Decimal("0.00")
            if final_status == ReservationStatus.RELEASED
            else reconciled_notional_gbp
        )
        updated = self.risk_store.finalize_reservation(
            reservation_id=reservation_id,
            new_status=final_status,
            updated_utc=ts,
            committed_notional_gbp=final_notional,
            notes=f"Reconciled by {actor}: {notes}",
        )
        self.audit_sink.append(
            timestamp_utc=ts,
            event_type="RESERVATION_RECONCILED",
            correlation_id=correlation_id,
            policy_version=policy.policy_version,
            actor=actor,
            payload={
                "reservation_id": reservation_id,
                "final_status": final_status.value,
                "notional_gbp": str(updated.notional_gbp),
                "notes": notes,
            },
        )
        self._emit_alert(
            timestamp_utc=ts,
            severity=AlertSeverity.INFO,
            control_id="FCA-AUD-01",
            code="RESERVATION_RECONCILED",
            message=f"Reservation {reservation_id} reconciled to {final_status.value} by {actor}.",
            correlation_id=correlation_id,
            strategy_id=updated.strategy_id,
        )
        return updated

    def switch_policy(
        self,
        policy_version: str,
        actor: str,
        correlation_id: str,
        timestamp_utc: Optional[datetime] = None,
    ) -> PolicyVersion:
        ts = timestamp_utc or utc_now()
        previous = self.policy_registry.active_policy
        activated = self.policy_registry.activate(policy_version)
        self.audit_sink.append(
            timestamp_utc=ts,
            event_type="POLICY_ACTIVATED",
            correlation_id=correlation_id,
            policy_version=activated.policy_version,
            actor=actor,
            payload={
                "previous_policy_version": previous.policy_version,
                "new_policy_version": activated.policy_version,
                "checksum_sha256": activated.checksum_sha256,
                "change_approval": serialize_value(activated.change_approval),
            },
        )
        return activated

    def _persist_state_best_effort(self) -> None:
        try:
            self.risk_store.save_operational_state(
                mode=self.state_machine.mode,
                global_halt=self.state_machine.global_halt,
                strategy_halts=self.state_machine.strategy_halts,
                degraded_reason=self.state_machine.degraded_reason,
            )
        except RiskStoreUnavailableError:
            pass

    def status_snapshot(self) -> Dict[str, Any]:
        policy = self.policy_registry.active_policy
        store_healthy = self.risk_store.check_health()
        exposure = self.risk_store.get_exposure_summary() if store_healthy else {"unavailable": True}
        return {
            "active_policy_version": policy.policy_version,
            "active_policy_checksum": policy.checksum_sha256,
            "risk_store_healthy": store_healthy,
            "state_machine": self.state_machine.snapshot(),
            "exposure": exposure,
            "audit_event_count": len(self.audit_sink.list_events()),
            "alert_count": len(self.alert_dispatcher.list_alerts()),
        }
