"""Paper order management: durable orders, state machine, idempotent reports.

The OMS owns the order lifecycle. Broker and venue adapters only supply
observations (execution reports); every report is validated, deduplicated by
``exec_id`` and applied together with its fill, event and outbox row in one
transaction, so a redelivered or duplicated report can never create a second
fill or posting.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any, Dict, FrozenSet, List, Optional

from sqlalchemy.engine import Connection

from uk_trading.domain.errors import Conflict, NotFound, ReconciliationRequired, ValidationFailure
from uk_trading.domain.hashing import canonical_json, utc_iso
from uk_trading.domain.models import ExecutionReport, Fill, Instrument, Order, OrderStatus
from uk_trading.domain.money import notional_in_settlement, round_money
from uk_trading.persistence.db import execute, fetch_all, fetch_one
from uk_trading.persistence.store import Runtime, append_event

TERMINAL: FrozenSet[OrderStatus] = frozenset({OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED})

ALLOWED_TRANSITIONS: Dict[OrderStatus, FrozenSet[OrderStatus]] = {
    OrderStatus.PENDING_SUBMIT: frozenset({OrderStatus.SUBMITTED, OrderStatus.REJECTED, OrderStatus.CANCELLED}),
    OrderStatus.SUBMITTED: frozenset({
        OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED, OrderStatus.CANCELLED,
        OrderStatus.REJECTED, OrderStatus.UNKNOWN,
    }),
    OrderStatus.PARTIALLY_FILLED: frozenset({
        OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.UNKNOWN,
    }),
    # Unknown is not terminal: it can only leave via verified broker status.
    OrderStatus.UNKNOWN: frozenset({
        OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED,
        OrderStatus.CANCELLED, OrderStatus.REJECTED,
    }),
    OrderStatus.FILLED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
    OrderStatus.REJECTED: frozenset(),
}

EXEC_NEW = "NEW"
EXEC_PARTIAL = "PARTIAL_FILL"
EXEC_FILL = "FILL"
EXEC_CANCELLED = "CANCELLED"
EXEC_REJECTED = "REJECTED"
FILL_TYPES = frozenset({EXEC_PARTIAL, EXEC_FILL})

APPLIED = "APPLIED"
DUPLICATE = "DUPLICATE"


def assert_transition(current: OrderStatus, target: OrderStatus) -> None:
    if target not in ALLOWED_TRANSITIONS[current]:
        raise Conflict(
            f"illegal order transition {current.value} -> {target.value}",
            details={"from": current.value, "to": target.value},
        )


class OrderManagementSystem:
    def __init__(self, runtime: Runtime) -> None:
        self.runtime = runtime

    # -- persistence ---------------------------------------------------------

    def create(self, conn: Connection, order: Order) -> None:
        now = utc_iso(self.runtime.now(conn))
        execute(
            conn,
            "INSERT INTO orders (order_id, client_order_id, proposal_id, leg_id, account_id, portfolio_id, status,"
            " version, reconciled, correlation_id, created_at, updated_at, body)"
            " VALUES (:id, :cl, :p, :l, :a, :pf, :s, :v, 0, :c, :t, :t, :b)",
            {
                "id": order.order_id,
                "cl": order.client_order_id,
                "p": order.proposal_id,
                "l": order.leg_id,
                "a": order.account_id,
                "pf": order.portfolio_id,
                "s": order.status.value,
                "v": order.version,
                "c": order.correlation_id,
                "t": now,
                "b": canonical_json(order),
            },
        )
        append_event(
            conn, self.runtime, event_type="OrderAccepted", aggregate_id=order.order_id,
            payload=order.model_dump(mode="json"), correlation_id=order.correlation_id,
        )

    def get(self, conn: Connection, order_id: str) -> Order:
        row = fetch_one(conn, "SELECT body FROM orders WHERE order_id = :id", {"id": order_id})
        if row is None:
            raise NotFound(f"order {order_id!r} not found")
        return Order.model_validate(json.loads(row["body"]))

    def list(self, conn: Connection, *, account_ids: Optional[List[str]] = None,
             statuses: Optional[List[OrderStatus]] = None, proposal_id: Optional[str] = None) -> List[Order]:
        rows = fetch_all(conn, "SELECT body, account_id, status, proposal_id FROM orders ORDER BY created_at, order_id")
        out = []
        for row in rows:
            if account_ids is not None and row["account_id"] not in account_ids:
                continue
            if statuses is not None and row["status"] not in {s.value for s in statuses}:
                continue
            if proposal_id is not None and row["proposal_id"] != proposal_id:
                continue
            out.append(Order.model_validate(json.loads(row["body"])))
        return out

    def _save(self, conn: Connection, previous: Order, updated: Order) -> None:
        changed = execute(
            conn,
            "UPDATE orders SET status = :s, version = :v, reconciled = :r, updated_at = :t, body = :b"
            " WHERE order_id = :id AND version = :pv",
            {
                "s": updated.status.value,
                "v": updated.version,
                "r": 1 if updated.reconciled else 0,
                "t": utc_iso(self.runtime.now(conn)),
                "b": canonical_json(updated),
                "id": updated.order_id,
                "pv": previous.version,
            },
        )
        if changed != 1:
            raise Conflict("order was modified concurrently", details={"order_id": updated.order_id})

    def _transition(self, conn: Connection, order: Order, status: OrderStatus, *, event_type: str,
                    payload: Optional[Dict[str, Any]] = None, **changes: Any) -> Order:
        assert_transition(order.status, status)
        updated = order.model_copy(update=dict(changes, status=status, version=order.version + 1))
        self._save(conn, order, updated)
        append_event(
            conn, self.runtime, event_type=event_type, aggregate_id=order.order_id,
            payload=dict(payload or {}, order_id=order.order_id, status=status.value,
                         filled_quantity=str(updated.filled_quantity)),
            correlation_id=order.correlation_id,
        )
        return updated

    # -- lifecycle -----------------------------------------------------------

    def mark_submitted(self, conn: Connection, order_id: str, *, broker_id: str, venue_id: str) -> Order:
        """Record the send attempt *before* anything is sent to a venue."""
        order = self.get(conn, order_id)
        return self._transition(
            conn, order, OrderStatus.SUBMITTED, event_type="OrderSubmitted",
            payload={"broker_id": broker_id, "venue_id": venue_id},
            broker_id=broker_id, venue_id=venue_id,
        )

    def mark_unknown(self, conn: Connection, order_id: str, *, reason: str) -> Order:
        """Ambiguous acknowledgement: status is unknown until reconciled. No resend."""
        order = self.get(conn, order_id)
        if order.status == OrderStatus.UNKNOWN:
            return order
        return self._transition(conn, order, OrderStatus.UNKNOWN, event_type="OrderUnknown",
                                payload={"reason": reason}, reconciled=False)

    def mark_rejected(self, conn: Connection, order_id: str, *, reason: str) -> Order:
        order = self.get(conn, order_id)
        return self._transition(conn, order, OrderStatus.REJECTED, event_type="OrderRejected",
                                payload={"reason": reason, "origin": "platform"})

    def mark_reconciled(self, conn: Connection, order_id: str, *, observation: Dict[str, Any]) -> Order:
        """Flag an order as reconciled after broker-side status agrees with ours."""
        order = self.get(conn, order_id)
        if order.status == OrderStatus.UNKNOWN:
            raise ReconciliationRequired("order status is still unknown", details={"order_id": order_id})
        if order.reconciled:
            return order
        updated = order.model_copy(update={"reconciled": True, "version": order.version + 1})
        self._save(conn, order, updated)
        append_event(
            conn, self.runtime, event_type="OrderReconciled", aggregate_id=order.order_id,
            payload={"order_id": order_id, "status": order.status.value, "observation": observation},
            correlation_id=order.correlation_id,
        )
        return updated

    def reports(self, conn: Connection, order_id: str) -> List[ExecutionReport]:
        rows = fetch_all(conn, "SELECT body FROM execution_reports WHERE order_id = :id ORDER BY sequence",
                         {"id": order_id})
        return [ExecutionReport.model_validate(json.loads(r["body"])) for r in rows]

    def fills(self, conn: Connection, order_id: Optional[str] = None) -> List[Fill]:
        if order_id is None:
            rows = fetch_all(conn, "SELECT body FROM fills ORDER BY recorded_at, fill_id")
        else:
            rows = fetch_all(conn, "SELECT body FROM fills WHERE order_id = :id ORDER BY recorded_at, fill_id",
                             {"id": order_id})
        return [Fill.model_validate(json.loads(r["body"])) for r in rows]

    def apply_execution_report(self, conn: Connection, report: ExecutionReport, instrument: Instrument) -> str:
        """Validate and apply one normalised execution report exactly once.

        Returns ``APPLIED`` or ``DUPLICATE``. Raises ``ReconciliationRequired``
        when cumulative/delta quantities are inconsistent with recorded state.
        """
        if fetch_one(conn, "SELECT 1 AS x FROM execution_reports WHERE exec_id = :e", {"e": report.exec_id}):
            return DUPLICATE
        order = self.get(conn, report.order_id)
        if report.client_order_id != order.client_order_id:
            raise ValidationFailure("execution report client_order_id does not match the order")
        if instrument.instrument_id != order.instrument_id:
            raise ValidationFailure("instrument does not match the order")
        if fetch_one(conn, "SELECT 1 AS x FROM execution_reports WHERE order_id = :o AND sequence = :s",
                     {"o": order.order_id, "s": report.sequence}):
            raise ReconciliationRequired(
                "a different execution report already holds this sequence number",
                details={"order_id": order.order_id, "sequence": report.sequence},
            )
        if order.status in TERMINAL:
            raise ReconciliationRequired(
                f"execution report received for a {order.status.value} order",
                details={"order_id": order.order_id, "exec_id": report.exec_id},
            )
        recorded_at = utc_iso(self.runtime.now(conn))
        fill: Optional[Fill] = None
        if report.exec_type in FILL_TYPES:
            if report.last_quantity <= 0 or report.last_price is None or report.last_price <= 0:
                raise ValidationFailure("fill report needs a positive quantity and price")
            if report.quote_unit != instrument.quote_unit:
                raise ValidationFailure(
                    f"fill quoted in {report.quote_unit}, instrument is quoted in {instrument.quote_unit}")
            expected_cum = order.filled_quantity + report.last_quantity
            if report.cumulative_quantity != expected_cum:
                raise ReconciliationRequired(
                    "cumulative quantity is inconsistent with recorded fills (gap or reordering)",
                    details={"order_id": order.order_id, "expected_cumulative": str(expected_cum),
                             "reported_cumulative": str(report.cumulative_quantity)},
                )
            if expected_cum > order.quantity:
                raise ReconciliationRequired("fill would exceed the order quantity",
                                             details={"order_id": order.order_id})
            if order.limit_price is not None:
                beyond = (order.side.value == "BUY" and report.last_price > order.limit_price) or (
                    order.side.value == "SELL" and report.last_price < order.limit_price)
                if beyond:
                    raise ReconciliationRequired("fill price is outside the order limit",
                                                 details={"order_id": order.order_id})
            gross = round_money(
                notional_in_settlement(report.last_quantity, report.last_price, instrument.quote_unit,
                                       instrument.multiplier))
            fill = Fill(
                fill_id=self.runtime.new_id(conn, "fill"),
                exec_id=report.exec_id,
                order_id=order.order_id,
                instrument_id=order.instrument_id,
                side=order.side,
                quantity=report.last_quantity,
                price=report.last_price,
                quote_unit=report.quote_unit,
                gross_amount=gross,
                fee_amount=report.fee_amount,
                fee_currency=report.fee_currency,
                settlement_currency=report.settlement_currency,
                executed_at=report.executed_at,
                venue_id=report.venue_id,
                broker_id=report.broker_id,
            )
        execute(
            conn,
            "INSERT INTO execution_reports (exec_id, order_id, sequence, exec_type, recorded_at, body)"
            " VALUES (:e, :o, :s, :t, :r, :b)",
            {"e": report.exec_id, "o": order.order_id, "s": report.sequence, "t": report.exec_type,
             "r": recorded_at, "b": canonical_json(report)},
        )
        if report.exec_type == EXEC_NEW:
            if order.status == OrderStatus.UNKNOWN:
                self._transition(conn, order, OrderStatus.SUBMITTED, event_type="OrderAcknowledged",
                                 payload={"exec_id": report.exec_id})
            else:
                append_event(conn, self.runtime, event_type="OrderAcknowledged", aggregate_id=order.order_id,
                             payload={"order_id": order.order_id, "exec_id": report.exec_id},
                             correlation_id=order.correlation_id)
        elif fill is not None:
            execute(
                conn,
                "INSERT INTO fills (fill_id, exec_id, order_id, recorded_at, body) VALUES (:f, :e, :o, :r, :b)",
                {"f": fill.fill_id, "e": fill.exec_id, "o": fill.order_id, "r": recorded_at,
                 "b": canonical_json(fill)},
            )
            new_filled = order.filled_quantity + fill.quantity
            status = OrderStatus.FILLED if new_filled == order.quantity else OrderStatus.PARTIALLY_FILLED
            updated = self._transition(
                conn, order, status, event_type="FillRecorded",
                payload={"fill": fill.model_dump(mode="json"), "exec_id": report.exec_id,
                         "portfolio_id": order.portfolio_id, "account_id": order.account_id},
                filled_quantity=new_filled,
            )
            if status == OrderStatus.FILLED:
                append_event(conn, self.runtime, event_type="OrderFilled", aggregate_id=order.order_id,
                             payload={"order_id": order.order_id, "filled_quantity": str(updated.filled_quantity),
                                      "portfolio_id": order.portfolio_id, "account_id": order.account_id},
                             correlation_id=order.correlation_id)
        elif report.exec_type == EXEC_CANCELLED:
            self._transition(conn, order, OrderStatus.CANCELLED, event_type="OrderCancelled",
                             payload={"exec_id": report.exec_id, "leaves_quantity": str(report.leaves_quantity),
                                      "portfolio_id": order.portfolio_id, "account_id": order.account_id})
        elif report.exec_type == EXEC_REJECTED:
            self._transition(conn, order, OrderStatus.REJECTED, event_type="OrderRejected",
                             payload={"exec_id": report.exec_id, "reason": report.reject_reason, "origin": "venue",
                                      "portfolio_id": order.portfolio_id, "account_id": order.account_id})
        else:
            raise ValidationFailure(f"unsupported exec_type {report.exec_type!r}")
        return APPLIED

    # -- metrics -------------------------------------------------------------

    def counts(self, conn: Connection) -> Dict[str, int]:
        rows = fetch_all(conn, "SELECT status, COUNT(*) AS n FROM orders GROUP BY status")
        counts = {status.value: 0 for status in OrderStatus}
        for row in rows:
            counts[row["status"]] = int(row["n"])
        fills = fetch_one(conn, "SELECT COUNT(*) AS n FROM fills")
        counts["fills"] = int(fills["n"]) if fills else 0
        return counts


def filled_notional_gbp(fill: Fill) -> Decimal:
    """Fill gross amount; only valid when the settlement currency is GBP."""
    if fill.settlement_currency != "GBP":
        raise ValidationFailure("notional helper only supports GBP-settled fills")
    return fill.gross_amount
