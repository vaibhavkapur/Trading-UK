"""Global kill switch halting proposal approvals and simulated order execution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from mbatp.audit import AuditTrail
from mbatp.clock import Clock


class KillSwitchActiveError(RuntimeError):
    """Raised when an operation is blocked because the platform kill switch is engaged."""


@dataclass(frozen=True)
class KillSwitchState:
    active: bool
    reason: Optional[str]
    actor: Optional[str]
    updated_utc: Optional[str]


class KillSwitch:
    """Deterministic kill switch audited on every state change."""

    def __init__(self, clock: Clock, audit: AuditTrail) -> None:
        self._clock = clock
        self._audit = audit
        self._state = KillSwitchState(active=False, reason=None, actor=None, updated_utc=None)

    @property
    def state(self) -> KillSwitchState:
        return self._state

    @property
    def is_active(self) -> bool:
        return self._state.active

    def engage(self, *, actor: str, reason: str, correlation_id: str = "SYSTEM-KILL-SWITCH") -> KillSwitchState:
        ts = self._clock.now_iso()
        self._state = KillSwitchState(active=True, reason=reason, actor=actor, updated_utc=ts)
        self._audit.append(
            correlation_id=correlation_id,
            event_type="KILL_SWITCH_ENGAGED",
            actor=actor,
            payload={"active": True, "reason": reason},
        )
        return self._state

    def disengage(self, *, actor: str, reason: str, correlation_id: str = "SYSTEM-KILL-SWITCH") -> KillSwitchState:
        ts = self._clock.now_iso()
        self._state = KillSwitchState(active=False, reason=reason, actor=actor, updated_utc=ts)
        self._audit.append(
            correlation_id=correlation_id,
            event_type="KILL_SWITCH_DISENGAGED",
            actor=actor,
            payload={"active": False, "reason": reason},
        )
        return self._state

    def assert_inactive(self) -> None:
        if self._state.active:
            raise KillSwitchActiveError(
                f"Kill switch is ACTIVE (actor={self._state.actor}, reason={self._state.reason})"
            )
