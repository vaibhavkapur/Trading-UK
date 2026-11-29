from __future__ import annotations

from datetime import datetime
from typing import Dict, FrozenSet, Optional, Tuple

from fca_control_engine.domain.models import (
    CheckResult,
    EngineMode,
    HaltRecord,
    RestartAuthorisation,
    format_utc,
)

DEFAULT_AUTHORISED_OPERATORS: FrozenSet[str] = frozenset(
    {
        "risk.ops@demo.local",
        "head.ops@demo.local",
        "head.risk@demo.local",
        "risk.officer@demo.local",
        "sre.oncall@demo.local",
    }
)

DEFAULT_AUTHORISED_APPROVERS: FrozenSet[str] = frozenset(
    {
        "head.risk@demo.local",
        "risk.officer@demo.local",
        "head.ops@demo.local",
        "governance.committee@demo.local",
    }
)


class ControlStateMachine:
    """Fail-closed operational state machine governing global and per-strategy kill switches."""

    def __init__(
        self,
        authorised_operators: FrozenSet[str] = DEFAULT_AUTHORISED_OPERATORS,
        authorised_approvers: FrozenSet[str] = DEFAULT_AUTHORISED_APPROVERS,
    ) -> None:
        self._mode: EngineMode = EngineMode.RUNNING
        self._global_halt: Optional[HaltRecord] = None
        self._strategy_halts: Dict[str, HaltRecord] = {}
        self._degraded_reason: Optional[str] = None
        self._degraded_since: Optional[datetime] = None
        self.authorised_operators = authorised_operators
        self.authorised_approvers = authorised_approvers

    @property
    def mode(self) -> EngineMode:
        return self._mode

    @property
    def global_halt(self) -> Optional[HaltRecord]:
        return self._global_halt

    @property
    def strategy_halts(self) -> Dict[str, HaltRecord]:
        return dict(self._strategy_halts)

    @property
    def degraded_reason(self) -> Optional[str]:
        return self._degraded_reason

    def restore_state(
        self,
        mode: EngineMode,
        global_halt: Optional[HaltRecord],
        strategy_halts: Dict[str, HaltRecord],
        degraded_reason: Optional[str] = None,
    ) -> None:
        self._mode = mode
        self._global_halt = global_halt
        self._strategy_halts = dict(strategy_halts)
        self._degraded_reason = degraded_reason

    def evaluate_operational_gate(self, strategy_id: str, risk_reducing: bool = False) -> CheckResult:
        """Fail closed for all risk-increasing intents whenever halted or degraded."""
        if self._mode == EngineMode.GLOBAL_HALTED:
            return CheckResult(
                control_id="FCA-REL-02",
                check_name="operational_state_gate",
                passed=False,
                code="GLOBAL_KILL_SWITCH_ACTIVE",
                message=(
                    f"Global kill switch is ACTIVE (ticket={self._global_halt.incident_ticket if self._global_halt else 'N/A'}); "
                    "all new simulated submissions are blocked."
                ),
                details={
                    "engine_mode": self._mode.value,
                    "reason": self._global_halt.reason if self._global_halt else "",
                },
            )
        if self._mode == EngineMode.DEGRADED_FAIL_CLOSED and not risk_reducing:
            return CheckResult(
                control_id="FCA-REL-01",
                check_name="operational_state_gate",
                passed=False,
                code="ENGINE_DEGRADED_FAIL_CLOSED",
                message=f"Control engine is in DEGRADED_FAIL_CLOSED mode: {self._degraded_reason}",
                details={"engine_mode": self._mode.value, "reason": self._degraded_reason or ""},
            )
        if strategy_id in self._strategy_halts:
            halt = self._strategy_halts[strategy_id]
            return CheckResult(
                control_id="FCA-REL-02",
                check_name="operational_state_gate",
                passed=False,
                code="STRATEGY_KILL_SWITCH_ACTIVE",
                message=(
                    f"Strategy {strategy_id!r} is HALTED (ticket={halt.incident_ticket}): {halt.reason}"
                ),
                details={
                    "strategy_id": strategy_id,
                    "incident_ticket": halt.incident_ticket,
                    "halted_utc": format_utc(halt.halted_utc),
                },
            )
        return CheckResult(
            control_id="FCA-REL-02",
            check_name="operational_state_gate",
            passed=True,
            code="OK",
            message="Operational state permits evaluation.",
            details={"engine_mode": self._mode.value},
        )

    def trigger_global_halt(
        self,
        actor: str,
        reason: str,
        incident_ticket: str,
        correlation_id: str,
        timestamp_utc: datetime,
    ) -> HaltRecord:
        record = HaltRecord(
            scope="GLOBAL",
            actor=actor,
            reason=reason,
            incident_ticket=incident_ticket,
            correlation_id=correlation_id,
            halted_utc=timestamp_utc,
        )
        self._mode = EngineMode.GLOBAL_HALTED
        self._global_halt = record
        return record

    def trigger_strategy_halt(
        self,
        strategy_id: str,
        actor: str,
        reason: str,
        incident_ticket: str,
        correlation_id: str,
        timestamp_utc: datetime,
    ) -> HaltRecord:
        record = HaltRecord(
            scope=strategy_id,
            actor=actor,
            reason=reason,
            incident_ticket=incident_ticket,
            correlation_id=correlation_id,
            halted_utc=timestamp_utc,
        )
        self._strategy_halts[strategy_id] = record
        return record

    def enter_degraded_fail_closed(self, reason: str, timestamp_utc: datetime) -> None:
        if self._mode != EngineMode.GLOBAL_HALTED:
            self._mode = EngineMode.DEGRADED_FAIL_CLOSED
        self._degraded_reason = reason
        self._degraded_since = timestamp_utc

    def validate_and_apply_restart(
        self,
        auth: RestartAuthorisation,
        open_ambiguous_count: int,
    ) -> Tuple[bool, str]:
        """Enforce dual-control, authorised roles, incident ticket, and zero unreconciled intents."""
        if not auth.requested_by.strip() or not auth.approved_by.strip():
            return False, "RESTART_MISSING_IDENTITIES: requested_by and approved_by are required."
        if auth.requested_by == auth.approved_by:
            return False, "RESTART_DUAL_CONTROL_VIOLATION: requested_by and approved_by must be distinct individuals."
        if auth.requested_by not in self.authorised_operators:
            return False, f"RESTART_UNAUTHORISED_OPERATOR: {auth.requested_by!r} is not an authorised operator."
        if auth.approved_by not in self.authorised_approvers:
            return False, f"RESTART_UNAUTHORISED_APPROVER: {auth.approved_by!r} is not an authorised risk approver."
        if not auth.incident_ticket.strip():
            return False, "RESTART_MISSING_TICKET: incident_ticket is required for auditability."
        if not auth.reason.strip():
            return False, "RESTART_MISSING_REASON: restart justification reason is required."
        if not auth.reconciliation_confirmed:
            return False, "RESTART_RECONCILIATION_NOT_CONFIRMED: operator must confirm exposure reconciliation."
        if open_ambiguous_count > 0:
            return (
                False,
                f"RESTART_BLOCKED_UNRECONCILED_INTENTS: {open_ambiguous_count} ambiguous reservation(s) remain unresolved.",
            )

        if auth.strategy_id is not None:
            if auth.strategy_id not in self._strategy_halts:
                return False, f"STRATEGY_NOT_HALTED: strategy {auth.strategy_id!r} is not currently halted."
            del self._strategy_halts[auth.strategy_id]
            return True, f"Strategy {auth.strategy_id!r} resumed under dual-control authorisation."

        if self._mode == EngineMode.RUNNING:
            return False, "ENGINE_ALREADY_RUNNING: global engine is already in RUNNING state."

        self._mode = EngineMode.RUNNING
        self._global_halt = None
        self._degraded_reason = None
        self._degraded_since = None
        return True, "Global control engine resumed to RUNNING state under dual-control authorisation."

    def snapshot(self) -> Dict[str, object]:
        return {
            "engine_mode": self._mode.value,
            "degraded_reason": self._degraded_reason,
            "global_halt": (
                {
                    "actor": self._global_halt.actor,
                    "reason": self._global_halt.reason,
                    "incident_ticket": self._global_halt.incident_ticket,
                    "halted_utc": format_utc(self._global_halt.halted_utc),
                }
                if self._global_halt
                else None
            ),
            "halted_strategies": {
                sid: {
                    "actor": rec.actor,
                    "reason": rec.reason,
                    "incident_ticket": rec.incident_ticket,
                    "halted_utc": format_utc(rec.halted_utc),
                }
                for sid, rec in sorted(self._strategy_halts.items())
            },
        }
