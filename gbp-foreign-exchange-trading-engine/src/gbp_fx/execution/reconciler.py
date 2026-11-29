from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Dict, Optional

from gbp_fx.models import OrderIntent, OrderStatus, ReconciliationResult, ensure_utc


@dataclass
class TrackedOrder:
    intent: OrderIntent
    status: OrderStatus
    venue_fill_id: Optional[str] = None
    last_updated_utc: Optional[datetime] = None


class ExecutionReconciler:
    """Idempotent execution state tracker preventing duplicate FX orders after timeouts.

    If a broker submission encounters a network timeout or ambiguous response,
    the order is placed in `AMBIGUOUS_PENDING_RECON`. Blind retries with the
    same `client_order_id` are blocked until `reconcile_with_venue()` confirms
    whether the venue already filled the order.
    """

    def __init__(self) -> None:
        self._orders: Dict[str, TrackedOrder] = {}

    def register_submission(self, intent: OrderIntent) -> OrderStatus:
        """Check idempotency before submitting an order."""
        existing = self._orders.get(intent.client_order_id)
        if existing is not None:
            return existing.status
        self._orders[intent.client_order_id] = TrackedOrder(
            intent=intent,
            status=OrderStatus.PENDING,
            last_updated_utc=ensure_utc(intent.timestamp_utc),
        )
        return OrderStatus.PENDING

    def mark_filled(self, client_order_id: str, venue_fill_id: str, now_utc: datetime) -> None:
        rec = self._orders[client_order_id]
        rec.status = OrderStatus.FILLED
        rec.venue_fill_id = venue_fill_id
        rec.last_updated_utc = ensure_utc(now_utc)

    def mark_ambiguous(self, client_order_id: str, now_utc: datetime) -> OrderStatus:
        rec = self._orders[client_order_id]
        rec.status = OrderStatus.AMBIGUOUS_PENDING_RECON
        rec.last_updated_utc = ensure_utc(now_utc)
        return rec.status

    def can_submit_retry(self, client_order_id: str) -> bool:
        rec = self._orders.get(client_order_id)
        if rec is None:
            return True
        # Never permit blind retry when filled or pending reconciliation
        return rec.status in (OrderStatus.REJECTED, OrderStatus.CANCELLED)

    def reconcile_with_venue(
        self,
        client_order_id: str,
        venue_order_lookup: Dict[str, Dict[str, str]],
        now_utc: datetime,
    ) -> ReconciliationResult:
        """Reconcile an ambiguous order against venue execution state."""
        rec = self._orders.get(client_order_id)
        if rec is None:
            raise KeyError(f"Unknown client_order_id: {client_order_id}")

        venue_entry = venue_order_lookup.get(client_order_id)
        if venue_entry and venue_entry.get("status") == "FILLED":
            fill_id = venue_entry.get("fill_id", "UNKNOWN-FILL")
            rec.status = OrderStatus.FILLED
            rec.venue_fill_id = fill_id
            rec.last_updated_utc = ensure_utc(now_utc)
            return ReconciliationResult(
                client_order_id=client_order_id,
                correlation_id=rec.intent.correlation_id,
                allow_retry=False,
                venue_status="FILLED",
                venue_fill_id=fill_id,
                message=(
                    f"Reconciliation found existing venue fill {fill_id} for {client_order_id}; "
                    f"duplicate retry blocked."
                ),
            )

        rec.status = OrderStatus.CANCELLED
        rec.last_updated_utc = ensure_utc(now_utc)
        return ReconciliationResult(
            client_order_id=client_order_id,
            correlation_id=rec.intent.correlation_id,
            allow_retry=True,
            venue_status="NOT_FOUND",
            venue_fill_id=None,
            message=(
                f"Reconciliation confirmed {client_order_id} was not executed at venue; "
                f"safe to submit replacement order."
            ),
        )
