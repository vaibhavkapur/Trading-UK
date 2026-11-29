"""Order Management System (OMS) with idempotency, execution deduplication, and uncertain-submission reconciliation."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Set, Tuple

from ib_engine.clock import Clock, SystemClock
from ib_engine.journal import ExecutionJournal
from ib_engine.models import (
    ACTIVE_ORDER_STATUSES,
    TERMINAL_ORDER_STATUSES,
    BrokerOpenOrder,
    CommissionRecord,
    ContractSpec,
    ExecutionReport,
    OrderIntent,
    OrderRecord,
    OrderStatus,
    quantize_money,
)


class DuplicateIntentError(RuntimeError):
    """Raised when attempting to resubmit an intent_id that is already active, uncertain, or filled."""


class UncertainSubmissionError(RuntimeError):
    """Raised when attempting to retry an order before broker reconciliation completes."""


class OrderNotFoundError(KeyError):
    """Raised when looking up an unknown order_id or intent_id."""


class OrderManagementSystem:
    """Tracks order lifecycles, deduplicates executions by exec_id, and reconciles uncertain submissions."""

    def __init__(
        self,
        *,
        client_id: int,
        config_version: str,
        journal: ExecutionJournal,
        clock: Optional[Clock] = None,
    ) -> None:
        self._client_id = client_id
        self._config_version = config_version
        self._journal = journal
        self._clock = clock or SystemClock()

        self._orders_by_intent: Dict[str, OrderRecord] = {}
        self._orders_by_id: Dict[int, OrderRecord] = {}
        self._seen_exec_ids: Set[str] = set()
        self._comm_applied_exec_ids: Set[str] = set()
        self._executions: Dict[str, ExecutionReport] = {}
        self._order_fill_notional_quote: Dict[int, Decimal] = {}
        self._order_fill_notional_settlement: Dict[int, Decimal] = {}

        self.duplicate_executions_suppressed = 0
        self.duplicate_submissions_blocked = 0

    def get_by_intent(self, intent_id: str) -> Optional[OrderRecord]:
        return self._orders_by_intent.get(intent_id)

    def get_by_order_id(self, order_id: int) -> Optional[OrderRecord]:
        return self._orders_by_id.get(order_id)

    def all_orders(self) -> List[OrderRecord]:
        return list(self._orders_by_intent.values())

    def open_orders(self) -> List[OrderRecord]:
        return [o for o in self._orders_by_intent.values() if o.status in ACTIVE_ORDER_STATUSES]

    def uncertain_orders(self) -> List[OrderRecord]:
        return [o for o in self._orders_by_intent.values() if o.status == OrderStatus.SUBMIT_UNCERTAIN]

    def all_executions(self) -> List[ExecutionReport]:
        return list(self._executions.values())

    def check_intent_submittable(self, intent_id: str) -> None:
        """Guard against duplicate submissions or premature retries of uncertain orders."""
        existing = self._orders_by_intent.get(intent_id)
        if existing is None:
            return
        if existing.status == OrderStatus.SUBMIT_UNCERTAIN:
            self.duplicate_submissions_blocked += 1
            raise UncertainSubmissionError(
                f"Intent {intent_id!r} (orderId={existing.order_id}) is SUBMIT_UNCERTAIN; "
                "reconcile with broker before any retry."
            )
        if existing.status in ACTIVE_ORDER_STATUSES or existing.status == OrderStatus.FILLED:
            self.duplicate_submissions_blocked += 1
            raise DuplicateIntentError(
                f"Intent {intent_id!r} already exists in state {existing.status.value} (orderId={existing.order_id})."
            )

    def record_rejected_intent(
        self,
        intent: OrderIntent,
        contract: Optional[ContractSpec],
        reason: str,
    ) -> OrderRecord:
        now = self._clock.now()
        rec = OrderRecord(
            intent_id=intent.intent_id,
            correlation_id=intent.correlation_id,
            config_version=self._config_version,
            order_id=None,
            client_id=self._client_id,
            contract=contract,
            side=intent.side,
            order_type=intent.order_type,
            quantity=intent.quantity,
            limit_price=intent.limit_price,
            tif=intent.tif,
            status=OrderStatus.RISK_REJECTED,
            filled_qty=Decimal("0"),
            remaining_qty=Decimal("0"),
            cancelled_qty=Decimal("0"),
            last_reason=reason,
            created_at=now,
            updated_at=now,
            submission_attempts=0,
        )
        self._orders_by_intent[intent.intent_id] = rec
        self._journal.upsert_order(rec)
        self._journal.record_event("order_risk_rejected", rec.to_dict(), correlation_id=intent.correlation_id)
        return rec

    def register_pending_order(
        self,
        intent: OrderIntent,
        contract: ContractSpec,
        order_id: int,
    ) -> OrderRecord:
        self.check_intent_submittable(intent.intent_id)
        now = self._clock.now()
        prior = self._orders_by_intent.get(intent.intent_id)
        attempts = (prior.submission_attempts if prior else 0) + 1

        rec = OrderRecord(
            intent_id=intent.intent_id,
            correlation_id=intent.correlation_id,
            config_version=self._config_version,
            order_id=order_id,
            client_id=self._client_id,
            contract=contract,
            side=intent.side,
            order_type=intent.order_type,
            quantity=intent.quantity,
            limit_price=intent.limit_price,
            tif=intent.tif,
            status=OrderStatus.PENDING_SUBMIT,
            filled_qty=Decimal("0"),
            remaining_qty=intent.quantity,
            cancelled_qty=Decimal("0"),
            created_at=prior.created_at if prior else now,
            updated_at=now,
            submission_attempts=attempts,
        )
        self._orders_by_intent[intent.intent_id] = rec
        self._orders_by_id[order_id] = rec
        self._journal.upsert_order(rec)
        self._journal.record_event("order_pending_submit", rec.to_dict(), correlation_id=intent.correlation_id)
        return rec

    def mark_order_uncertain(self, order_id: int, reason: str) -> Optional[OrderRecord]:
        rec = self._orders_by_id.get(order_id)
        if rec is None or rec.status in TERMINAL_ORDER_STATUSES:
            return rec
        if rec.status == OrderStatus.PENDING_SUBMIT:
            rec.status = OrderStatus.SUBMIT_UNCERTAIN
            rec.last_reason = reason
            rec.updated_at = self._clock.now()
            self._journal.upsert_order(rec)
            self._journal.record_event(
                "order_submit_uncertain",
                {"order_id": order_id, "intent_id": rec.intent_id, "reason": reason},
                correlation_id=rec.correlation_id,
            )
        return rec

    def mark_all_pending_uncertain(self, reason: str) -> List[OrderRecord]:
        """Called on disconnect: marks unacknowledged PENDING_SUBMIT orders as SUBMIT_UNCERTAIN."""
        affected: List[OrderRecord] = []
        for rec in self._orders_by_intent.values():
            if rec.status == OrderStatus.PENDING_SUBMIT and rec.order_id is not None:
                self.mark_order_uncertain(rec.order_id, reason)
                affected.append(rec)
        return affected

    def mark_pending_cancel(self, order_id: int) -> OrderRecord:
        rec = self._orders_by_id.get(order_id)
        if rec is None:
            raise OrderNotFoundError(f"Unknown order_id={order_id}")
        if rec.status in TERMINAL_ORDER_STATUSES:
            return rec
        rec.status = OrderStatus.PENDING_CANCEL
        rec.updated_at = self._clock.now()
        self._journal.upsert_order(rec)
        self._journal.record_event(
            "order_pending_cancel",
            {"order_id": order_id, "intent_id": rec.intent_id},
            correlation_id=rec.correlation_id,
        )
        return rec

    def on_open_order(self, open_order: BrokerOpenOrder) -> Optional[OrderRecord]:
        rec = self._orders_by_id.get(open_order.order_id)
        if rec is None and open_order.order_ref:
            rec = self._orders_by_intent.get(open_order.order_ref)
            if rec is not None:
                rec.order_id = open_order.order_id
                self._orders_by_id[open_order.order_id] = rec
        if rec is None:
            return None

        rec.perm_id = open_order.perm_id
        if rec.status in (OrderStatus.PENDING_SUBMIT, OrderStatus.SUBMIT_UNCERTAIN):
            rec.status = open_order.status
            rec.filled_qty = max(rec.filled_qty, open_order.filled_qty)
            rec.remaining_qty = open_order.remaining_qty
            rec.last_reason = "Confirmed via broker openOrder"
            rec.updated_at = self._clock.now()
            self._journal.upsert_order(rec)
            self._journal.record_event(
                "order_confirmed_open",
                rec.to_dict(),
                correlation_id=rec.correlation_id,
            )
        return rec

    def on_order_status(
        self,
        *,
        order_id: int,
        status: OrderStatus,
        filled: Decimal,
        remaining: Decimal,
        avg_fill_price_quote: Decimal,
        perm_id: int,
        reason: str = "",
    ) -> Optional[OrderRecord]:
        rec = self._orders_by_id.get(order_id)
        if rec is None:
            return None

        if perm_id:
            rec.perm_id = perm_id

        # Prevent stale/out-of-order status from regressing a terminal filled/cancelled state
        if rec.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED):
            return rec

        rec.filled_qty = max(rec.filled_qty, filled)
        if status == OrderStatus.CANCELLED:
            rec.remaining_qty = Decimal("0")
            rec.cancelled_qty = rec.quantity - rec.filled_qty
        elif status == OrderStatus.REJECTED:
            rec.remaining_qty = Decimal("0")
            rec.cancelled_qty = rec.quantity - rec.filled_qty
        elif status == OrderStatus.FILLED:
            rec.filled_qty = rec.quantity
            rec.remaining_qty = Decimal("0")
            rec.cancelled_qty = Decimal("0")
        else:
            rec.remaining_qty = remaining

        if avg_fill_price_quote > 0:
            rec.avg_fill_price_quote = avg_fill_price_quote
            if rec.contract is not None:
                rec.avg_fill_price_settlement = rec.contract.quote_to_settlement_price(avg_fill_price_quote)

        rec.status = status
        if reason:
            rec.last_reason = reason
        rec.updated_at = self._clock.now()
        self._journal.upsert_order(rec)
        self._journal.record_event(
            "order_status_updated",
            rec.to_dict(),
            correlation_id=rec.correlation_id,
        )
        return rec

    def on_execution(self, execution: ExecutionReport) -> Tuple[bool, Optional[OrderRecord]]:
        """Process an execution report idempotently by exec_id.

        Returns (is_new, order_record). Duplicate exec_ids are suppressed.
        """
        if execution.exec_id in self._seen_exec_ids or self._journal.has_execution(execution.exec_id):
            self.duplicate_executions_suppressed += 1
            self._journal.record_event(
                "duplicate_execution_suppressed",
                {"exec_id": execution.exec_id, "order_id": execution.order_id},
                correlation_id=execution.order_ref or "system",
            )
            return False, self._orders_by_id.get(execution.order_id)

        inserted = self._journal.record_execution(execution)
        if not inserted:
            self.duplicate_executions_suppressed += 1
            return False, self._orders_by_id.get(execution.order_id)

        self._seen_exec_ids.add(execution.exec_id)
        self._executions[execution.exec_id] = execution

        rec = self._orders_by_id.get(execution.order_id)
        if rec is None and execution.order_ref:
            rec = self._orders_by_intent.get(execution.order_ref)
            if rec is not None:
                rec.order_id = execution.order_id
                self._orders_by_id[execution.order_id] = rec

        if rec is not None:
            rec.perm_id = execution.perm_id or rec.perm_id
            prev_quote_notional = self._order_fill_notional_quote.get(execution.order_id, Decimal("0"))
            prev_settle_notional = self._order_fill_notional_settlement.get(execution.order_id, Decimal("0"))

            new_quote_notional = prev_quote_notional + (execution.shares * execution.price_quote)
            new_settle_notional = prev_settle_notional + (execution.shares * execution.price_settlement)
            self._order_fill_notional_quote[execution.order_id] = new_quote_notional
            self._order_fill_notional_settlement[execution.order_id] = new_settle_notional

            rec.filled_qty = rec.filled_qty + execution.shares
            rec.remaining_qty = max(Decimal("0"), rec.quantity - rec.filled_qty)
            if rec.filled_qty > 0:
                rec.avg_fill_price_quote = (new_quote_notional / rec.filled_qty).quantize(
                    Decimal("0.000001"), rounding=ROUND_HALF_UP
                )
                rec.avg_fill_price_settlement = (new_settle_notional / rec.filled_qty).quantize(
                    Decimal("0.000001"), rounding=ROUND_HALF_UP
                )

            if rec.remaining_qty == 0:
                rec.status = OrderStatus.FILLED
            elif rec.status != OrderStatus.CANCELLED:
                rec.status = OrderStatus.PARTIALLY_FILLED

            rec.updated_at = self._clock.now()
            self._journal.upsert_order(rec)
            self._journal.record_event(
                "execution_recorded",
                execution.to_dict(),
                correlation_id=rec.correlation_id,
            )
        return True, rec

    def on_commission(self, report: CommissionRecord) -> bool:
        """Apply commission and tax once per exec_id. Returns True if newly applied."""
        if report.exec_id in self._comm_applied_exec_ids:
            return False
        execution = self._executions.get(report.exec_id)
        if execution is None:
            return False
        self._comm_applied_exec_ids.add(report.exec_id)
        self._journal.update_execution_fees(
            report.exec_id,
            str(quantize_money(report.commission)),
            str(quantize_money(report.tax)),
            report.currency,
        )
        rec = self._orders_by_id.get(execution.order_id)
        if rec is not None:
            rec.total_commission = quantize_money(rec.total_commission + report.commission)
            rec.total_tax = quantize_money(rec.total_tax + report.tax)
            rec.updated_at = self._clock.now()
            self._journal.upsert_order(rec)
            self._journal.record_event(
                "commission_recorded",
                {
                    "exec_id": report.exec_id,
                    "order_id": execution.order_id,
                    "commission": str(quantize_money(report.commission)),
                    "tax": str(quantize_money(report.tax)),
                    "currency": report.currency,
                },
                correlation_id=rec.correlation_id,
            )
        return True

    def reconcile_uncertain_orders(
        self,
        broker_open_orders: List[BrokerOpenOrder],
        broker_executions: List[ExecutionReport],
    ) -> Dict[str, List[str]]:
        """Resolve SUBMIT_UNCERTAIN orders after reconnect using authoritative broker snapshots."""
        open_by_id = {o.order_id: o for o in broker_open_orders}
        open_by_ref = {o.order_ref: o for o in broker_open_orders if o.order_ref}
        exec_order_ids = {e.order_id for e in broker_executions}
        exec_order_refs = {e.order_ref for e in broker_executions if e.order_ref}

        recovered: List[str] = []
        failed_unconfirmed: List[str] = []

        for rec in list(self._orders_by_intent.values()):
            if rec.status != OrderStatus.SUBMIT_UNCERTAIN:
                continue

            matched_open = (
                open_by_id.get(rec.order_id) if rec.order_id is not None else None
            ) or open_by_ref.get(rec.intent_id)
            has_exec = (rec.order_id in exec_order_ids) or (rec.intent_id in exec_order_refs)

            if matched_open is not None:
                self.on_open_order(matched_open)
                recovered.append(rec.intent_id)
            elif has_exec:
                # Execution already handled or will be handled via execDetails; mark recovered
                if rec.remaining_qty == 0 and rec.filled_qty >= rec.quantity:
                    rec.status = OrderStatus.FILLED
                else:
                    rec.status = OrderStatus.PARTIALLY_FILLED
                rec.last_reason = "Confirmed via broker execDetails"
                rec.updated_at = self._clock.now()
                self._journal.upsert_order(rec)
                recovered.append(rec.intent_id)
            else:
                rec.status = OrderStatus.FAILED_SUBMISSION
                rec.remaining_qty = Decimal("0")
                rec.last_reason = "Not found on broker during post-reconnect reconciliation; safe to retry"
                rec.updated_at = self._clock.now()
                self._journal.upsert_order(rec)
                self._journal.record_event(
                    "order_submission_unconfirmed",
                    {"intent_id": rec.intent_id, "order_id": rec.order_id},
                    correlation_id=rec.correlation_id,
                )
                failed_unconfirmed.append(rec.intent_id)

        return {"recovered": recovered, "failed_unconfirmed": failed_unconfirmed}
