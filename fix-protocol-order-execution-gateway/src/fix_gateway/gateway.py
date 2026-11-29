"""High-level Order Execution Gateway facade integrating FIX Session, OMS, Pre-Trade Controls, and Persistence."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import threading
import time
from typing import Dict, List, Optional
import uuid

from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.observability.trace import ProtocolTracer
from fix_gateway.oms.controls import ControlDecision, PreTradeControlGate
from fix_gateway.oms.models import (
    ControlConfig,
    MarketReferenceSnapshot,
    NewOrderRequest,
    OrderCancelInput,
    OrderRecord,
)
from fix_gateway.oms.state_machine import ApplyResult, OmsStateMachine
from fix_gateway.protocol.constants import MsgType, OrdType, Tag
from fix_gateway.protocol.dictionary import DataDictionary
from fix_gateway.protocol.message import FixMessage, format_utc_timestamp
from fix_gateway.session.engine import FixSessionEngine, SessionConfig
from fix_gateway.storage.sqlite_store import SqliteGatewayStore
from fix_gateway.transport.tcp import FixTcpInitiator
from fix_gateway.transport.tls import TlsConfig


@dataclass(frozen=True)
class OrderSubmitResult:
    accepted: bool
    control_decision: ControlDecision
    order: Optional[OrderRecord]
    fix_message: Optional[FixMessage]


class OrderExecutionGateway:
    """Institutional-style FIX 4.4 initiator gateway with persistent OMS and pre-trade controls."""

    def __init__(
        self,
        host: str,
        port: int,
        sender_comp_id: str,
        target_comp_id: str,
        dictionary: DataDictionary,
        store: SqliteGatewayStore,
        control_config: ControlConfig,
        market_ref: MarketReferenceSnapshot,
        heartbeat_interval_sec: int = 5,
        tls_config: Optional[TlsConfig] = None,
        tracer: Optional[ProtocolTracer] = None,
        metrics: Optional[GatewayMetrics] = None,
    ) -> None:
        self.store = store
        self.metrics = metrics or GatewayMetrics()
        self.tracer = tracer
        self._config_version = control_config.config_version

        session_cfg = SessionConfig(
            sender_comp_id=sender_comp_id,
            target_comp_id=target_comp_id,
            role="initiator",
            heartbeat_interval_sec=heartbeat_interval_sec,
            config_version=control_config.config_version,
        )
        self.session = FixSessionEngine(
            config=session_cfg,
            dictionary=dictionary,
            store=store,
            on_send_bytes=lambda _b: None,
            on_app_message=self._on_app_message,
            tracer=tracer,
            metrics=self.metrics,
        )
        self.oms = OmsStateMachine(
            oms_store=store,
            audit_store=store,
            session_id=self.session.session_id,
            config_version=control_config.config_version,
            metrics=self.metrics,
        )
        self.controls = PreTradeControlGate(
            config=control_config,
            market_ref=market_ref,
            oms_store=store,
        )
        self.transport = FixTcpInitiator(
            host=host,
            port=port,
            session=self.session,
            tls_config=tls_config,
        )

        self._lock = threading.Lock()
        self._pending_submit_ts: Dict[str, float] = {}
        self._events: List[ApplyResult] = []
        self._event_cond = threading.Condition()

    def connect(self, reset_seq_num: bool = False, logon_timeout: float = 5.0) -> bool:
        return self.transport.connect(reset_seq_num=reset_seq_num, logon_timeout=logon_timeout)

    def logout_and_close(self, text: str = "Normal shutdown") -> None:
        self.transport.logout_and_close(text=text)

    def crash_without_logout(self) -> None:
        self.transport.crash_without_logout()

    def submit_order(
        self, req: NewOrderRequest, now_utc: Optional[datetime] = None
    ) -> OrderSubmitResult:
        corr_id = req.correlation_id or f"CORR-{uuid.uuid4().hex[:12]}"
        decision = self.controls.evaluate_new_order(req, now_utc=now_utc)
        if not decision.approved:
            self.metrics.inc(f"controls.rejected.{decision.code}")
            self.store.record_audit_event(
                correlation_id=corr_id,
                session_id=self.session.session_id,
                event_type="PRE_TRADE_CONTROL_REJECT",
                config_version=self._config_version,
                payload={
                    "cl_ord_id": req.cl_ord_id,
                    "symbol": req.symbol,
                    "qty": str(req.order_qty),
                    "price": str(req.price) if req.price is not None else None,
                    "code": decision.code,
                    "reason": decision.reason,
                },
                outcome="BLOCKED",
            )
            return OrderSubmitResult(
                accepted=False,
                control_decision=decision,
                order=None,
                fix_message=None,
            )

        if not self.session.is_logged_on:
            offline_decision = ControlDecision(
                approved=False,
                code="SESSION_NOT_LOGGED_ON",
                reason="Cannot dispatch NewOrderSingle while FIX session is not logged on.",
            )
            return OrderSubmitResult(
                accepted=False,
                control_decision=offline_decision,
                order=None,
                fix_message=None,
            )

        req_with_corr = NewOrderRequest(
            cl_ord_id=req.cl_ord_id,
            symbol=req.symbol,
            side=req.side,
            ord_type=req.ord_type,
            order_qty=req.order_qty,
            currency=req.currency,
            price=req.price,
            time_in_force=req.time_in_force,
            account=req.account,
            correlation_id=corr_id,
        )
        order = self.oms.register_new_order(req_with_corr)

        msg = FixMessage()
        msg.set(Tag.MSG_TYPE, MsgType.NEW_ORDER_SINGLE)
        msg.set(Tag.CL_ORD_ID, order.cl_ord_id)
        if order.account:
            msg.set(Tag.ACCOUNT, order.account)
        msg.set(Tag.HANDL_INST, "1")
        msg.set(Tag.SYMBOL, order.symbol)
        msg.set(Tag.SIDE, order.side)
        msg.set(Tag.TRANSACT_TIME, format_utc_timestamp())
        msg.set(Tag.ORDER_QTY, str(order.order_qty))
        msg.set(Tag.ORD_TYPE, order.ord_type)
        if order.ord_type == OrdType.LIMIT and order.price is not None:
            msg.set(Tag.PRICE, str(order.price))
        msg.set(Tag.CURRENCY, order.currency)
        msg.set(Tag.TIME_IN_FORCE, req.time_in_force)

        with self._lock:
            self._pending_submit_ts[order.cl_ord_id] = time.perf_counter()

        sent = self.session.send_message(msg, correlation_id=order.correlation_id)
        return OrderSubmitResult(
            accepted=True,
            control_decision=decision,
            order=order,
            fix_message=sent,
        )

    def cancel_order(self, cancel: OrderCancelInput) -> FixMessage:
        if not self.session.is_logged_on:
            raise RuntimeError("Cannot dispatch OrderCancelRequest while FIX session is not logged on")
        order = self.oms.register_cancel_request(cancel)
        msg = FixMessage()
        msg.set(Tag.MSG_TYPE, MsgType.ORDER_CANCEL_REQUEST)
        msg.set(Tag.ORIG_CL_ORD_ID, cancel.orig_cl_ord_id)
        msg.set(Tag.CL_ORD_ID, cancel.cl_ord_id)
        if cancel.order_id or order.order_id:
            msg.set(Tag.ORDER_ID, cancel.order_id or order.order_id or "")
        msg.set(Tag.SYMBOL, cancel.symbol)
        msg.set(Tag.SIDE, cancel.side)
        msg.set(Tag.TRANSACT_TIME, format_utc_timestamp())
        msg.set(Tag.ORDER_QTY, str(cancel.order_qty))
        return self.session.send_message(msg, correlation_id=order.correlation_id)

    def wait_for_order_status(
        self, cl_ord_id: str, target_statuses: set[str], timeout: float = 5.0
    ) -> Optional[OrderRecord]:
        deadline = time.monotonic() + timeout
        with self._event_cond:
            while True:
                order = self.store.get_order_by_any_cl_ord_id(cl_ord_id)
                if order is not None and order.ord_status in target_statuses:
                    return order
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return order
                self._event_cond.wait(timeout=min(0.1, remaining))

    def wait_for_event_count(self, min_count: int, timeout: float = 5.0) -> int:
        deadline = time.monotonic() + timeout
        with self._event_cond:
            while len(self._events) < min_count:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._event_cond.wait(timeout=min(0.1, remaining))
            return len(self._events)

    def applied_events(self) -> List[ApplyResult]:
        with self._event_cond:
            return list(self._events)

    def reconcile_orders(self) -> List[OrderRecord]:
        return self.store.list_orders()

    def _on_app_message(self, msg: FixMessage) -> None:
        mtype = msg.msg_type
        result: Optional[ApplyResult] = None
        if mtype == MsgType.EXECUTION_REPORT:
            result = self.oms.apply_execution_report(msg)
            if result.order is not None:
                with self._lock:
                    start_ts = self._pending_submit_ts.pop(result.order.cl_ord_id, None)
                if start_ts is not None:
                    self.metrics.observe_latency_ms((time.perf_counter() - start_ts) * 1000.0)
        elif mtype == MsgType.ORDER_CANCEL_REJECT:
            result = self.oms.apply_cancel_reject(msg)

        if result is not None:
            with self._event_cond:
                self._events.append(result)
                self._event_cond.notify_all()
