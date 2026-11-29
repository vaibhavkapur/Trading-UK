from __future__ import annotations

from decimal import Decimal
import threading
from typing import Dict, List, Optional

from fca_control_engine.domain.models import (
    ExecutionResult,
    ExecutionStatus,
    ExposureReservation,
    OrderIntent,
    quantize_money,
)


class OfflineExecutionSimulator:
    """Deterministic offline simulated execution venue. Never connects to external brokers."""

    def __init__(self, default_outcome: ExecutionStatus = ExecutionStatus.FILLED) -> None:
        self._lock = threading.RLock()
        self._default_outcome = default_outcome
        self._intent_overrides: Dict[str, ExecutionStatus] = {}
        self._partial_fill_ratios: Dict[str, Decimal] = {}
        self._counter = 0
        self._submitted_intents: List[str] = []

    def set_intent_outcome(
        self,
        intent_id: str,
        outcome: ExecutionStatus,
        partial_fill_ratio: Optional[Decimal] = None,
    ) -> None:
        with self._lock:
            self._intent_overrides[intent_id] = outcome
            if partial_fill_ratio is not None:
                self._partial_fill_ratios[intent_id] = partial_fill_ratio

    def submitted_intent_ids(self) -> List[str]:
        with self._lock:
            return list(self._submitted_intents)

    def submit_order(self, intent: OrderIntent, reservation: ExposureReservation) -> ExecutionResult:
        with self._lock:
            self._counter += 1
            self._submitted_intents.append(intent.intent_id)
            venue_order_id = f"SIM-ORD-{self._counter:06d}"
            outcome = self._intent_overrides.get(intent.intent_id, self._default_outcome)

            if outcome == ExecutionStatus.FILLED:
                return ExecutionResult(
                    status=ExecutionStatus.FILLED,
                    venue_order_id=venue_order_id,
                    filled_quantity=intent.quantity,
                    filled_notional_gbp=reservation.notional_gbp,
                    message="Simulated full fill on offline venue.",
                )
            if outcome == ExecutionStatus.PARTIALLY_FILLED:
                ratio = self._partial_fill_ratios.get(intent.intent_id, Decimal("0.5"))
                filled_qty = (intent.quantity * ratio).quantize(Decimal("1"))
                filled_notional = quantize_money(filled_qty * intent.limit_price)
                return ExecutionResult(
                    status=ExecutionStatus.PARTIALLY_FILLED,
                    venue_order_id=venue_order_id,
                    filled_quantity=filled_qty,
                    filled_notional_gbp=filled_notional,
                    message=f"Simulated partial fill ({filled_qty}/{intent.quantity}) on offline venue.",
                )
            if outcome == ExecutionStatus.REJECTED:
                return ExecutionResult(
                    status=ExecutionStatus.REJECTED,
                    venue_order_id=venue_order_id,
                    filled_quantity=Decimal("0"),
                    filled_notional_gbp=Decimal("0.00"),
                    message="Simulated venue rejection; reservation eligible for release.",
                )
            return ExecutionResult(
                status=ExecutionStatus.AMBIGUOUS_TIMEOUT,
                venue_order_id=None,
                filled_quantity=Decimal("0"),
                filled_notional_gbp=Decimal("0.00"),
                message="Simulated execution acknowledgement timeout; reservation held pending reconciliation.",
            )
