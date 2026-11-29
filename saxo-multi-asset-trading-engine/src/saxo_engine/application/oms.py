"""Order Management System (OMS) with precheck, idempotency, and reconciliation-before-retry."""

from __future__ import annotations

from typing import List, Optional

from saxo_engine.application.order_validation import OrderValidator
from saxo_engine.application.reconciliation import PortfolioReconciler
from saxo_engine.application.reference_data import ReferenceDataService
from saxo_engine.audit import AuditRecorder, new_correlation_id
from saxo_engine.config import RiskControlsConfig
from saxo_engine.domain.exceptions import (
    AmbiguousExecutionError,
    OrderValidationError,
)
from saxo_engine.domain.models import (
    FillRecord,
    OrderIntent,
    OrderPrecheckResult,
    OrderRecord,
    OrderStatus,
    ReconciliationReport,
)
from saxo_engine.domain.money import (
    ZERO,
    Clock,
    parse_utc_timestamp,
    to_decimal,
    utc_now,
)
from saxo_engine.ports.broker import SaxoRestPort, StateStorePort


class OrderManagementSystem:
    """Manages order lifecycle, pre-trade validation, safe retries, and broker state sync."""

    def __init__(
        self,
        *,
        validator: OrderValidator,
        reconciler: PortfolioReconciler,
        reference_data: ReferenceDataService,
        rest_port: SaxoRestPort,
        store: StateStorePort,
        risk_controls: RiskControlsConfig,
        clock: Clock = utc_now,
        audit: Optional[AuditRecorder] = None,
    ) -> None:
        self._validator = validator
        self._reconciler = reconciler
        self._ref = reference_data
        self._rest = rest_port
        self._store = store
        self._risk = risk_controls
        self._clock = clock
        self._audit = audit

    def preview_order(
        self, intent: OrderIntent, *, correlation_id: Optional[str] = None
    ) -> OrderPrecheckResult:
        corr_id = correlation_id or intent.correlation_id or new_correlation_id("preview")
        return self._validator.validate_and_precheck(intent, correlation_id=corr_id)

    def submit_order(
        self, intent: OrderIntent, *, correlation_id: Optional[str] = None
    ) -> OrderRecord:
        """Validate, precheck, and submit an order with idempotency and ambiguous-retry protection."""
        corr_id = correlation_id or intent.correlation_id or new_correlation_id("ord")
        ext_ref = intent.external_reference or new_correlation_id("extref")
        now = self._clock()

        # Idempotency & reconciliation-before-retry guard
        existing = self._store.get_order_by_external_ref(ext_ref)
        if existing is not None:
            if existing.requires_reconciliation or existing.status == OrderStatus.AMBIGUOUS_PENDING_RECON:
                if self._risk.require_reconciliation_before_retry:
                    if self._audit:
                        self._audit.record(
                            correlation_id=corr_id,
                            event_type="ORDER_RETRY_BLOCKED",
                            outcome="BLOCKED_PENDING_RECONCILIATION",
                            payload={
                                "external_reference": ext_ref,
                                "account_key": existing.account_key,
                                "status": existing.status.value,
                            },
                        )
                    raise AmbiguousExecutionError(
                        f"Retry blocked for {ext_ref}: prior submission is in "
                        f"{existing.status.value}; reconcile account {existing.account_key} "
                        "with broker before retrying",
                        correlation_id=corr_id,
                    )
            if existing.status in {
                OrderStatus.WORKING,
                OrderStatus.PARTIALLY_FILLED,
                OrderStatus.FILLED,
            }:
                return existing

        normalized_intent = OrderIntent(
            account_key=intent.account_key,
            instrument_key=intent.instrument_key,
            side=intent.side,
            quantity=intent.quantity,
            order_type=intent.order_type,
            duration=intent.duration,
            limit_price=intent.limit_price,
            stop_price=intent.stop_price,
            external_reference=ext_ref,
            correlation_id=corr_id,
            allow_synthetic_quote_execution=intent.allow_synthetic_quote_execution,
        )

        record = OrderRecord(
            external_reference=ext_ref,
            correlation_id=corr_id,
            account_key=normalized_intent.account_key,
            instrument_key=normalized_intent.instrument_key,
            side=normalized_intent.side,
            quantity=normalized_intent.quantity,
            order_type=normalized_intent.order_type,
            duration=normalized_intent.duration,
            limit_price=normalized_intent.limit_price,
            stop_price=normalized_intent.stop_price,
            status=OrderStatus.PENDING_VALIDATION,
            created_at_utc=now,
            updated_at_utc=now,
        )

        try:
            precheck = self._validator.validate_and_precheck(
                normalized_intent, correlation_id=corr_id
            )
        except OrderValidationError as exc:
            record.status = OrderStatus.REJECTED
            record.rejection_reason = str(exc)
            record.updated_at_utc = self._clock()
            self._store.save_order(record)
            raise

        record.status = OrderStatus.PRECHECKED
        record.mapped_payload = precheck.mapped_payload
        record.updated_at_utc = self._clock()
        self._store.save_order(record)

        assert precheck.mapped_payload is not None
        try:
            broker_resp = self._rest.place_order(precheck.mapped_payload, correlation_id=corr_id)
        except AmbiguousExecutionError as exc:
            record.status = OrderStatus.AMBIGUOUS_PENDING_RECON
            record.requires_reconciliation = True
            record.rejection_reason = str(exc)
            record.updated_at_utc = self._clock()
            self._store.save_order(record)
            if self._audit:
                self._audit.record(
                    correlation_id=corr_id,
                    event_type="ORDER_SUBMIT_AMBIGUOUS",
                    outcome="RECONCILIATION_REQUIRED",
                    payload={
                        "external_reference": ext_ref,
                        "account_key": record.account_key,
                        "instrument": record.instrument_key.canonical_id,
                        "error": str(exc),
                    },
                )
            raise

        record.broker_order_id = str(broker_resp["OrderId"])
        record.status = OrderStatus(broker_resp["Status"])
        record.filled_quantity = to_decimal(
            broker_resp.get("FilledAmount", "0"), field_name="FilledAmount"
        )
        record.average_fill_price = (
            to_decimal(broker_resp["AverageFillPrice"], field_name="AverageFillPrice")
            if broker_resp.get("AverageFillPrice") is not None
            else None
        )
        record.updated_at_utc = self._clock()
        self._store.save_order(record)

        if record.filled_quantity > ZERO and record.average_fill_price is not None:
            details = self._ref.resolve_instrument(
                record.instrument_key.uic,
                record.instrument_key.asset_type.value,
                correlation_id=corr_id,
            )
            fill = FillRecord(
                fill_id=f"fill-{record.broker_order_id}",
                broker_order_id=record.broker_order_id,
                external_reference=ext_ref,
                account_key=record.account_key,
                instrument_key=record.instrument_key,
                side=record.side,
                quantity=record.filled_quantity,
                price=record.average_fill_price,
                currency=details.currency,
                commission_gbp=to_decimal(
                    broker_resp.get("CommissionGbp", "0.00"), field_name="CommissionGbp"
                ),
                executed_at_utc=parse_utc_timestamp(broker_resp["UpdatedAtUtc"]),
            )
            self._store.save_fill(fill)

        if self._audit:
            self._audit.record(
                correlation_id=corr_id,
                event_type="ORDER_SUBMITTED",
                outcome=record.status.value,
                payload=record.to_dict(),
            )

        return record

    def cancel_order(
        self, external_reference: str, *, correlation_id: Optional[str] = None
    ) -> OrderRecord:
        corr_id = correlation_id or new_correlation_id("cancel")
        record = self._store.get_order_by_external_ref(external_reference)
        if record is None or record.broker_order_id is None:
            raise OrderValidationError(
                f"Cannot cancel unknown or unsubmitted order {external_reference!r}",
                correlation_id=corr_id,
            )
        resp = self._rest.cancel_order(
            record.account_key, record.broker_order_id, correlation_id=corr_id
        )
        record.status = OrderStatus(resp["Status"])
        record.updated_at_utc = self._clock()
        self._store.save_order(record)
        if self._audit:
            self._audit.record(
                correlation_id=corr_id,
                event_type="ORDER_CANCELLED",
                outcome=record.status.value,
                payload=record.to_dict(),
            )
        return record

    def reconcile_account(
        self, account_key: str, *, correlation_id: Optional[str] = None
    ) -> ReconciliationReport:
        return self._reconciler.reconcile_account(account_key, correlation_id=correlation_id)

    def list_orders(self, account_key: Optional[str] = None) -> List[OrderRecord]:
        return self._store.list_orders(account_key=account_key)

    def list_fills(self, account_key: Optional[str] = None) -> List[FillRecord]:
        return self._store.list_fills(account_key=account_key)
