"""Deterministic workflow state machine enforcing strict execution boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Tuple

from mbatp.clock import Clock
from mbatp.models import WorkflowState


class InvalidStateTransitionError(RuntimeError):
    """Raised when a workflow attempts to bypass a required stage or transition."""


VALID_TRANSITIONS: Dict[WorkflowState, FrozenSet[WorkflowState]] = {
    WorkflowState.INIT: frozenset({
        WorkflowState.RESEARCH,
        WorkflowState.HALTED_KILL_SWITCH,
    }),
    WorkflowState.RESEARCH: frozenset({
        WorkflowState.PROPOSAL,
        WorkflowState.HALTED_BROKER_OUTAGE,
        WorkflowState.HALTED_KILL_SWITCH,
        WorkflowState.HALTED_SECURITY_VIOLATION,
    }),
    WorkflowState.PROPOSAL: frozenset({
        WorkflowState.POLICY,
        WorkflowState.HALTED_KILL_SWITCH,
        WorkflowState.HALTED_SECURITY_VIOLATION,
    }),
    WorkflowState.POLICY: frozenset({
        WorkflowState.APPROVAL,
        WorkflowState.REJECTED_POLICY,
        WorkflowState.HALTED_KILL_SWITCH,
        WorkflowState.HALTED_SECURITY_VIOLATION,
    }),
    WorkflowState.APPROVAL: frozenset({
        WorkflowState.SIMULATED_EXECUTION,
        WorkflowState.REJECTED_APPROVAL,
        WorkflowState.EXPIRED_APPROVAL,
        WorkflowState.HALTED_KILL_SWITCH,
        WorkflowState.HALTED_SECURITY_VIOLATION,
    }),
    WorkflowState.SIMULATED_EXECUTION: frozenset({
        WorkflowState.RECONCILE,
        WorkflowState.HALTED_BROKER_OUTAGE,
        WorkflowState.AMBIGUOUS_RECONCILIATION_REQUIRED,
        WorkflowState.HALTED_KILL_SWITCH,
        WorkflowState.HALTED_SECURITY_VIOLATION,
    }),
    WorkflowState.AMBIGUOUS_RECONCILIATION_REQUIRED: frozenset({
        WorkflowState.RECONCILE,
        WorkflowState.HALTED_KILL_SWITCH,
    }),
    WorkflowState.HALTED_BROKER_OUTAGE: frozenset({
        WorkflowState.RECONCILE,
        WorkflowState.HALTED_KILL_SWITCH,
    }),
    WorkflowState.RECONCILE: frozenset({
        WorkflowState.COMPLETED,
        WorkflowState.HALTED_BROKER_OUTAGE,
        WorkflowState.AMBIGUOUS_RECONCILIATION_REQUIRED,
        WorkflowState.HALTED_KILL_SWITCH,
    }),
    WorkflowState.COMPLETED: frozenset(),
    WorkflowState.REJECTED_POLICY: frozenset(),
    WorkflowState.REJECTED_APPROVAL: frozenset(),
    WorkflowState.EXPIRED_APPROVAL: frozenset(),
    WorkflowState.HALTED_KILL_SWITCH: frozenset(),
    WorkflowState.HALTED_SECURITY_VIOLATION: frozenset(),
}

TERMINAL_STATES: FrozenSet[WorkflowState] = frozenset({
    WorkflowState.COMPLETED,
    WorkflowState.REJECTED_POLICY,
    WorkflowState.REJECTED_APPROVAL,
    WorkflowState.EXPIRED_APPROVAL,
    WorkflowState.HALTED_KILL_SWITCH,
    WorkflowState.HALTED_SECURITY_VIOLATION,
})


@dataclass(frozen=True)
class StateTransitionRecord:
    step: int
    from_state: WorkflowState
    to_state: WorkflowState
    timestamp_utc: str
    reason: str

    def to_dict(self) -> Dict[str, object]:
        return {
            "step": self.step,
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "timestamp_utc": self.timestamp_utc,
            "reason": self.reason,
        }


class WorkflowStateMachine:
    """Tracks and validates deterministic state transitions for one workflow run."""

    def __init__(self, correlation_id: str, clock: Clock) -> None:
        self.correlation_id = correlation_id
        self._clock = clock
        self._state: WorkflowState = WorkflowState.INIT
        self._history: List[StateTransitionRecord] = []

    @property
    def state(self) -> WorkflowState:
        return self._state

    @property
    def history(self) -> Tuple[StateTransitionRecord, ...]:
        return tuple(self._history)

    @property
    def is_terminal(self) -> bool:
        return self._state in TERMINAL_STATES

    def can_transition(self, target: WorkflowState) -> bool:
        return target in VALID_TRANSITIONS.get(self._state, frozenset())

    def transition(self, target: WorkflowState, reason: str) -> StateTransitionRecord:
        if not self.can_transition(target):
            raise InvalidStateTransitionError(
                f"Forbidden workflow transition {self._state.value} -> {target.value} "
                f"(correlation_id={self.correlation_id})"
            )
        record = StateTransitionRecord(
            step=len(self._history) + 1,
            from_state=self._state,
            to_state=target,
            timestamp_utc=self._clock.now_iso(),
            reason=reason,
        )
        self._state = target
        self._history.append(record)
        return record
