from __future__ import annotations

from contextlib import AbstractContextManager
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Protocol, Tuple

from fca_control_engine.domain.models import (
    AlertEvent,
    AuditEvent,
    CheckResult,
    EngineMode,
    ExecutionResult,
    ExposureReservation,
    HaltRecord,
    MarketQuote,
    OrderIntent,
    PolicyVersion,
    ReservationStatus,
)


class RiskStoreUnavailableError(RuntimeError):
    """Raised when the transactional risk store is unreachable, locked out, or fault-injected."""


class MarketDataUnavailableError(RuntimeError):
    """Raised when the market data provider encounters a feed outage or fault."""


class RiskStore(Protocol):
    def check_health(self) -> bool: ...

    def get_reservation_by_idempotency_key(self, idempotency_key: str) -> Optional[ExposureReservation]: ...

    def atomic_check_and_reserve(
        self,
        intent: OrderIntent,
        notional_gbp: Decimal,
        policy: PolicyVersion,
        now_utc: datetime,
    ) -> Tuple[bool, List[CheckResult], Optional[ExposureReservation]]: ...

    def finalize_reservation(
        self,
        reservation_id: str,
        new_status: ReservationStatus,
        updated_utc: datetime,
        committed_notional_gbp: Optional[Decimal] = None,
        venue_order_id: Optional[str] = None,
        notes: str = "",
    ) -> ExposureReservation: ...

    def get_exposure_summary(self) -> Dict[str, Any]: ...

    def count_ambiguous_reservations(self) -> int: ...

    def list_reservations(self, status: Optional[ReservationStatus] = None) -> List[ExposureReservation]: ...

    def save_operational_state(
        self,
        mode: EngineMode,
        global_halt: Optional[HaltRecord],
        strategy_halts: Dict[str, HaltRecord],
        degraded_reason: Optional[str],
    ) -> None: ...

    def load_operational_state(
        self,
    ) -> Tuple[EngineMode, Optional[HaltRecord], Dict[str, HaltRecord], Optional[str]]: ...


class MarketDataProvider(Protocol):
    def get_quote(self, instrument: str) -> Optional[MarketQuote]: ...


class AuditSink(Protocol):
    def append(
        self,
        timestamp_utc: datetime,
        event_type: str,
        correlation_id: str,
        policy_version: str,
        actor: str,
        payload: Dict[str, Any],
    ) -> AuditEvent: ...

    def list_events(self) -> List[AuditEvent]: ...

    def verify_chain(self) -> Tuple[bool, str]: ...


class AlertDispatcher(Protocol):
    def emit(self, alert: AlertEvent) -> None: ...

    def list_alerts(self) -> List[AlertEvent]: ...


class TelemetryTracer(Protocol):
    def span(self, name: str, attributes: Optional[Dict[str, Any]] = None) -> AbstractContextManager[Dict[str, Any]]: ...

    def export_spans(self) -> List[Dict[str, Any]]: ...


class ExecutionSimulator(Protocol):
    def submit_order(self, intent: OrderIntent, reservation: ExposureReservation) -> ExecutionResult: ...
