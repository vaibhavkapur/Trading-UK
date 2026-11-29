"""Demo order execution and cancellation with explicit ambiguity reconciliation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, Optional

from t212_engine.capabilities import CapabilityMatrix, DEFAULT_CAPABILITIES
from t212_engine.client import Trading212Client
from t212_engine.config import EngineConfig
from t212_engine.domain import (
    BrokerOrder,
    JournalRecord,
    OrderJournalState,
    OrderRequest,
    OrderType,
)
from t212_engine.errors import AmbiguousOrderOutcomeError, BrokerAPIError
from t212_engine.instruments import InstrumentCache
from t212_engine.journal import OrderStateJournal
from t212_engine.money import CurrencyConverter, validate_order
from t212_engine.quotes import QuoteProvider


@dataclass(frozen=True)
class ExecutionResult:
    """Outcome of a validated order submission or ambiguity reconciliation."""

    journal_record: JournalRecord
    broker_order: Optional[BrokerOrder]
    correlation_id: str
    ambiguous_outcome_occurred: bool = False
    reconciled: bool = False
    duplicate_prevented: bool = False
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "correlation_id": self.correlation_id,
            "journal_record": self.journal_record.to_dict(),
            "broker_order": self.broker_order.to_dict() if self.broker_order is not None else None,
            "ambiguous_outcome_occurred": self.ambiguous_outcome_occurred,
            "reconciled": self.reconciled,
            "duplicate_prevented": self.duplicate_prevented,
            "summary": self.summary,
        }


@dataclass(frozen=True)
class CancellationResult:
    """Outcome of an order cancellation request."""

    order_id: int
    correlation_id: str
    cancelled: bool
    reconciled_after_ambiguity: bool = False
    summary: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "order_id": self.order_id,
            "correlation_id": self.correlation_id,
            "cancelled": self.cancelled,
            "reconciled_after_ambiguity": self.reconciled_after_ambiguity,
            "summary": self.summary,
        }


class OrderExecutionEngine:
    """Executes validated demo orders and reconciles ambiguous HTTP outcomes without blind retries."""

    def __init__(
        self,
        *,
        client: Trading212Client,
        instrument_cache: InstrumentCache,
        quote_provider: QuoteProvider,
        journal: OrderStateJournal,
        config: EngineConfig,
        capabilities: CapabilityMatrix = DEFAULT_CAPABILITIES,
        now_utc: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._client = client
        self._instruments = instrument_cache
        self._quotes = quote_provider
        self._journal = journal
        self._config = config
        self._capabilities = capabilities
        self._converter = CurrencyConverter(config.fx_rates_to_gbp)
        self._now_utc = now_utc or (lambda: datetime.now(timezone.utc))

    def submit_order(self, request: OrderRequest) -> ExecutionResult:
        correlation_id = request.correlation_id or f"corr-{uuid.uuid4().hex[:12]}"
        client_order_key = f"ord-{uuid.uuid4().hex[:12]}"

        # 1. Pre-trade validation (capability, instrument, freshness, Decimal currency/qty, risk)
        instrument = self._instruments.get_instrument(request.ticker)
        quote = self._quotes.get_quote(
            request.ticker, max_age_seconds=self._config.max_quote_age_seconds
        )
        account_info = self._client.get_account_info()
        cash = self._client.get_account_cash()
        position = self._client.get_position(request.ticker)

        try:
            validated = validate_order(
                request,
                instrument=instrument,
                quote=quote,
                account_currency=account_info.currency_code,
                cash=cash,
                current_position=position,
                converter=self._converter,
                risk_limits=self._config.risk_limits,
                capabilities=self._capabilities,
            )
        except Exception as exc:
            self._journal.record_audit(
                correlation_id=correlation_id,
                config_version=self._config.config_version,
                event_type="order_validation_failed",
                inputs={"request": request.to_dict(), "quote": quote.to_dict()},
                outcome={"status": "REJECTED_PRE_TRADE", "error": str(exc)},
            )
            raise

        # 2. Persist order intent BEFORE dispatching HTTP POST
        pre_existing_ids = self._journal.known_broker_order_ids()
        for existing_active in self._client.get_orders():
            pre_existing_ids.add(existing_active.order_id)
        for existing_hist in self._client.get_historical_orders():
            pre_existing_ids.add(existing_hist.order_id)

        submitted_at = self._now_utc()
        self._journal.create_order_intent(
            client_order_key=client_order_key,
            correlation_id=correlation_id,
            config_version=self._config.config_version,
            request=request,
        )
        self._journal.record_audit(
            correlation_id=correlation_id,
            config_version=self._config.config_version,
            event_type="order_submit_attempt",
            inputs={
                "client_order_key": client_order_key,
                "request": request.to_dict(),
                "quote": quote.to_dict(),
                "estimated_notional_account": str(validated.estimated_notional_account),
                "account_currency": validated.account_currency,
            },
            outcome={"state": OrderJournalState.PENDING_SUBMIT.value},
        )

        # 3. Dispatch single POST (NEVER blindly retry on timeout / 502 / 503 / 504)
        try:
            broker_order = self._dispatch_order(request)
        except AmbiguousOrderOutcomeError as exc:
            self._journal.update_order_state(
                client_order_key,
                state=OrderJournalState.AMBIGUOUS_OUTCOME,
                last_error=str(exc),
            )
            self._journal.record_audit(
                correlation_id=correlation_id,
                config_version=self._config.config_version,
                event_type="order_ambiguous_outcome",
                inputs={"client_order_key": client_order_key, "request": request.to_dict()},
                outcome={"reason": exc.reason, "error": str(exc), "retry_attempted": False},
            )
            return self.reconcile_ambiguous_order(
                client_order_key=client_order_key,
                submitted_at=submitted_at,
                pre_existing_broker_ids=pre_existing_ids,
            )
        except BrokerAPIError as exc:
            self._journal.update_order_state(
                client_order_key,
                state=OrderJournalState.REJECTED,
                last_error=f"HTTP {exc.status_code}: {exc.body}",
            )
            self._journal.record_audit(
                correlation_id=correlation_id,
                config_version=self._config.config_version,
                event_type="order_broker_rejected",
                inputs={"client_order_key": client_order_key, "request": request.to_dict()},
                outcome={"status_code": exc.status_code, "body": exc.body},
            )
            raise

        # 4. Deterministic broker acceptance
        final_state = (
            OrderJournalState.FILLED
            if broker_order.status == "FILLED"
            else OrderJournalState.SUBMITTED
        )
        record = self._journal.update_order_state(
            client_order_key,
            state=final_state,
            broker_order_id=broker_order.order_id,
        )
        self._journal.record_audit(
            correlation_id=correlation_id,
            config_version=self._config.config_version,
            event_type="order_submitted",
            inputs={"client_order_key": client_order_key, "request": request.to_dict()},
            outcome={"state": final_state.value, "broker_order": broker_order.to_dict()},
        )
        return ExecutionResult(
            journal_record=record,
            broker_order=broker_order,
            correlation_id=correlation_id,
            summary=f"Order {broker_order.order_id} accepted ({final_state.value}).",
        )

    def _dispatch_order(self, request: OrderRequest) -> BrokerOrder:
        if request.order_type == OrderType.MARKET:
            return self._client.place_market_order(
                ticker=request.ticker,
                signed_quantity=request.signed_quantity,
                extended_hours=request.extended_hours,
            )
        if request.order_type == OrderType.LIMIT:
            assert request.limit_price is not None
            return self._client.place_limit_order(
                ticker=request.ticker,
                signed_quantity=request.signed_quantity,
                limit_price=request.limit_price,
                time_validity=request.time_validity.value,
            )
        if request.order_type == OrderType.STOP:
            assert request.stop_price is not None
            return self._client.place_stop_order(
                ticker=request.ticker,
                signed_quantity=request.signed_quantity,
                stop_price=request.stop_price,
                time_validity=request.time_validity.value,
            )
        if request.order_type == OrderType.STOP_LIMIT:
            assert request.limit_price is not None and request.stop_price is not None
            return self._client.place_stop_limit_order(
                ticker=request.ticker,
                signed_quantity=request.signed_quantity,
                limit_price=request.limit_price,
                stop_price=request.stop_price,
                time_validity=request.time_validity.value,
            )
        raise ValueError(f"Unsupported order type: {request.order_type}")

    def reconcile_ambiguous_order(
        self,
        *,
        client_order_key: str,
        submitted_at: datetime,
        pre_existing_broker_ids: Optional[set] = None,
    ) -> ExecutionResult:
        """Query broker active orders & history to determine whether an ambiguous POST committed."""
        record = self._journal.get_order(client_order_key)
        assert record is not None
        known_ids = set(pre_existing_broker_ids or set()) | self._journal.known_broker_order_ids()
        window_start = submitted_at - timedelta(seconds=10)

        # 1. Inspect active orders first
        active_orders = self._client.get_orders()
        for order in active_orders:
            if order.order_id in known_ids:
                continue
            if self._matches_active(record, order, window_start):
                note = (
                    f"Matched broker active order {order.order_id} after ambiguous HTTP outcome; "
                    "duplicate POST suppressed."
                )
                updated = self._journal.update_order_state(
                    client_order_key,
                    state=OrderJournalState.RECONCILED_FOUND,
                    broker_order_id=order.order_id,
                    reconciliation_note=note,
                )
                self._journal.record_audit(
                    correlation_id=record.correlation_id,
                    config_version=self._config.config_version,
                    event_type="order_reconciled_found",
                    inputs={"client_order_key": client_order_key, "source": "active_orders"},
                    outcome={"broker_order": order.to_dict(), "duplicate_prevented": True},
                )
                return ExecutionResult(
                    journal_record=updated,
                    broker_order=order,
                    correlation_id=record.correlation_id,
                    ambiguous_outcome_occurred=True,
                    reconciled=True,
                    duplicate_prevented=True,
                    summary=note,
                )

        # 2. Inspect historical orders (e.g., market order filled immediately before timeout)
        historical_orders = self._client.get_historical_orders()
        for hist in historical_orders:
            if hist.order_id in known_ids:
                continue
            if (
                hist.ticker == record.ticker
                and hist.order_type == record.order_type
                and hist.ordered_quantity == record.signed_quantity
                and hist.date_created >= window_start
            ):
                synthetic_order = BrokerOrder(
                    order_id=hist.order_id,
                    ticker=hist.ticker,
                    order_type=hist.order_type,
                    status=hist.status,
                    quantity=hist.ordered_quantity,
                    filled_quantity=hist.filled_quantity,
                    limit_price=record.limit_price,
                    stop_price=record.stop_price,
                    time_validity=None,
                    creation_time=hist.date_created,
                )
                note = (
                    f"Matched filled/historical broker order {hist.order_id} ({hist.status}) "
                    "after ambiguous HTTP outcome; duplicate POST suppressed."
                )
                updated = self._journal.update_order_state(
                    client_order_key,
                    state=OrderJournalState.RECONCILED_FOUND,
                    broker_order_id=hist.order_id,
                    reconciliation_note=note,
                )
                self._journal.record_audit(
                    correlation_id=record.correlation_id,
                    config_version=self._config.config_version,
                    event_type="order_reconciled_found",
                    inputs={"client_order_key": client_order_key, "source": "history_orders"},
                    outcome={"broker_order": synthetic_order.to_dict(), "duplicate_prevented": True},
                )
                return ExecutionResult(
                    journal_record=updated,
                    broker_order=synthetic_order,
                    correlation_id=record.correlation_id,
                    ambiguous_outcome_occurred=True,
                    reconciled=True,
                    duplicate_prevented=True,
                    summary=note,
                )

        # 3. Confirmed absent from broker — still do NOT auto-retry silently
        note = (
            "Order absent from broker active orders and history after ambiguous HTTP outcome; "
            "marked RECONCILED_NOT_FOUND (no automatic duplicate retry)."
        )
        updated = self._journal.update_order_state(
            client_order_key,
            state=OrderJournalState.RECONCILED_NOT_FOUND,
            reconciliation_note=note,
        )
        self._journal.record_audit(
            correlation_id=record.correlation_id,
            config_version=self._config.config_version,
            event_type="order_reconciled_not_found",
            inputs={"client_order_key": client_order_key},
            outcome={"state": OrderJournalState.RECONCILED_NOT_FOUND.value, "retry_attempted": False},
        )
        return ExecutionResult(
            journal_record=updated,
            broker_order=None,
            correlation_id=record.correlation_id,
            ambiguous_outcome_occurred=True,
            reconciled=True,
            duplicate_prevented=False,
            summary=note,
        )

    def _matches_active(
        self,
        record: JournalRecord,
        order: BrokerOrder,
        window_start: datetime,
    ) -> bool:
        if order.ticker != record.ticker or order.order_type != record.order_type:
            return False
        if order.quantity != record.signed_quantity:
            return False
        if record.limit_price is not None and order.limit_price != record.limit_price:
            return False
        if record.stop_price is not None and order.stop_price != record.stop_price:
            return False
        return order.creation_time >= window_start

    def cancel_order(
        self,
        order_id: int,
        *,
        correlation_id: Optional[str] = None,
    ) -> CancellationResult:
        corr = correlation_id or f"corr-{uuid.uuid4().hex[:12]}"
        self._journal.record_audit(
            correlation_id=corr,
            config_version=self._config.config_version,
            event_type="order_cancel_attempt",
            inputs={"order_id": order_id},
            outcome={"status": "DISPATCHING"},
        )
        try:
            self._client.cancel_order(order_id)
        except AmbiguousOrderOutcomeError as exc:
            # Reconcile whether cancellation actually took effect on broker
            still_active = self._client.get_order(order_id)
            cancelled = still_active is None
            if cancelled:
                self._journal.mark_broker_order_cancelled(
                    order_id, note=f"Verified cancelled after ambiguous HTTP outcome: {exc}"
                )
            self._journal.record_audit(
                correlation_id=corr,
                config_version=self._config.config_version,
                event_type="order_cancel_reconciled",
                inputs={"order_id": order_id},
                outcome={"cancelled": cancelled, "ambiguous_error": str(exc)},
            )
            return CancellationResult(
                order_id=order_id,
                correlation_id=corr,
                cancelled=cancelled,
                reconciled_after_ambiguity=True,
                summary=(
                    f"Order {order_id} confirmed cancelled after ambiguous response."
                    if cancelled
                    else f"Order {order_id} still active after ambiguous cancel response."
                ),
            )

        self._journal.mark_broker_order_cancelled(order_id, note="Cancelled cleanly via API.")
        self._journal.record_audit(
            correlation_id=corr,
            config_version=self._config.config_version,
            event_type="order_cancelled",
            inputs={"order_id": order_id},
            outcome={"cancelled": True},
        )
        return CancellationResult(
            order_id=order_id,
            correlation_id=corr,
            cancelled=True,
            summary=f"Order {order_id} cancelled.",
        )
