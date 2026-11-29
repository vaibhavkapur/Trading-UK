"""UnifiedBrokerGateway — main application service orchestrating routing, safety, outbox, and reconciliation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional
import uuid

from ..adapters.brokers import build_default_fixture_adapters
from ..adapters.engine_bridges import discover_optional_sibling_engines
from ..adapters.storage import GatewayStore, compute_payload_hash
from ..clock import Clock, SystemClock
from ..config import GatewayConfig, load_config
from ..domain.capabilities import CapabilityRegistry
from ..domain.exceptions import (
    AmbiguousOrderError,
    BrokerRejectionError,
    BrokerTransportError,
    ExplicitRoutingRequiredError,
    GatewayError,
    IdempotencyConflictError,
    OrderNotFoundError,
)
from ..domain.models import (
    AuditRecord,
    BrokerId,
    CanonicalOrder,
    Fill,
    Instrument,
    OrderIntent,
    OrderState,
    OutboxEntry,
    OutboxStatus,
    ReconciliationReport,
)
from ..fixtures_loader import LoadedFixtures, load_fixtures
from ..ports.broker import BrokerAdapter, FaultType
from .circuit_breaker import CircuitBreakerRegistry
from .portfolio import PortfolioAggregator
from .pre_trade import PreTradeControlEngine
from .reconciliation import ReconciliationWorker


@dataclass(frozen=True)
class OrderSubmissionResponse:
    """Response returned for every order submission (fresh or idempotently replayed)."""

    order: CanonicalOrder
    fills: List[Fill]
    replayed: bool
    warnings: List[str]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "replayed": self.replayed,
            "order": self.order.to_dict(),
            "fills": [f.to_dict() for f in self.fills],
            "warnings": list(self.warnings),
        }


class UnifiedBrokerGateway:
    """Unified multi-broker execution gateway with fail-closed controls and zero silent failover."""

    def __init__(
        self,
        *,
        config: GatewayConfig,
        fixtures: LoadedFixtures,
        adapters: Optional[Dict[BrokerId, BrokerAdapter]] = None,
        capabilities: Optional[CapabilityRegistry] = None,
        store: Optional[GatewayStore] = None,
        clock: Optional[Clock] = None,
    ) -> None:
        config.validate_safety()
        self.config = config
        self.clock: Clock = clock or SystemClock()
        self.capabilities = capabilities or CapabilityRegistry()
        self.fixtures = fixtures
        self.store = store or GatewayStore(config.sqlite_path)

        if adapters is None:
            ttls = {b: cfg.credential_ttl_seconds for b, cfg in config.brokers.items()}
            self.adapters: Dict[BrokerId, BrokerAdapter] = build_default_fixture_adapters(
                fixtures=fixtures,
                capabilities=self.capabilities,
                clock=self.clock,
                credential_ttls=ttls,
            )
        else:
            self.adapters = dict(adapters)

        self.circuit_breakers = CircuitBreakerRegistry(config.circuit_breaker, self.clock)
        self.pre_trade = PreTradeControlEngine(
            capabilities=self.capabilities,
            instruments=fixtures.instruments,
            fx_rates=fixtures.fx_rates,
            risk_limits=config.risk_limits,
            clock=self.clock,
        )
        self.portfolio = PortfolioAggregator(
            adapters=self.adapters,
            fx_rates=fixtures.fx_rates,
            clock=self.clock,
        )
        self.reconciler = ReconciliationWorker(
            store=self.store,
            adapters=self.adapters,
            config=config.reconciliation,
            config_version=config.config_version,
            clock=self.clock,
            on_broker_healthy=self.circuit_breakers.record_success,
        )

    @classmethod
    def from_config_file(
        cls,
        config_path: Path,
        *,
        clock: Optional[Clock] = None,
        sqlite_path_override: Optional[str] = None,
    ) -> "UnifiedBrokerGateway":
        cfg = load_config(config_path)
        clk: Clock = clock or SystemClock()
        fixtures = load_fixtures(cfg.fixtures_dir, clk)
        store = GatewayStore(sqlite_path_override or cfg.sqlite_path)
        return cls(config=cfg, fixtures=fixtures, store=store, clock=clk)

    def close(self) -> None:
        self.store.close()

    def _audit(
        self,
        *,
        event_type: str,
        outcome: str,
        correlation_id: str,
        broker: Optional[BrokerId] = None,
        order_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
        details: Optional[Dict[str, Any]] = None,
    ) -> None:
        self.store.append_audit(
            AuditRecord(
                audit_id=f"AUD-{uuid.uuid4().hex[:12].upper()}",
                timestamp_utc=self.clock.now_utc(),
                correlation_id=correlation_id,
                config_version=self.config.config_version,
                event_type=event_type,
                broker=broker,
                order_id=order_id,
                idempotency_key=idempotency_key,
                outcome=outcome,
                details=details or {},
            )
        )

    # ---- Order Execution Lifecycle ----

    def submit_order(self, intent: OrderIntent) -> OrderSubmissionResponse:
        now = self.clock.now_utc()
        corr_id = intent.correlation_id or f"CORR-{uuid.uuid4().hex[:10].upper()}"
        payload = intent.canonical_payload()
        payload_hash = compute_payload_hash(payload)

        # 1. Idempotency check BEFORE any validation or broker dispatch
        existing_idem = self.store.get_idempotency(intent.client_id, intent.idempotency_key)
        if existing_idem is not None:
            if existing_idem.payload_hash != payload_hash:
                self._audit(
                    event_type="ORDER_IDEMPOTENCY_CONFLICT",
                    outcome="BLOCKED",
                    correlation_id=corr_id,
                    broker=intent.target_broker,
                    order_id=existing_idem.order_id,
                    idempotency_key=intent.idempotency_key,
                    details={"reason": "Payload mismatch on reused idempotency key"},
                )
                raise IdempotencyConflictError(
                    f"Idempotency key {intent.idempotency_key!r} for client {intent.client_id!r} "
                    f"was already used with a different order payload.",
                    details={"existing_order_id": existing_idem.order_id},
                )

            existing_order = self.store.get_order(existing_idem.order_id)
            assert existing_order is not None

            # Ambiguous order MUST NOT be blindly retried!
            if existing_order.state is OrderState.UNKNOWN:
                self._audit(
                    event_type="ORDER_REPLAY_BLOCKED_UNKNOWN",
                    outcome="BLOCKED",
                    correlation_id=corr_id,
                    broker=existing_order.broker,
                    order_id=existing_order.order_id,
                    idempotency_key=intent.idempotency_key,
                    details={"state": OrderState.UNKNOWN.value},
                )
                raise AmbiguousOrderError(
                    f"Order {existing_order.order_id} on {existing_order.broker.value} is UNKNOWN "
                    f"after an ambiguous transport error; run reconciliation before any retry.",
                    details={"order_id": existing_order.order_id, "broker": existing_order.broker.value},
                )

            existing_fills = self.store.list_fills(order_id=existing_order.order_id)
            self._audit(
                event_type="ORDER_REPLAY_RETURNED",
                outcome="REPLAYED",
                correlation_id=corr_id,
                broker=existing_order.broker,
                order_id=existing_order.order_id,
                idempotency_key=intent.idempotency_key,
                details={"state": existing_order.state.value},
            )
            return OrderSubmissionResponse(
                order=existing_order,
                fills=existing_fills,
                replayed=True,
                warnings=["Idempotent replay: returned original order without re-submitting to broker."],
            )

        # 2. Explicit broker routing gate
        if intent.target_broker is None:
            self._audit(
                event_type="ORDER_VALIDATION_FAILED",
                outcome="REJECTED",
                correlation_id=corr_id,
                idempotency_key=intent.idempotency_key,
                details={"error": "EXPLICIT_BROKER_ROUTING_REQUIRED", "payload": payload},
            )
            raise ExplicitRoutingRequiredError(
                "target_broker must be explicitly provided; implicit routing is forbidden."
            )

        adapter = self.adapters.get(intent.target_broker)
        if adapter is None:
            raise ExplicitRoutingRequiredError(
                f"Broker {intent.target_broker.value!r} is not enabled in this gateway."
            )

        # 3. Pre-trade controls (credentials, capabilities, stale quote, tick/lot, notional, collar)
        try:
            eval_res = self.pre_trade.evaluate(intent, adapter)
        except GatewayError as exc:
            self._audit(
                event_type="ORDER_PRETRADE_BLOCKED",
                outcome="BLOCKED",
                correlation_id=corr_id,
                broker=intent.target_broker,
                idempotency_key=intent.idempotency_key,
                details={"error_code": exc.code, "message": exc.message, "payload": payload},
            )
            raise

        # 4. Per-broker circuit breaker gate (NO cross-broker failover!)
        try:
            self.circuit_breakers.allow_request(intent.target_broker)
        except GatewayError as exc:
            self._audit(
                event_type="ORDER_CIRCUIT_BREAKER_BLOCKED",
                outcome="BLOCKED",
                correlation_id=corr_id,
                broker=intent.target_broker,
                idempotency_key=intent.idempotency_key,
                details={"error_code": exc.code, "message": exc.message},
            )
            raise

        # 5. Persist canonical order + idempotency ledger + transactional outbox atomically
        inst: Instrument = eval_res.instrument
        native_ref = inst.ref_for(intent.target_broker)
        assert native_ref is not None
        cred = adapter.credential_status()
        effective_account_type = intent.account_type or eval_res.capability.default_account_type

        order_id = f"GW-{intent.target_broker.value.upper()}-{uuid.uuid4().hex[:10].upper()}"
        order = CanonicalOrder(
            order_id=order_id,
            client_id=intent.client_id,
            idempotency_key=intent.idempotency_key,
            correlation_id=corr_id,
            config_version=self.config.config_version,
            broker=intent.target_broker,
            account_id=cred.account_id,
            account_type=effective_account_type,
            canonical_symbol=inst.canonical_symbol,
            broker_native_instrument_id=native_ref.native_id,
            product_class=inst.product_class,
            asset_class=inst.asset_class,
            side=intent.side,
            quantity=intent.quantity,
            order_type=intent.order_type,
            time_in_force=intent.time_in_force,
            limit_price=intent.limit_price,
            stop_price=intent.stop_price,
            quote_currency=inst.quote_currency,
            settlement_currency=inst.settlement_currency,
            short_sale=intent.short_sale,
            guaranteed_stop=intent.guaranteed_stop,
            state=OrderState.PENDING_VALIDATION,
            created_at_utc=now,
            updated_at_utc=now,
        )
        order.transition(OrderState.OUTBOX_PENDING, now, reason="Pre-trade controls passed")

        outbox = OutboxEntry(
            outbox_id=f"OBX-{uuid.uuid4().hex[:10].upper()}",
            order_id=order.order_id,
            broker=order.broker,
            idempotency_key=order.idempotency_key,
            correlation_id=corr_id,
            status=OutboxStatus.PENDING,
            attempts=0,
            created_at_utc=now,
            updated_at_utc=now,
        )
        self.store.create_order_with_outbox(order=order, payload_hash=payload_hash, outbox=outbox)

        # 6. Dispatch outbox entry to the explicit target broker
        outbox.attempts += 1
        outbox.status = OutboxStatus.DISPATCHED
        outbox.updated_at_utc = self.clock.now_utc()
        self.store.save_outbox(outbox)

        warnings: List[str] = []
        recorded_fills: List[Fill] = []

        try:
            res = adapter.submit_order(order, inst, eval_res.quote)
        except BrokerTransportError as exc:
            self.circuit_breakers.record_failure(order.broker, exc.message)
            ts = self.clock.now_utc()
            if exc.ambiguous:
                # Ambiguous submission MUST remain UNKNOWN until reconciled — NEVER retry or failover!
                order.transition(OrderState.UNKNOWN, ts, reason=exc.message)
                outbox.status = OutboxStatus.UNKNOWN
                outbox.last_error = exc.message
                outbox.updated_at_utc = ts
                self.store.save_order(order)
                self.store.save_outbox(outbox)
                self._audit(
                    event_type="ORDER_SUBMISSION_AMBIGUOUS",
                    outcome="UNKNOWN",
                    correlation_id=corr_id,
                    broker=order.broker,
                    order_id=order.order_id,
                    idempotency_key=order.idempotency_key,
                    details={"error": exc.message, "reconciliation_required": True},
                )
                return OrderSubmissionResponse(
                    order=order,
                    fills=[],
                    replayed=False,
                    warnings=[
                        "Order submission outcome is UNKNOWN after transport fault. "
                        "Do not retry or fail over to another broker; run reconciliation."
                    ],
                )
            else:
                # Definite pre-acceptance transport failure (e.g. HTTP 503 / 429)
                order.rejection_reason = exc.message
                order.transition(OrderState.REJECTED, ts, reason=exc.message)
                outbox.status = OutboxStatus.REJECTED
                outbox.last_error = exc.message
                outbox.updated_at_utc = ts
                self.store.save_order(order)
                self.store.save_outbox(outbox)
                self._audit(
                    event_type="ORDER_TRANSPORT_REJECTED",
                    outcome="REJECTED",
                    correlation_id=corr_id,
                    broker=order.broker,
                    order_id=order.order_id,
                    idempotency_key=order.idempotency_key,
                    details={"error": exc.message},
                )
                return OrderSubmissionResponse(
                    order=order,
                    fills=[],
                    replayed=False,
                    warnings=[f"Broker transport error (definite non-acceptance): {exc.message}"],
                )
        except BrokerRejectionError as exc:
            # Broker responded cleanly with business rejection -> broker is healthy, order is REJECTED
            self.circuit_breakers.record_success(order.broker)
            ts = self.clock.now_utc()
            order.rejection_reason = exc.message
            order.transition(OrderState.REJECTED, ts, reason=exc.message)
            outbox.status = OutboxStatus.REJECTED
            outbox.last_error = exc.message
            outbox.updated_at_utc = ts
            self.store.save_order(order)
            self.store.save_outbox(outbox)
            self._audit(
                event_type="ORDER_BROKER_REJECTED",
                outcome="REJECTED",
                correlation_id=corr_id,
                broker=order.broker,
                order_id=order.order_id,
                idempotency_key=order.idempotency_key,
                details={"error": exc.message},
            )
            return OrderSubmissionResponse(
                order=order,
                fills=[],
                replayed=False,
                warnings=[exc.message],
            )

        # Success path
        self.circuit_breakers.record_success(order.broker)
        ts = self.clock.now_utc()
        order.broker_order_id = res.broker_order_id

        if res.fills:
            total_qty = Decimal("0")
            weighted_px = Decimal("0")
            for fill in res.fills:
                self.store.record_fill(fill)
                recorded_fills.append(fill)
                total_qty += fill.quantity
                weighted_px += fill.quantity * fill.price
            order.filled_quantity = total_qty
            if total_qty > Decimal("0"):
                order.average_fill_price = (weighted_px / total_qty).quantize(Decimal("0.000001"))

        order.transition(res.state, ts, reason=res.message)
        outbox.status = OutboxStatus.CONFIRMED
        outbox.updated_at_utc = ts
        self.store.save_order(order)
        self.store.save_outbox(outbox)

        self._audit(
            event_type="ORDER_SUBMITTED",
            outcome=order.state.value,
            correlation_id=corr_id,
            broker=order.broker,
            order_id=order.order_id,
            idempotency_key=order.idempotency_key,
            details={
                "broker_order_id": order.broker_order_id,
                "canonical_symbol": order.canonical_symbol,
                "product_class": order.product_class.value,
                "filled_quantity": format(order.filled_quantity, "f"),
                "estimated_notional_gbp": format(eval_res.estimated_notional_gbp, "f"),
            },
        )
        return OrderSubmissionResponse(
            order=order,
            fills=recorded_fills,
            replayed=False,
            warnings=warnings,
        )

    def cancel_order(self, order_id: str, *, correlation_id: Optional[str] = None) -> CanonicalOrder:
        now = self.clock.now_utc()
        corr_id = correlation_id or f"CORR-{uuid.uuid4().hex[:10].upper()}"
        order = self.store.get_order(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order {order_id!r} not found.")
        if order.state is OrderState.UNKNOWN:
            raise AmbiguousOrderError(
                f"Cannot cancel order {order_id} while state is UNKNOWN; reconcile first."
            )
        if order.state not in (OrderState.SUBMITTED, OrderState.PARTIALLY_FILLED):
            return order

        adapter = self.adapters[order.broker]
        order.transition(OrderState.CANCEL_REQUESTED, now, reason="Client cancel requested")
        self.store.save_order(order)

        view = adapter.cancel_order(order)
        ts = self.clock.now_utc()
        order.filled_quantity = view.filled_quantity
        order.average_fill_price = view.average_fill_price
        order.transition(view.state, ts, reason="Cancel confirmed by broker")
        self.store.save_order(order)

        self._audit(
            event_type="ORDER_CANCELLED",
            outcome=order.state.value,
            correlation_id=corr_id,
            broker=order.broker,
            order_id=order.order_id,
            idempotency_key=order.idempotency_key,
            details={"broker_order_id": order.broker_order_id},
        )
        return order

    # ---- Query, Reconciliation & Ops ----

    def get_order(self, order_id: str) -> CanonicalOrder:
        order = self.store.get_order(order_id)
        if order is None:
            raise OrderNotFoundError(f"Order {order_id!r} not found.")
        return order

    def list_orders(
        self,
        *,
        broker: Optional[BrokerId] = None,
        state: Optional[OrderState] = None,
    ) -> List[CanonicalOrder]:
        return self.store.list_orders(broker=broker, state=state)

    def list_capabilities(self) -> List[Dict[str, Any]]:
        now = self.clock.now_utc()
        out: List[Dict[str, Any]] = []
        for cap in self.capabilities.list_all():
            adapter = self.adapters.get(cap.broker)
            cred_dict = adapter.credential_status().to_dict(now) if adapter else None
            out.append(
                {
                    **cap.to_dict(),
                    "credential_status": cred_dict,
                    "circuit_breaker": self.circuit_breakers.snapshot(cap.broker),
                }
            )
        return out

    def list_instruments(self) -> List[Dict[str, Any]]:
        return [
            self.fixtures.instruments[sym].to_dict()
            for sym in sorted(self.fixtures.instruments)
        ]

    def get_portfolio(self) -> Dict[str, Any]:
        return self.portfolio.aggregate()

    def reconcile(
        self,
        *,
        broker: Optional[BrokerId] = None,
        correlation_id: Optional[str] = None,
    ) -> ReconciliationReport:
        return self.reconciler.reconcile(broker=broker, correlation_id=correlation_id)

    def inject_fault(
        self,
        broker: BrokerId,
        fault: FaultType,
        *,
        count: int = 1,
        symbol: Optional[str] = None,
    ) -> Dict[str, Any]:
        adapter = self.adapters[broker]
        adapter.inject_fault(fault, count=count, symbol=symbol)
        self._audit(
            event_type="FAULT_INJECTED",
            outcome="APPLIED",
            correlation_id=f"FAULT-{uuid.uuid4().hex[:8].upper()}",
            broker=broker,
            details={"fault": fault.value, "count": count, "symbol": symbol},
        )
        return {"broker": broker.value, "fault": fault.value, "count": count, "symbol": symbol}

    def clear_faults(self, broker: Optional[BrokerId] = None) -> Dict[str, Any]:
        targets = [broker] if broker is not None else list(self.adapters.keys())
        for b in targets:
            self.adapters[b].clear_faults()
            self.circuit_breakers.reset(b)
        return {"cleared_brokers": [b.value for b in targets]}

    def health_snapshot(self) -> Dict[str, Any]:
        now = self.clock.now_utc()
        return {
            "status": "ok",
            "config_version": self.config.config_version,
            "environment": self.config.environment,
            "allow_live_brokers": self.config.allow_live_brokers,
            "brokers": {
                b.value: {
                    "credential": self.adapters[b].credential_status().to_dict(now),
                    "circuit_breaker": self.circuit_breakers.snapshot(b),
                }
                for b in sorted(self.adapters, key=lambda x: x.value)
            },
            "optional_sibling_engines": [p.to_dict() for p in discover_optional_sibling_engines()],
        }
