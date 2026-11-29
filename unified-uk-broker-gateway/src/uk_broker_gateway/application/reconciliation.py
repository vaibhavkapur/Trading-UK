"""Broker reconciliation worker resolving UNKNOWN orders, deduplicating fills, and detecting drift."""

from __future__ import annotations

from decimal import Decimal
from typing import Callable, Dict, List, Optional
import uuid

from ..adapters.storage import GatewayStore
from ..clock import Clock
from ..config import ReconciliationConfig
from ..domain.models import (
    AuditRecord,
    BrokerId,
    CanonicalOrder,
    OrderSide,
    OrderState,
    OutboxStatus,
    ReconciliationDiscrepancy,
    ReconciliationReport,
)
from ..ports.broker import BrokerAdapter


class ReconciliationWorker:
    """Reconciles gateway state against broker-authoritative order, fill, and position views."""

    def __init__(
        self,
        *,
        store: GatewayStore,
        adapters: Dict[BrokerId, BrokerAdapter],
        config: ReconciliationConfig,
        config_version: str,
        clock: Clock,
        on_broker_healthy: Optional[Callable[[BrokerId], None]] = None,
    ) -> None:
        self._store = store
        self._adapters = adapters
        self._config = config
        self._config_version = config_version
        self._clock = clock
        self._on_broker_healthy = on_broker_healthy

    def reconcile(
        self,
        *,
        broker: Optional[BrokerId] = None,
        correlation_id: Optional[str] = None,
    ) -> ReconciliationReport:
        now = self._clock.now_utc()
        run_id = f"RECON-{uuid.uuid4().hex[:10].upper()}"
        corr = correlation_id or run_id
        target_brokers = [broker] if broker is not None else sorted(self._adapters, key=lambda b: b.value)

        unknown_resolved = 0
        unknown_remaining = 0
        fills_ingested = 0
        dup_fills_suppressed = 0
        discrepancies: List[ReconciliationDiscrepancy] = []

        for bid in target_brokers:
            adapter = self._adapters[bid]
            local_orders = self._store.list_orders(broker=bid)

            try:
                # 1. Resolve UNKNOWN orders and refresh non-terminal orders
                for order in local_orders:
                    if order.state is OrderState.UNKNOWN:
                        view = adapter.fetch_order_by_client_id(order.order_id)
                        outbox = self._store.get_outbox_for_order(order.order_id)
                        if view is not None:
                            order.broker_order_id = view.broker_order_id
                            order.filled_quantity = view.filled_quantity
                            order.average_fill_price = view.average_fill_price
                            order.transition(
                                view.state,
                                now,
                                reason=f"Reconciled from broker ({view.broker_order_id})",
                            )
                            self._store.save_order(order)
                            for fill in view.fills:
                                if self._store.record_fill(fill):
                                    fills_ingested += 1
                                else:
                                    dup_fills_suppressed += 1
                            if outbox is not None:
                                outbox.status = OutboxStatus.CONFIRMED
                                outbox.updated_at_utc = now
                                outbox.last_error = None
                                self._store.save_outbox(outbox)
                            unknown_resolved += 1
                            discrepancies.append(
                                ReconciliationDiscrepancy(
                                    broker=bid,
                                    category="ORDER_STATE",
                                    subject=order.order_id,
                                    local_value=OrderState.UNKNOWN.value,
                                    broker_value=view.state.value,
                                    resolved=True,
                                    resolution_note=f"Promoted UNKNOWN -> {view.state.value} using broker order {view.broker_order_id}",
                                )
                            )
                        else:
                            # Definitely absent on broker after ambiguous timeout
                            order.rejection_reason = (
                                "Reconciliation confirmed order not accepted by broker after ambiguous timeout"
                            )
                            order.transition(
                                OrderState.REJECTED,
                                now,
                                reason="Reconciled absent on broker after timeout",
                            )
                            self._store.save_order(order)
                            if outbox is not None:
                                outbox.status = OutboxStatus.REJECTED
                                outbox.updated_at_utc = now
                                self._store.save_outbox(outbox)
                            unknown_resolved += 1
                            discrepancies.append(
                                ReconciliationDiscrepancy(
                                    broker=bid,
                                    category="ORDER_STATE",
                                    subject=order.order_id,
                                    local_value=OrderState.UNKNOWN.value,
                                    broker_value="NOT_FOUND",
                                    resolved=True,
                                    resolution_note="Marked REJECTED after confirming absence on broker; client may issue a new intent.",
                                )
                            )
                    elif order.state in (
                        OrderState.SUBMITTED,
                        OrderState.PARTIALLY_FILLED,
                        OrderState.CANCEL_REQUESTED,
                    ):
                        view = adapter.fetch_order_by_client_id(order.order_id)
                        if view is not None:
                            if view.state != order.state or view.filled_quantity != order.filled_quantity:
                                prev_state = order.state.value
                                order.broker_order_id = view.broker_order_id
                                order.filled_quantity = view.filled_quantity
                                order.average_fill_price = view.average_fill_price
                                if view.state != order.state:
                                    order.transition(view.state, now, reason="State synced during reconciliation")
                                self._store.save_order(order)
                                discrepancies.append(
                                    ReconciliationDiscrepancy(
                                        broker=bid,
                                        category="ORDER_STATE",
                                        subject=order.order_id,
                                        local_value=prev_state,
                                        broker_value=view.state.value,
                                        resolved=True,
                                        resolution_note="Synchronized local order state from broker.",
                                    )
                                )
                            for fill in view.fills:
                                if self._store.record_fill(fill):
                                    fills_ingested += 1
                                else:
                                    dup_fills_suppressed += 1

                # 2. Sweep broker fills for deduplicated ingestion
                for fill in adapter.fetch_fills():
                    if self._store.record_fill(fill):
                        fills_ingested += 1
                    else:
                        dup_fills_suppressed += 1

                # 3. Compare local fill-derived net positions vs broker positions
                local_fills = self._store.list_fills(broker=bid)
                local_qty_by_sym: Dict[str, Decimal] = {}
                for f in local_fills:
                    delta = f.quantity if f.side is OrderSide.BUY else -f.quantity
                    local_qty_by_sym[f.canonical_symbol] = (
                        local_qty_by_sym.get(f.canonical_symbol, Decimal("0")) + delta
                    )

                broker_positions = adapter.fetch_positions()
                broker_qty_by_sym: Dict[str, Decimal] = {
                    p.canonical_symbol: p.quantity for p in broker_positions
                }

                all_syms = sorted(set(local_qty_by_sym) | set(broker_qty_by_sym))
                for sym in all_syms:
                    l_qty = local_qty_by_sym.get(sym, Decimal("0"))
                    b_qty = broker_qty_by_sym.get(sym, Decimal("0"))
                    if abs(l_qty - b_qty) > self._config.quantity_tolerance:
                        discrepancies.append(
                            ReconciliationDiscrepancy(
                                broker=bid,
                                category="POSITION_QTY",
                                subject=sym,
                                local_value=format(l_qty, "f"),
                                broker_value=format(b_qty, "f"),
                                resolved=False,
                                resolution_note="Manual investigation required: local fill ledger differs from broker position.",
                            )
                        )

                if self._on_broker_healthy is not None:
                    self._on_broker_healthy(bid)

            except Exception as exc:
                # Could not reach broker (e.g. stale credentials); leave UNKNOWN orders untouched
                for o in local_orders:
                    if o.state is OrderState.UNKNOWN:
                        unknown_remaining += 1
                discrepancies.append(
                    ReconciliationDiscrepancy(
                        broker=bid,
                        category="BROKER_UNREACHABLE",
                        subject=bid.value,
                        local_value="PENDING_RECONCILE",
                        broker_value="ERROR",
                        resolved=False,
                        resolution_note=str(exc),
                    )
                )

        report = ReconciliationReport(
            run_id=run_id,
            timestamp_utc=now,
            brokers_checked=target_brokers,
            unknown_orders_resolved=unknown_resolved,
            unknown_orders_remaining=unknown_remaining,
            fills_ingested=fills_ingested,
            duplicate_fills_suppressed=dup_fills_suppressed,
            discrepancies=discrepancies,
        )

        self._store.append_audit(
            AuditRecord(
                audit_id=f"AUD-{uuid.uuid4().hex[:12].upper()}",
                timestamp_utc=now,
                correlation_id=corr,
                config_version=self._config_version,
                event_type="RECONCILIATION_RUN",
                broker=broker,
                order_id=None,
                idempotency_key=None,
                outcome=report.status,
                details=report.to_dict(),
            )
        )
        return report
