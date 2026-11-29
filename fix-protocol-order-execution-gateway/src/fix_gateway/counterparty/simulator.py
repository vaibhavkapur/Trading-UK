"""Deterministic mock FIX 4.4 counterparty / venue simulator with fault injection hooks."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
import json
from pathlib import Path
import threading
from typing import Any, Dict, List, Optional, Set

from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.observability.trace import ProtocolTracer
from fix_gateway.oms.models import quantize_price, quantize_qty
from fix_gateway.protocol.constants import (
    CxlRejReason,
    CxlRejResponseTo,
    ExecType,
    MsgType,
    OrdRejReason,
    OrdStatus,
    OrdType,
    Tag,
)
from fix_gateway.protocol.dictionary import DataDictionary
from fix_gateway.protocol.message import FixMessage, format_utc_timestamp
from fix_gateway.session.engine import FixSessionEngine, SessionConfig
from fix_gateway.storage.sqlite_store import SqliteGatewayStore
from fix_gateway.transport.tcp import FixTcpAcceptor
from fix_gateway.transport.tls import TlsConfig


@dataclass
class VenueOrderState:
    order_id: str
    cl_ord_id: str
    symbol: str
    side: str
    ord_type: str
    currency: str
    order_qty: Decimal
    price: Decimal
    cum_qty: Decimal
    leaves_qty: Decimal
    avg_px: Decimal
    ord_status: str


class MockCounterparty:
    """Simulated FIX 4.4 exchange/counterparty acceptor with deterministic rules & fault injection."""

    def __init__(
        self,
        host: str,
        port: int,
        sender_comp_id: str,
        target_comp_id: str,
        dictionary: DataDictionary,
        store: SqliteGatewayStore,
        venue_rules: Optional[Dict[str, Any]] = None,
        reference_prices: Optional[Dict[str, Decimal]] = None,
        heartbeat_interval_sec: int = 5,
        config_version: str = "1.0.0-local-sim",
        tls_config: Optional[TlsConfig] = None,
        tracer: Optional[ProtocolTracer] = None,
        metrics: Optional[GatewayMetrics] = None,
    ) -> None:
        self._store = store
        self._venue_rules = venue_rules or {}
        self._reference_prices = reference_prices or {}
        self._metrics = metrics or GatewayMetrics()
        self._tracer = tracer
        self._lock = threading.RLock()
        self._orders: Dict[str, VenueOrderState] = {}
        self._exec_counter = 0
        self._order_counter = 0
        self._sent_exec_reports: Dict[str, FixMessage] = {}
        self._drop_next_outbound_count = 0
        self._drop_specific_seqs: Set[int] = set()

        session_cfg = SessionConfig(
            sender_comp_id=sender_comp_id,
            target_comp_id=target_comp_id,
            role="acceptor",
            heartbeat_interval_sec=heartbeat_interval_sec,
            config_version=config_version,
        )
        self.session = FixSessionEngine(
            config=session_cfg,
            dictionary=dictionary,
            store=store,
            on_send_bytes=lambda _b: None,
            on_app_message=self._on_app_message,
            tracer=tracer,
            metrics=self._metrics,
        )
        self._restore_counters_from_store()
        self.session.outbound_wire_filter = self._wire_filter

        self.acceptor = FixTcpAcceptor(
            host=host,
            port=port,
            session=self.session,
            tls_config=tls_config,
        )

    @classmethod
    def load_rules_from_fixture(cls, path: Path) -> Dict[str, Any]:
        data = json.loads(path.read_text(encoding="utf-8"))
        return dict(data.get("venue_rules", {}))

    @property
    def port(self) -> int:
        return self.acceptor.port

    def start(self) -> None:
        self.acceptor.start()

    def stop(self) -> None:
        self.acceptor.stop()

    # ---- Fault injection controls for testing & demo ----

    def drop_next_outbound_messages(self, count: int) -> None:
        with self._lock:
            self._drop_next_outbound_count += count

    def drop_outbound_seq(self, seq_num: int) -> None:
        with self._lock:
            self._drop_specific_seqs.add(seq_num)

    def _wire_filter(self, _msg: FixMessage, seq: int) -> bool:
        with self._lock:
            if seq in self._drop_specific_seqs:
                self._drop_specific_seqs.remove(seq)
                return False
            if self._drop_next_outbound_count > 0:
                self._drop_next_outbound_count -= 1
                return False
            return True

    def resend_duplicate_execution_as_new_seq(self, exec_id: str) -> Optional[FixMessage]:
        """Inject an application-level duplicate ExecutionReport (same ExecID, fresh MsgSeqNum)."""
        with self._lock:
            orig = self._sent_exec_reports.get(exec_id)
            if orig is None:
                return None
            dup = orig.clone()
            dup.remove(Tag.MSG_SEQ_NUM)
            dup.remove(Tag.SENDING_TIME)
            dup.remove(Tag.BODY_LENGTH)
            dup.remove(Tag.CHECKSUM)
            dup.remove(Tag.POSS_DUP_FLAG)
            dup.remove(Tag.ORIG_SENDING_TIME)
            return self.session.send_message(dup, correlation_id=dup.get(Tag.CL_ORD_ID))

    def emit_execution_for_resting_order(
        self, cl_ord_id: str, fill_qty: Decimal, fill_px: Decimal
    ) -> Optional[FixMessage]:
        """Emit a fill on a resting order (works even while initiator is disconnected, testing recovery)."""
        with self._lock:
            st = self._orders.get(cl_ord_id)
            if st is None or st.leaves_qty <= Decimal("0"):
                return None
            actual_qty = min(fill_qty, st.leaves_qty)
            return self._apply_fill_and_send(st, actual_qty, fill_px)

    def get_sent_exec_ids(self) -> List[str]:
        with self._lock:
            return list(self._sent_exec_reports.keys())

    # ---- FIX application message handling ----

    def _restore_counters_from_store(self) -> None:
        """Resume monotonic ExecID and OrderID counters across counterparty restarts."""
        prior = self._store.get_outbound_messages(self.session.session_id, 1, 0)
        for rec in prior:
            if rec.msg_type != MsgType.EXECUTION_REPORT:
                continue
            try:
                msg = FixMessage.decode(rec.raw_message, validate_framing=False)
            except Exception:
                continue
            exec_id = msg.get(Tag.EXEC_ID, "")
            if exec_id.startswith("EXEC-") and exec_id[5:].isdigit():
                self._exec_counter = max(self._exec_counter, int(exec_id[5:]))
                self._sent_exec_reports[exec_id] = msg
            order_id = msg.get(Tag.ORDER_ID, "")
            if order_id.startswith("VENUE-ORD-") and order_id[10:].isdigit():
                self._order_counter = max(self._order_counter, int(order_id[10:]))

    def _next_order_id(self) -> str:
        self._order_counter += 1
        return f"VENUE-ORD-{self._order_counter:06d}"

    def _next_exec_id(self) -> str:
        self._exec_counter += 1
        return f"EXEC-{self._exec_counter:06d}"

    def _on_app_message(self, msg: FixMessage) -> None:
        mtype = msg.msg_type
        if mtype == MsgType.NEW_ORDER_SINGLE:
            self._handle_new_order(msg)
        elif mtype == MsgType.ORDER_CANCEL_REQUEST:
            self._handle_cancel_request(msg)

    def _handle_new_order(self, msg: FixMessage) -> None:
        with self._lock:
            cl_ord_id = msg.get(Tag.CL_ORD_ID, "")
            symbol = msg.get(Tag.SYMBOL, "")
            side = msg.get(Tag.SIDE, "1")
            ord_type = msg.get(Tag.ORD_TYPE, OrdType.LIMIT)
            currency = msg.get(Tag.CURRENCY, "GBP")
            order_qty = quantize_qty(msg.get_decimal(Tag.ORDER_QTY, Decimal("0")) or Decimal("0"))
            price = msg.get_decimal(Tag.PRICE)
            if price is None:
                price = self._reference_prices.get(symbol, Decimal("10.00"))
            price = quantize_price(price)

            if cl_ord_id in self._orders:
                self._send_order_reject(
                    cl_ord_id=cl_ord_id,
                    symbol=symbol,
                    side=side,
                    order_qty=order_qty,
                    currency=currency,
                    reason=OrdRejReason.DUPLICATE_ORDER,
                    text=f"Duplicate ClOrdID {cl_ord_id}",
                )
                return

            if order_qty <= Decimal("0"):
                self._send_order_reject(
                    cl_ord_id=cl_ord_id,
                    symbol=symbol,
                    side=side,
                    order_qty=order_qty,
                    currency=currency,
                    reason=OrdRejReason.INCORRECT_QUANTITY,
                    text="OrderQty must be > 0",
                )
                return

            rule = self._venue_rules.get(symbol, {"mode": "rest_open"})
            mode = rule.get("mode", "rest_open")

            if mode == "reject":
                self._send_order_reject(
                    cl_ord_id=cl_ord_id,
                    symbol=symbol,
                    side=side,
                    order_qty=order_qty,
                    currency=currency,
                    reason=OrdRejReason(int(rule.get("ord_rej_reason", OrdRejReason.BROKER_OPTION))),
                    text=str(rule.get("reject_text", f"Venue rejected {symbol}")),
                )
                return

            order_id = self._next_order_id()
            st = VenueOrderState(
                order_id=order_id,
                cl_ord_id=cl_ord_id,
                symbol=symbol,
                side=side,
                ord_type=ord_type,
                currency=currency,
                order_qty=order_qty,
                price=price,
                cum_qty=Decimal("0"),
                leaves_qty=order_qty,
                avg_px=Decimal("0"),
                ord_status=OrdStatus.NEW,
            )
            self._orders[cl_ord_id] = st

            # 1. Acknowledge NEW
            self._send_exec_report(
                st=st,
                exec_type=ExecType.NEW,
                last_qty=Decimal("0"),
                last_px=Decimal("0"),
                text="Order accepted by simulated venue",
            )

            # 2. Execute rule-based fills
            if mode == "partial_then_rest":
                ratio = Decimal(str(rule.get("first_fill_ratio", "0.50")))
                offset = Decimal(str(rule.get("fill_price_offset", "0")))
                fill_qty = quantize_qty((order_qty * ratio).to_integral_value())
                if fill_qty <= Decimal("0"):
                    fill_qty = Decimal("1")
                fill_qty = min(fill_qty, st.leaves_qty)
                fill_px = quantize_price(max(Decimal("0.0001"), st.price + offset))
                self._apply_fill_and_send(st, fill_qty, fill_px)

            elif mode == "full_fill_immediate":
                offset = Decimal(str(rule.get("fill_price_offset", "0")))
                fill_px = quantize_price(max(Decimal("0.0001"), st.price + offset))
                self._apply_fill_and_send(st, st.leaves_qty, fill_px)

            elif mode == "full_fill_two_tranches":
                ratios = [Decimal(str(r)) for r in rule.get("tranche_ratios", ["0.50", "0.50"])]
                offsets = [Decimal(str(o)) for o in rule.get("price_offsets", ["0", "0"])]
                for idx, ratio in enumerate(ratios):
                    if st.leaves_qty <= Decimal("0"):
                        break
                    if idx == len(ratios) - 1:
                        qty = st.leaves_qty
                    else:
                        qty = quantize_qty((order_qty * ratio).to_integral_value())
                        qty = min(max(qty, Decimal("1")), st.leaves_qty)
                    off = offsets[idx] if idx < len(offsets) else Decimal("0")
                    px = quantize_price(max(Decimal("0.0001"), st.price + off))
                    self._apply_fill_and_send(st, qty, px)

    def _apply_fill_and_send(
        self, st: VenueOrderState, fill_qty: Decimal, fill_px: Decimal
    ) -> FixMessage:
        prev_notional = st.cum_qty * st.avg_px
        st.cum_qty = quantize_qty(st.cum_qty + fill_qty)
        st.leaves_qty = quantize_qty(max(Decimal("0"), st.order_qty - st.cum_qty))
        st.avg_px = quantize_price((prev_notional + fill_qty * fill_px) / st.cum_qty)
        st.ord_status = OrdStatus.FILLED if st.leaves_qty == Decimal("0") else OrdStatus.PARTIALLY_FILLED
        return self._send_exec_report(
            st=st,
            exec_type=ExecType.TRADE,
            last_qty=fill_qty,
            last_px=fill_px,
            text="Simulated trade execution",
        )

    def _handle_cancel_request(self, msg: FixMessage) -> None:
        with self._lock:
            cancel_cl_ord_id = msg.get(Tag.CL_ORD_ID, "")
            orig_cl_ord_id = msg.get(Tag.ORIG_CL_ORD_ID, "")
            st = self._orders.get(orig_cl_ord_id)

            if st is None:
                self._send_cancel_reject(
                    order_id="NONE",
                    cl_ord_id=cancel_cl_ord_id,
                    orig_cl_ord_id=orig_cl_ord_id,
                    ord_status=OrdStatus.REJECTED,
                    reason=CxlRejReason.UNKNOWN_ORDER,
                    text=f"Unknown OrigClOrdID {orig_cl_ord_id}",
                )
                return

            if st.ord_status in (OrdStatus.FILLED, OrdStatus.CANCELED, OrdStatus.REJECTED):
                self._send_cancel_reject(
                    order_id=st.order_id,
                    cl_ord_id=cancel_cl_ord_id,
                    orig_cl_ord_id=orig_cl_ord_id,
                    ord_status=st.ord_status,
                    reason=CxlRejReason.TOO_LATE_TO_CANCEL,
                    text=f"Too late to cancel; order already in terminal status {st.ord_status}",
                )
                return

            st.leaves_qty = Decimal("0")
            st.ord_status = OrdStatus.CANCELED
            self._send_exec_report(
                st=st,
                exec_type=ExecType.CANCELED,
                last_qty=Decimal("0"),
                last_px=Decimal("0"),
                cl_ord_id_override=cancel_cl_ord_id,
                orig_cl_ord_id=orig_cl_ord_id,
                text="Order canceled by simulated venue",
            )

    def _send_exec_report(
        self,
        st: VenueOrderState,
        exec_type: str,
        last_qty: Decimal,
        last_px: Decimal,
        cl_ord_id_override: Optional[str] = None,
        orig_cl_ord_id: Optional[str] = None,
        text: Optional[str] = None,
    ) -> FixMessage:
        exec_id = self._next_exec_id()
        er = FixMessage()
        er.set(Tag.MSG_TYPE, MsgType.EXECUTION_REPORT)
        er.set(Tag.ORDER_ID, st.order_id)
        er.set(Tag.CL_ORD_ID, cl_ord_id_override or st.cl_ord_id)
        if orig_cl_ord_id:
            er.set(Tag.ORIG_CL_ORD_ID, orig_cl_ord_id)
        er.set(Tag.EXEC_ID, exec_id)
        er.set(Tag.EXEC_TYPE, exec_type)
        er.set(Tag.ORD_STATUS, st.ord_status)
        er.set(Tag.SYMBOL, st.symbol)
        er.set(Tag.SIDE, st.side)
        er.set(Tag.ORDER_QTY, str(st.order_qty))
        er.set(Tag.ORD_TYPE, st.ord_type)
        er.set(Tag.PRICE, str(st.price))
        er.set(Tag.CURRENCY, st.currency)
        if exec_type == ExecType.TRADE:
            er.set(Tag.LAST_QTY, str(last_qty))
            er.set(Tag.LAST_PX, str(last_px))
        er.set(Tag.LEAVES_QTY, str(st.leaves_qty))
        er.set(Tag.CUM_QTY, str(st.cum_qty))
        er.set(Tag.AVG_PX, str(st.avg_px))
        er.set(Tag.TRANSACT_TIME, format_utc_timestamp())
        if text:
            er.set(Tag.TEXT, text)

        sent = self.session.send_message(er, correlation_id=st.cl_ord_id)
        self._sent_exec_reports[exec_id] = sent
        return sent

    def _send_order_reject(
        self,
        cl_ord_id: str,
        symbol: str,
        side: str,
        order_qty: Decimal,
        currency: str,
        reason: OrdRejReason,
        text: str,
    ) -> FixMessage:
        exec_id = self._next_exec_id()
        er = FixMessage()
        er.set(Tag.MSG_TYPE, MsgType.EXECUTION_REPORT)
        er.set(Tag.ORDER_ID, "NONE")
        er.set(Tag.CL_ORD_ID, cl_ord_id)
        er.set(Tag.EXEC_ID, exec_id)
        er.set(Tag.EXEC_TYPE, ExecType.REJECTED)
        er.set(Tag.ORD_STATUS, OrdStatus.REJECTED)
        er.set(Tag.ORD_REJ_REASON, str(int(reason)))
        er.set(Tag.SYMBOL, symbol)
        er.set(Tag.SIDE, side)
        er.set(Tag.ORDER_QTY, str(order_qty))
        er.set(Tag.CURRENCY, currency)
        er.set(Tag.LEAVES_QTY, "0")
        er.set(Tag.CUM_QTY, "0")
        er.set(Tag.AVG_PX, "0")
        er.set(Tag.TRANSACT_TIME, format_utc_timestamp())
        er.set(Tag.TEXT, text)
        sent = self.session.send_message(er, correlation_id=cl_ord_id)
        self._sent_exec_reports[exec_id] = sent
        return sent

    def _send_cancel_reject(
        self,
        order_id: str,
        cl_ord_id: str,
        orig_cl_ord_id: str,
        ord_status: str,
        reason: CxlRejReason,
        text: str,
    ) -> FixMessage:
        cr = FixMessage()
        cr.set(Tag.MSG_TYPE, MsgType.ORDER_CANCEL_REJECT)
        cr.set(Tag.ORDER_ID, order_id)
        cr.set(Tag.CL_ORD_ID, cl_ord_id)
        cr.set(Tag.ORIG_CL_ORD_ID, orig_cl_ord_id)
        cr.set(Tag.ORD_STATUS, ord_status)
        cr.set(Tag.CXL_REJ_RESPONSE_TO, CxlRejResponseTo.ORDER_CANCEL_REQUEST)
        cr.set(Tag.CXL_REJ_REASON, str(int(reason)))
        cr.set(Tag.TRANSACT_TIME, format_utc_timestamp())
        cr.set(Tag.TEXT, text)
        return self.session.send_message(cr, correlation_id=orig_cl_ord_id)
