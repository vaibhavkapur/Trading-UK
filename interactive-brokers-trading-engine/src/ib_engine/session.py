"""IBKR/TWS session state machine tracking clientId, nextValidId, and lifecycle transitions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, FrozenSet, List, Optional

from ib_engine.clock import Clock, SystemClock, format_utc
from ib_engine.models import SessionState


class InvalidSessionTransitionError(RuntimeError):
    """Raised on an illegal session state transition."""


ALLOWED_TRANSITIONS: Dict[SessionState, FrozenSet[SessionState]] = {
    SessionState.DISCONNECTED: frozenset({SessionState.CONNECTING, SessionState.SHUTDOWN}),
    SessionState.CONNECTING: frozenset(
        {SessionState.HANDSHAKING, SessionState.DISCONNECTED, SessionState.RECONNECTING, SessionState.SHUTDOWN}
    ),
    SessionState.HANDSHAKING: frozenset(
        {SessionState.READY, SessionState.RECONCILING, SessionState.RECONNECTING, SessionState.DISCONNECTED, SessionState.SHUTDOWN}
    ),
    SessionState.RECONCILING: frozenset(
        {SessionState.READY, SessionState.DEGRADED, SessionState.RECONNECTING, SessionState.DISCONNECTED, SessionState.SHUTDOWN}
    ),
    SessionState.READY: frozenset(
        {SessionState.RECONNECTING, SessionState.RECONCILING, SessionState.DEGRADED, SessionState.DISCONNECTED, SessionState.SHUTDOWN}
    ),
    SessionState.RECONNECTING: frozenset(
        {SessionState.CONNECTING, SessionState.HANDSHAKING, SessionState.DEGRADED, SessionState.DISCONNECTED, SessionState.SHUTDOWN}
    ),
    SessionState.DEGRADED: frozenset(
        {SessionState.RECONNECTING, SessionState.RECONCILING, SessionState.DISCONNECTED, SessionState.SHUTDOWN}
    ),
    SessionState.SHUTDOWN: frozenset(),
}


@dataclass(frozen=True)
class SessionTransitionEvent:
    from_state: SessionState
    to_state: SessionState
    reason: str
    generation: int
    timestamp: datetime

    def to_dict(self) -> Dict[str, object]:
        return {
            "from_state": self.from_state.value,
            "to_state": self.to_state.value,
            "reason": self.reason,
            "generation": self.generation,
            "timestamp": format_utc(self.timestamp),
        }


class SessionStateMachine:
    """Manages IBKR session lifecycle, monotonic order IDs, and connection generations."""

    def __init__(
        self,
        *,
        client_id: int,
        account_id: str,
        starting_order_id: int = 1000,
        clock: Optional[Clock] = None,
        on_transition: Optional[Callable[[SessionTransitionEvent], None]] = None,
    ) -> None:
        self._client_id = client_id
        self._account_id = account_id
        self._next_valid_order_id = starting_order_id
        self._clock = clock or SystemClock()
        self._on_transition = on_transition
        self._state = SessionState.DISCONNECTED
        self._generation = 0
        self._connected_at: Optional[datetime] = None
        self._last_disconnect_at: Optional[datetime] = None
        self._history: List[SessionTransitionEvent] = []
        self._managed_accounts: List[str] = []

    @property
    def state(self) -> SessionState:
        return self._state

    @property
    def client_id(self) -> int:
        return self._client_id

    @property
    def account_id(self) -> str:
        return self._account_id

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def next_valid_order_id(self) -> int:
        return self._next_valid_order_id

    @property
    def is_ready(self) -> bool:
        return self._state == SessionState.READY

    @property
    def history(self) -> List[SessionTransitionEvent]:
        return list(self._history)

    def transition(self, target: SessionState, reason: str = "") -> SessionTransitionEvent:
        if target == self._state:
            # Idempotent self-check only for shutdown
            if target == SessionState.SHUTDOWN:
                return self._history[-1]
        allowed = ALLOWED_TRANSITIONS.get(self._state, frozenset())
        if target not in allowed:
            raise InvalidSessionTransitionError(
                f"Illegal session transition {self._state.value} -> {target.value} ({reason})"
            )

        prev = self._state
        now = self._clock.now()
        if target == SessionState.CONNECTING:
            self._generation += 1
        elif target == SessionState.READY:
            self._connected_at = now
        elif target in (SessionState.DISCONNECTED, SessionState.RECONNECTING):
            self._last_disconnect_at = now

        self._state = target
        event = SessionTransitionEvent(
            from_state=prev,
            to_state=target,
            reason=reason,
            generation=self._generation,
            timestamp=now,
        )
        self._history.append(event)
        if self._on_transition is not None:
            self._on_transition(event)
        return event

    def on_next_valid_id(self, broker_order_id: int) -> int:
        """Advance local nextValidId monotonically so order IDs are never reused."""
        if broker_order_id > self._next_valid_order_id:
            self._next_valid_order_id = broker_order_id
        return self._next_valid_order_id

    def set_managed_accounts(self, accounts: List[str]) -> None:
        self._managed_accounts = list(accounts)

    def allocate_order_id(self) -> int:
        """Allocate the next monotonic IBKR orderId while session is READY."""
        if self._state != SessionState.READY:
            raise InvalidSessionTransitionError(
                f"Cannot allocate orderId while session state is {self._state.value}"
            )
        allocated = self._next_valid_order_id
        self._next_valid_order_id += 1
        return allocated

    def snapshot(self) -> Dict[str, object]:
        return {
            "state": self._state.value,
            "client_id": self._client_id,
            "account_id": self._account_id,
            "generation": self._generation,
            "next_valid_order_id": self._next_valid_order_id,
            "managed_accounts": list(self._managed_accounts),
            "connected_at": format_utc(self._connected_at) if self._connected_at else None,
            "last_disconnect_at": format_utc(self._last_disconnect_at) if self._last_disconnect_at else None,
            "transition_count": len(self._history),
        }
