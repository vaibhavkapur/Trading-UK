"""OMS order lifecycle state machine with ExecID deduplication and out-of-order protection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import threading
from typing import Optional
import uuid

from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.oms.models import (
    ExecutionRecord,
    NewOrderRequest,
    OrderCancelInput,
    OrderRecord,
    quantize_price,
    quantize_qty,
)
from fix_gateway.protocol.constants import ExecType, OrdStatus, Tag
from fix_gateway.protocol.message import FixMessage
from fix_gateway.storage.base import OmsStore, SessionStore


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


TERMINAL_STATUSES = frozenset({OrdStatus.FILLED, OrdStatus.CANCELED, OrdStatus.REJECTED})

# Ranking used to guard against out-of-order status regression (e.g., late New after PartialFill)
STATUS_PRECEDENCE = {
    OrdStatus.PENDING_NEW: 0,
    OrdStatus.NEW: 1,
    OrdStatus.PARTIALLY_FILLED: 2,
    OrdStatus.PENDING_CANCEL: 3,
    OrdStatus.CANCELED: 4,
    OrdStatus.FILLED: 5,
    OrdStatus.REJECTED: 5,
}


@dataclass(frozen=True)
class ApplyResult:
    applied: bool
    duplicate: bool
    ignored_out_of_order: bool
    order: Optional[OrderRecord]
    note: str


class OmsStateMachine:
    """Manages persistent order state, ClOrdID/OrigClOrdID chains, and idempotent ExecutionReport application."""

    def __init__(
        self,
        oms_store: OmsStore,
        audit_store: SessionStore,
        session_id: str,
        config_version: str,
        metrics: Optional[GatewayMetrics] = None,
    ) -> None:
        self._oms_store = oms_store
        self._audit_store = audit_store
        self._session_id = session_id
        self._config_version = config_version
        self._metrics = metrics or GatewayMetrics()
        self._lock = threading.RLock()

    def register_new_order(self, req: NewOrderRequest) -> OrderRecord:
        with self._lock:
            now = _utc_now_iso()
            correlation_id = req.correlation_id or f"CORR-{uuid.uuid4().hex[:12]}"
            order = OrderRecord(
                cl_ord_id=req.cl_ord_id,
                orig_cl_ord_id=None,
                order_id=None,
                correlation_id=correlation_id,
                session_id=self._session_id,
                account=req.account,
                symbol=req.symbol,
                side=req.side,
                ord_type=req.ord_type,
                currency=req.currency,
                order_qty=quantize_qty(req.order_qty),
                price=quantize_price(req.price) if req.price is not None else None,
                cum_qty=Decimal("0"),
                leaves_qty=quantize_qty(req.order_qty),
                avg_px=Decimal("0"),
                ord_status=OrdStatus.PENDING_NEW,
                last_exec_id=None,
                reject_reason=None,
                config_version=self._config_version,
                created_utc=now,
                updated_utc=now,
            )
            self._oms_store.upsert_order(order)
            self._metrics.inc("oms.orders_submitted")
            self._audit_store.record_audit_event(
                correlation_id=order.correlation_id,
                session_id=self._session_id,
                event_type="OMS_NEW_ORDER_REGISTERED",
                config_version=self._config_version,
                payload={"cl_ord_id": order.cl_ord_id, "symbol": order.symbol, "qty": str(order.order_qty)},
                outcome=OrdStatus.PENDING_NEW,
            )
            return order

    def register_cancel_request(self, cancel: OrderCancelInput) -> OrderRecord:
        with self._lock:
            order = self._oms_store.get_order_by_any_cl_ord_id(cancel.orig_cl_ord_id)
            if order is None:
                raise KeyError(f"Cannot cancel unknown OrigClOrdID={cancel.orig_cl_ord_id!r}")
            # Always link the new cancel ClOrdID back to the root order
            self._oms_store.link_cl_ord_id(cancel.cl_ord_id, order.cl_ord_id)

            if order.ord_status not in TERMINAL_STATUSES:
                order.ord_status = OrdStatus.PENDING_CANCEL
                order.updated_utc = _utc_now_iso()
                self._oms_store.upsert_order(order)

            self._metrics.inc("oms.cancel_requests_submitted")
            self._audit_store.record_audit_event(
                correlation_id=order.correlation_id,
                session_id=self._session_id,
                event_type="OMS_CANCEL_REQUESTED",
                config_version=self._config_version,
                payload={"cancel_cl_ord_id": cancel.cl_ord_id, "orig_cl_ord_id": cancel.orig_cl_ord_id},
                outcome=order.ord_status,
            )
            return order

    def apply_execution_report(self, msg: FixMessage) -> ApplyResult:
        with self._lock:
            exec_id = msg.get(Tag.EXEC_ID) or ""
            cl_ord_id = msg.get(Tag.CL_ORD_ID) or ""
            orig_cl_ord_id = msg.get(Tag.ORIG_CL_ORD_ID)
            order_id = msg.get(Tag.ORDER_ID) or ""
            exec_type = msg.get(Tag.EXEC_TYPE) or ""
            ord_status = msg.get(Tag.ORD_STATUS) or ""

            # Locate root order by ClOrdID or OrigClOrdID
            order = self._oms_store.get_order_by_any_cl_ord_id(cl_ord_id)
            if order is None and orig_cl_ord_id:
                order = self._oms_store.get_order_by_any_cl_ord_id(orig_cl_ord_id)
            if order is None:
                self._metrics.inc("oms.unmatched_execution_reports")
                return ApplyResult(
                    applied=False,
                    duplicate=False,
                    ignored_out_of_order=False,
                    order=None,
                    note=f"No OMS order found for ClOrdID={cl_ord_id!r} / OrigClOrdID={orig_cl_ord_id!r}",
                )

            last_qty = msg.get_decimal(Tag.LAST_QTY, Decimal("0")) or Decimal("0")
            last_px = msg.get_decimal(Tag.LAST_PX, Decimal("0")) or Decimal("0")
            rep_cum_qty = msg.get_decimal(Tag.CUM_QTY, Decimal("0")) or Decimal("0")
            rep_leaves_qty = msg.get_decimal(Tag.LEAVES_QTY, Decimal("0")) or Decimal("0")
            rep_avg_px = msg.get_decimal(Tag.AVG_PX, Decimal("0")) or Decimal("0")

            exec_record = ExecutionRecord(
                session_id=self._session_id,
                exec_id=exec_id,
                cl_ord_id=order.cl_ord_id,
                order_id=order_id,
                exec_type=exec_type,
                ord_status=ord_status,
                last_qty=quantize_qty(last_qty),
                last_px=quantize_price(last_px),
                cum_qty=quantize_qty(rep_cum_qty),
                leaves_qty=quantize_qty(rep_leaves_qty),
                avg_px=quantize_price(rep_avg_px),
                poss_dup=msg.poss_dup,
                recorded_utc=_utc_now_iso(),
            )

            # Database-enforced ExecID idempotency / deduplication!
            is_new_exec = self._oms_store.record_execution_if_new(exec_record)
            if not is_new_exec:
                self._metrics.inc("oms.duplicate_exec_id_suppressed")
                self._audit_store.record_audit_event(
                    correlation_id=order.correlation_id,
                    session_id=self._session_id,
                    event_type="OMS_EXEC_DEDUPED",
                    config_version=self._config_version,
                    payload={"exec_id": exec_id, "cl_ord_id": order.cl_ord_id, "poss_dup": msg.poss_dup},
                    outcome="DUPLICATE_IGNORED",
                )
                return ApplyResult(
                    applied=False,
                    duplicate=True,
                    ignored_out_of_order=False,
                    order=order,
                    note=f"Duplicate ExecID={exec_id!r} suppressed; fills unchanged.",
                )

            if cl_ord_id != order.cl_ord_id:
                self._oms_store.link_cl_ord_id(cl_ord_id, order.cl_ord_id)

            if order_id and not order.order_id:
                order.order_id = order_id

            # Out-of-order protection: never regress terminal state or lose cumulative fills
            if exec_type == ExecType.TRADE:
                if last_qty > Decimal("0"):
                    prev_notional = order.cum_qty * order.avg_px
                    new_cum_qty = quantize_qty(order.cum_qty + last_qty)
                    if new_cum_qty > order.order_qty:
                        # Protect against overfill accounting corruption
                        new_cum_qty = order.order_qty
                    new_avg_px = quantize_price(
                        (prev_notional + (last_qty * last_px)) / new_cum_qty
                    )
                    order.cum_qty = new_cum_qty
                    order.avg_px = new_avg_px
                    order.leaves_qty = quantize_qty(max(Decimal("0"), order.order_qty - order.cum_qty))
                elif rep_cum_qty > order.cum_qty:
                    order.cum_qty = quantize_qty(rep_cum_qty)
                    order.avg_px = quantize_price(rep_avg_px)
                    order.leaves_qty = quantize_qty(max(Decimal("0"), order.order_qty - order.cum_qty))

                if order.leaves_qty == Decimal("0"):
                    order.ord_status = OrdStatus.FILLED
                    self._metrics.inc("oms.orders_filled")
                elif order.ord_status not in TERMINAL_STATUSES:
                    # Preserve PENDING_CANCEL if a partial fill races with a cancel request
                    if order.ord_status != OrdStatus.PENDING_CANCEL:
                        order.ord_status = OrdStatus.PARTIALLY_FILLED
                    self._metrics.inc("oms.partial_fills")

            elif exec_type == ExecType.NEW:
                # Out-of-order late New after PartialFill/Filled/Canceled/PendingCancel -> do not regress status
                if STATUS_PRECEDENCE.get(order.ord_status, 0) > STATUS_PRECEDENCE[OrdStatus.NEW]:
                    order.last_exec_id = exec_id
                    order.updated_utc = _utc_now_iso()
                    self._oms_store.upsert_order(order)
                    self._metrics.inc("oms.out_of_order_events_handled")
                    return ApplyResult(
                        applied=True,
                        duplicate=False,
                        ignored_out_of_order=True,
                        order=order,
                        note=f"Late New (ExecID={exec_id}) acknowledged without regressing status {order.ord_status}.",
                    )
                order.ord_status = OrdStatus.NEW
                self._metrics.inc("oms.orders_acknowledged")

            elif exec_type == ExecType.CANCELED:
                if order.ord_status == OrdStatus.FILLED:
                    self._metrics.inc("oms.out_of_order_events_handled")
                    return ApplyResult(
                        applied=False,
                        duplicate=False,
                        ignored_out_of_order=True,
                        order=order,
                        note="Ignored Canceled report for already FILLED order.",
                    )
                order.leaves_qty = Decimal("0")
                order.ord_status = OrdStatus.CANCELED
                self._metrics.inc("oms.orders_canceled")

            elif exec_type == ExecType.REJECTED:
                if order.cum_qty > Decimal("0") or order.ord_status in TERMINAL_STATUSES:
                    self._metrics.inc("oms.out_of_order_events_handled")
                    return ApplyResult(
                        applied=False,
                        duplicate=False,
                        ignored_out_of_order=True,
                        order=order,
                        note="Ignored late Rejected report for filled/terminal order.",
                    )
                order.leaves_qty = Decimal("0")
                order.ord_status = OrdStatus.REJECTED
                order.reject_reason = msg.get(Tag.TEXT) or f"OrdRejReason={msg.get(Tag.ORD_REJ_REASON, '99')}"
                self._metrics.inc("oms.orders_rejected")

            order.last_exec_id = exec_id
            order.updated_utc = _utc_now_iso()
            self._oms_store.upsert_order(order)
            self._audit_store.record_audit_event(
                correlation_id=order.correlation_id,
                session_id=self._session_id,
                event_type="OMS_EXECUTION_APPLIED",
                config_version=self._config_version,
                payload={
                    "exec_id": exec_id,
                    "exec_type": exec_type,
                    "ord_status": order.ord_status,
                    "cum_qty": str(order.cum_qty),
                    "leaves_qty": str(order.leaves_qty),
                    "avg_px": str(order.avg_px),
                },
                outcome=order.ord_status,
            )
            return ApplyResult(
                applied=True,
                duplicate=False,
                ignored_out_of_order=False,
                order=order,
                note=f"Applied ExecID={exec_id} (ExecType={exec_type}) -> OrdStatus={order.ord_status}",
            )

    def apply_cancel_reject(self, msg: FixMessage) -> ApplyResult:
        with self._lock:
            cl_ord_id = msg.get(Tag.CL_ORD_ID) or ""
            orig_cl_ord_id = msg.get(Tag.ORIG_CL_ORD_ID) or ""
            venue_status = msg.get(Tag.ORD_STATUS) or ""
            reject_text = msg.get(Tag.TEXT) or f"CxlRejReason={msg.get(Tag.CXL_REJ_REASON, '0')}"

            order = self._oms_store.get_order_by_any_cl_ord_id(orig_cl_ord_id)
            if order is None:
                order = self._oms_store.get_order_by_any_cl_ord_id(cl_ord_id)
            if order is None:
                self._metrics.inc("oms.unmatched_cancel_rejects")
                return ApplyResult(
                    applied=False,
                    duplicate=False,
                    ignored_out_of_order=False,
                    order=None,
                    note=f"No OMS order found for CancelReject OrigClOrdID={orig_cl_ord_id!r}",
                )

            self._metrics.inc("oms.cancel_rejects")

            # Restore valid state if currently PENDING_CANCEL; never regress a terminal state
            if order.ord_status == OrdStatus.PENDING_CANCEL:
                if order.leaves_qty == Decimal("0") and order.cum_qty == order.order_qty:
                    order.ord_status = OrdStatus.FILLED
                elif venue_status in (OrdStatus.NEW, OrdStatus.PARTIALLY_FILLED, OrdStatus.FILLED, OrdStatus.CANCELED):
                    # Ensure consistency with local fill state
                    if order.cum_qty > Decimal("0") and order.leaves_qty > Decimal("0") and venue_status == OrdStatus.NEW:
                        order.ord_status = OrdStatus.PARTIALLY_FILLED
                    else:
                        order.ord_status = venue_status
                else:
                    order.ord_status = OrdStatus.PARTIALLY_FILLED if order.cum_qty > 0 else OrdStatus.NEW
            order.reject_reason = reject_text
            order.updated_utc = _utc_now_iso()
            self._oms_store.upsert_order(order)

            self._audit_store.record_audit_event(
                correlation_id=order.correlation_id,
                session_id=self._session_id,
                event_type="OMS_CANCEL_REJECTED",
                config_version=self._config_version,
                payload={
                    "cl_ord_id": cl_ord_id,
                    "orig_cl_ord_id": orig_cl_ord_id,
                    "cxl_rej_reason": msg.get(Tag.CXL_REJ_REASON),
                    "text": reject_text,
                },
                outcome=order.ord_status,
            )
            return ApplyResult(
                applied=True,
                duplicate=False,
                ignored_out_of_order=False,
                order=order,
                note=f"Cancel rejected ({reject_text}); order state preserved as {order.ord_status}",
            )
