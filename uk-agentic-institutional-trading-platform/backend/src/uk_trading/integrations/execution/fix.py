"""Project 25 adapter: FIX 4.4 session and execution simulation.

Sibling: ``fix-protocol-order-execution-gateway`` (package ``fix_gateway``).

Everything runs in-process with no sockets. The sibling's session engine is
transport-agnostic (``FixSessionEngine`` takes an ``on_send_bytes`` callback), so
the adapter builds the sibling's real initiator facade
(``OrderExecutionGateway``: session + OMS + pre-trade gate) and its real
``MockCounterparty`` acceptor, never calls ``connect()``/``start()`` (the TCP
transports are constructed but no socket is ever opened) and wires the two
session engines together with an in-memory frame queue. Both sides persist to
private ``:memory:`` SQLite stores.

Real sibling code exercised: FIX 4.4 framing/checksum and XML data-dictionary
validation, Logon/Logout, sequence numbers, ResendRequest, SequenceReset-GapFill,
PossDup handling, NewOrderSingle/OrderCancelRequest/ExecutionReport, the OMS
state machine with ExecID de-duplication, and the gateway's own pre-trade gate.

A synthetic FIX session is not evidence of real exchange connectivity.

Units: the sibling quotes prices in major currency units (GBP). GBX prices are
converted with ``to_major`` on the way in and back to the instrument's quote
unit on normalised ``ExecutionReport``s.

Determinism: the sibling stamps SendingTime(52), OrigSendingTime(122) and
TransactTime(60) from the wall clock and validates SendingTime against it, so
those tags and CheckSum(10) are masked in the returned message log, and
``executed_at`` is derived from the supplied scenario clock.
"""

from __future__ import annotations

import json
from collections import deque
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional, Sequence

from fix_gateway.counterparty.simulator import MockCounterparty
from fix_gateway.gateway import OrderExecutionGateway
from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.oms.models import (
    ControlConfig,
    InstrumentReference,
    MarketReferenceSnapshot,
    NewOrderRequest,
    OrderCancelInput,
)
from fix_gateway.protocol.constants import ExecType, MsgType, OrdStatus, Tag
from fix_gateway.protocol.dictionary import DataDictionary
from fix_gateway.protocol.message import FixMessage
from fix_gateway.storage.sqlite_store import SqliteGatewayStore

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    PolicyDenied,
    ValidationFailure,
)
from uk_trading.domain.models import (
    AdapterEvidence,
    AssetClass,
    ExecutionReport,
    Instrument,
    Order,
    OrderType,
    Provenance,
    Side,
)
from uk_trading.domain.money import major_currency, to_decimal, to_major, to_quote_unit
from uk_trading.integrations.base import IntegrationAdapter

SYNTHETIC_NOTICE = (
    "Simulated FIX 4.4 session between two in-process sibling endpoints over an in-memory transport. "
    "It is not evidence of real exchange or broker connectivity."
)
SOURCE = "fix-protocol-order-execution-gateway (simulated FIX 4.4 session)"

_WALL_CLOCK_TAGS = {int(Tag.SENDING_TIME), int(Tag.ORIG_SENDING_TIME), int(Tag.TRANSACT_TIME)}
_MSG_NAMES = {
    MsgType.HEARTBEAT: "Heartbeat",
    MsgType.TEST_REQUEST: "TestRequest",
    MsgType.RESEND_REQUEST: "ResendRequest",
    MsgType.REJECT: "Reject",
    MsgType.SEQUENCE_RESET: "SequenceReset",
    MsgType.LOGOUT: "Logout",
    MsgType.EXECUTION_REPORT: "ExecutionReport",
    MsgType.ORDER_CANCEL_REJECT: "OrderCancelReject",
    MsgType.LOGON: "Logon",
    MsgType.NEW_ORDER_SINGLE: "NewOrderSingle",
    MsgType.ORDER_CANCEL_REQUEST: "OrderCancelRequest",
}
_MAX_PUMP_FRAMES = 10_000


class _SimulatedSession:
    """Sibling initiator gateway and mock counterparty joined by an in-memory frame queue."""

    def __init__(
        self,
        adapter: "FIXExecutionAdapter",
        *,
        references: Mapping[str, tuple[str, Decimal]],
        venue_rules: Mapping[str, Mapping[str, Any]],
        as_of: datetime,
    ) -> None:
        config = adapter.gateway_config()
        session = config["session"]
        self.config_version = str(config["config_version"])
        self.initiator_id = str(session["initiator_comp_id"])
        self.acceptor_id = str(session["acceptor_comp_id"])
        self._dictionary = DataDictionary.from_xml(adapter.fixture_path(*str(config["dictionary_path"]).split("/")))
        self._heartbeat = int(session["heartbeat_interval_sec"])
        controls = dict(config["controls"])
        controls["allowed_symbols"] = sorted(references)
        controls["allowed_currencies"] = sorted({currency for currency, _ in references.values()})
        self._control_config = ControlConfig.from_dict(controls, config_version=self.config_version)
        self._market_ref = MarketReferenceSnapshot(
            as_of_utc=as_of,
            instruments={
                symbol: InstrumentReference(
                    symbol=symbol,
                    currency=currency,
                    reference_price=price,
                    tick_size=Decimal("0.0001"),
                    lot_size=Decimal("1"),
                )
                for symbol, (currency, price) in references.items()
            },
        )
        self.initiator_store = SqliteGatewayStore(":memory:")
        self.acceptor_store = SqliteGatewayStore(":memory:")
        self.initiator_metrics = GatewayMetrics()
        self.acceptor_metrics = GatewayMetrics()
        self.log: list[dict[str, Any]] = []
        self.link_up = True
        self._to_acceptor: deque[bytes] = deque()
        self._to_initiator: deque[bytes] = deque()
        self.disconnect_reasons: list[str] = []

        self.counterparty = MockCounterparty(
            host="127.0.0.1",
            port=0,
            sender_comp_id=self.acceptor_id,
            target_comp_id=self.initiator_id,
            dictionary=self._dictionary,
            store=self.acceptor_store,
            venue_rules={symbol: dict(rule) for symbol, rule in venue_rules.items()},
            reference_prices={symbol: price for symbol, (_, price) in references.items()},
            heartbeat_interval_sec=self._heartbeat,
            config_version=self.config_version,
            metrics=self.acceptor_metrics,
        )
        # Replace the (never started) TCP transport handlers with the in-memory link.
        self.counterparty.session.set_send_handler(lambda frame: self._enqueue(self._to_initiator, frame))
        self.counterparty.session.set_disconnect_handler(lambda reason: self.disconnect_reasons.append(f"acceptor: {reason}"))
        self.gateway = self._new_gateway()

    def _new_gateway(self) -> OrderExecutionGateway:
        gateway = OrderExecutionGateway(
            host="127.0.0.1",
            port=0,
            sender_comp_id=self.initiator_id,
            target_comp_id=self.acceptor_id,
            dictionary=self._dictionary,
            store=self.initiator_store,
            control_config=self._control_config,
            market_ref=self._market_ref,
            heartbeat_interval_sec=self._heartbeat,
            metrics=self.initiator_metrics,
        )
        gateway.session.set_send_handler(lambda frame: self._enqueue(self._to_acceptor, frame))
        gateway.session.set_disconnect_handler(lambda reason: self.disconnect_reasons.append(f"initiator: {reason}"))
        return gateway

    # -- in-memory transport --------------------------------------------------

    def _enqueue(self, queue: deque[bytes], frame: bytes) -> None:
        if self.link_up:
            queue.append(frame)
        else:
            self._record(frame, "initiator->acceptor" if queue is self._to_acceptor else "acceptor->initiator", False)

    def _record(self, frame: bytes, direction: str, delivered: bool) -> None:
        message = FixMessage.decode(frame, validate_framing=True)
        parts = []
        for tag, value in message.items():
            if tag in _WALL_CLOCK_TAGS:
                value = "<wall-clock>"
            elif tag == int(Tag.CHECKSUM):
                value = "<checksum>"
            parts.append(f"{tag}={value}")
        self.log.append(
            {
                "direction": direction,
                "msg_type": message.msg_type,
                "name": _MSG_NAMES.get(message.msg_type, message.msg_type),
                "seq": message.seq_num,
                "poss_dup": message.poss_dup,
                "delivered": delivered,
                "fix": "|".join(parts),
            }
        )

    def pump(self) -> None:
        """Deliver queued frames until both directions are idle (deterministic order)."""
        delivered = 0
        while self._to_acceptor or self._to_initiator:
            delivered += 1
            if delivered > _MAX_PUMP_FRAMES:
                raise IntegrationFailure("simulated FIX session did not settle (message storm)")
            if self._to_acceptor:
                frame = self._to_acceptor.popleft()
                self._record(frame, "initiator->acceptor", True)
                self.counterparty.session.on_wire_message(frame)
            else:
                frame = self._to_initiator.popleft()
                self._record(frame, "acceptor->initiator", True)
                self.gateway.session.on_wire_message(frame)

    # -- session control -------------------------------------------------------

    def logon(self, *, reset: bool) -> None:
        self.link_up = True
        self.gateway.session.initiate_logon(reset_seq_num=reset)
        self.pump()
        if not self.gateway.session.is_logged_on or not self.counterparty.session.is_logged_on:
            raise IntegrationFailure(
                "simulated FIX logon failed", details={"disconnects": list(self.disconnect_reasons)}
            )

    def logout(self) -> None:
        if self.gateway.session.is_logged_on:
            self.gateway.session.send_logout("Scenario complete")
            self.pump()

    def drop_link(self) -> None:
        """Abrupt disconnect without Logout; both engines forget the live session, stores persist."""
        self.link_up = False
        self._to_acceptor.clear()
        self._to_initiator.clear()
        self.gateway.session.on_transport_disconnected()
        self.counterparty.session.on_transport_disconnected()

    def restart_initiator(self) -> None:
        """New sibling gateway (session + OMS) on the same persisted initiator store."""
        self.gateway = self._new_gateway()

    def close(self) -> None:
        self.initiator_store.close()
        self.acceptor_store.close()

    # -- observations ----------------------------------------------------------

    def sequences(self) -> dict[str, Any]:
        initiator, acceptor = self.gateway.session, self.counterparty.session
        return {
            "initiator_next_in": initiator.next_in_seq,
            "initiator_next_out": initiator.next_out_seq,
            "acceptor_next_in": acceptor.next_in_seq,
            "acceptor_next_out": acceptor.next_out_seq,
            "in_sync": initiator.next_in_seq == acceptor.next_out_seq
            and acceptor.next_in_seq == initiator.next_out_seq,
        }

    def order_state(self, cl_ord_id: str) -> dict[str, Any]:
        record = self.initiator_store.get_order_by_any_cl_ord_id(cl_ord_id)
        if record is None:
            raise IntegrationFailure("sibling OMS has no record of the order", details={"cl_ord_id": cl_ord_id})
        return {
            "cl_ord_id": record.cl_ord_id,
            "venue_order_id": record.order_id,
            "ord_status": record.ord_status,
            "order_qty": record.order_qty,
            "cum_qty": record.cum_qty,
            "leaves_qty": record.leaves_qty,
            "avg_px_major": record.avg_px,
            "reject_reason": record.reject_reason,
        }

    def executions(self, cl_ord_id: str) -> list[Any]:
        return sorted(self.initiator_store.list_executions(cl_ord_id), key=lambda record: record.exec_id)

    def session_metrics(self) -> dict[str, int]:
        return {
            "sequence_gaps_detected": self.initiator_metrics.get("session.sequence_gaps_detected"),
            "resend_requests_sent": self.initiator_metrics.get("session.resend_requests_sent"),
            "resend_requests_received": self.acceptor_metrics.get("session.resend_requests_received"),
            "app_messages_resent": self.acceptor_metrics.get("session.app_messages_resent"),
            "gap_fills_sent": self.acceptor_metrics.get("session.gap_fills_sent"),
            "gap_fills_received": self.initiator_metrics.get("session.gap_fills_received"),
            "poss_dup_ignored": self.initiator_metrics.get("session.poss_dup_ignored"),
            "fault_injected_drops": self.acceptor_metrics.get("session.fault_injected_drops"),
            "duplicate_exec_id_suppressed": self.initiator_metrics.get("oms.duplicate_exec_id_suppressed"),
        }


class FIXExecutionAdapter(IntegrationAdapter):
    project_number = 25
    project_dir = "fix-protocol-order-execution-gateway"
    capability = "FIXExecutionAdapter"
    responsibility = "FIX 4.4 session and execution simulation"
    required_proof = "FIX 4.4 order lifecycle, resend/gap-fill and duplicate handling (simulated session)"
    operations = [
        "execute_order",
        "cancel_order",
        "sequence_gap_recovery",
        "duplicate_execution_handling",
        "reject_scenario",
        "reconnect_scenario",
    ]
    limitations = [
        SYNTHETIC_NOTICE,
        "in-memory transport between the sibling's own initiator and mock counterparty; no sockets, TLS or network",
        "each call is a fresh session with empty stores: FIX ExecIDs restart at EXEC-000001, so normalised exec_id is "
        "'<client_order_id>/<ExecID>'",
        "the sibling stamps tags 52/60/122 from the wall clock; they are masked in the message log and executed_at "
        "is the supplied clock plus 1 ms per report",
        "fills are scripted by the caller (quantity, price); the mock venue has no order book or matching logic",
        "the sibling's FIX messages carry no fee/commission tags: fee_amount is a caller-supplied pass-through or zero",
        "LIMIT and MARKET day orders only; the sibling supports NewOrderSingle, OrderCancelRequest, ExecutionReport "
        "and OrderCancelReject (no cancel/replace)",
        "prices are sent in major currency units (GBX converted to GBP) at six decimal places",
    ]

    # -- sibling configuration ---------------------------------------------

    def gateway_config(self) -> dict[str, Any]:
        return json.loads(self.fixture_path("configs", "gateway_local.json").read_text(encoding="utf-8"))

    # -- translation --------------------------------------------------------

    @staticmethod
    def _symbol(order: Order, instrument: Instrument) -> str:
        symbol = instrument.venue_ids.get(order.venue_id)
        if not symbol or not str(symbol).strip():
            raise CapabilityUnsupported(
                f"instrument has no venue_ids[{order.venue_id!r}] symbol for the FIX session",
                details={"instrument_id": instrument.instrument_id, "venue_id": order.venue_id},
            )
        return str(symbol).strip()

    @staticmethod
    def _validate(order: Order, instrument: Instrument, clock: datetime) -> None:
        if not isinstance(order, Order) or not isinstance(instrument, Instrument):
            raise ValidationFailure("a flagship Order and its Instrument are required")
        if not isinstance(clock, datetime) or clock.tzinfo is None:
            raise ValidationFailure("clock must be a timezone-aware datetime")
        if order.instrument_id != instrument.instrument_id:
            raise ValidationFailure("order and instrument refer to different instruments")
        if order.quote_unit != instrument.quote_unit or order.settlement_currency != instrument.settlement_currency:
            raise ValidationFailure("order units do not match the instrument")
        if major_currency(order.quote_unit) != order.settlement_currency:
            raise CapabilityUnsupported(
                "the FIX simulator prices in the settlement currency; quote unit must be it or its minor unit",
                details={"quote_unit": order.quote_unit, "settlement_currency": order.settlement_currency},
            )
        if order.order_type == OrderType.LIMIT and order.limit_price is None:
            raise ValidationFailure("limit orders require a limit price")
        if order.quantity <= 0 or order.filled_quantity != 0:
            raise ValidationFailure("the simulated session needs a new, unfilled order with positive quantity")

    @staticmethod
    def _fills(
        order: Order, fills: Sequence[tuple[Decimal, Decimal]], fill_fees: Optional[Sequence[Decimal]]
    ) -> tuple[list[tuple[Decimal, Decimal]], list[Decimal]]:
        parsed: list[tuple[Decimal, Decimal]] = []
        for index, item in enumerate(fills):
            if not isinstance(item, (tuple, list)) or len(item) != 2:
                raise ValidationFailure(f"fills[{index}] must be a (quantity, price) pair")
            quantity = to_decimal(item[0], field=f"fills[{index}].quantity")
            price = to_decimal(item[1], field=f"fills[{index}].price")
            if quantity <= 0 or price <= 0:
                raise ValidationFailure(f"fills[{index}]: quantity and price must be positive")
            if order.limit_price is not None and (
                (order.side == Side.BUY and price > order.limit_price)
                or (order.side == Side.SELL and price < order.limit_price)
            ):
                raise ValidationFailure(
                    f"fills[{index}]: price trades through the order's limit",
                    details={"price": str(price), "limit_price": str(order.limit_price)},
                )
            parsed.append((quantity, price))
        if sum((quantity for quantity, _ in parsed), Decimal("0")) > order.quantity:
            raise ValidationFailure("scripted fills exceed the order quantity")
        fees = [Decimal("0")] * len(parsed)
        if fill_fees is not None:
            if len(fill_fees) != len(parsed):
                raise ValidationFailure("fill_fees must have one entry per fill")
            fees = [to_decimal(fee, field=f"fill_fees[{i}]") for i, fee in enumerate(fill_fees)]
            if any(fee < 0 for fee in fees):
                raise ValidationFailure("fill_fees must be non-negative")
        return parsed, fees

    def _normalise(
        self,
        session: _SimulatedSession,
        order: Order,
        clock: datetime,
        fees: Sequence[Decimal],
    ) -> tuple[list[ExecutionReport], list[dict[str, Any]]]:
        seq_by_exec: dict[str, Optional[int]] = {}
        text_by_exec: dict[str, str] = {}
        for entry in session.log:
            if entry["msg_type"] != MsgType.EXECUTION_REPORT or entry["direction"] != "acceptor->initiator":
                continue
            fields = dict(part.split("=", 1) for part in entry["fix"].split("|"))
            exec_id = fields.get(str(int(Tag.EXEC_ID)), "")
            seq_by_exec.setdefault(exec_id, entry["seq"])
            text_by_exec.setdefault(exec_id, fields.get(str(int(Tag.TEXT)), ""))
        reports: list[ExecutionReport] = []
        details: list[dict[str, Any]] = []
        fee_iter = iter(fees)
        for index, record in enumerate(session.executions(order.client_order_id), start=1):
            reject_reason: Optional[str] = None
            fee = Decimal("0")
            last_price: Optional[Decimal] = None
            if record.exec_type == ExecType.NEW:
                exec_type = "NEW"
            elif record.exec_type == ExecType.TRADE:
                exec_type = "FILL" if record.ord_status == OrdStatus.FILLED else "PARTIAL_FILL"
                last_price = to_quote_unit(record.last_px, order.quote_unit)
                fee = next(fee_iter, Decimal("0"))
            elif record.exec_type == ExecType.CANCELED:
                exec_type = "CANCELLED"
            elif record.exec_type == ExecType.REJECTED:
                exec_type = "REJECTED"
                reject_reason = text_by_exec.get(record.exec_id) or "rejected by simulated venue"
            else:
                raise IntegrationFailure(
                    "sibling returned an unknown FIX ExecType", details={"exec_type": record.exec_type}
                )
            reports.append(
                ExecutionReport(
                    exec_id=f"{order.client_order_id}/{record.exec_id}",
                    order_id=order.order_id,
                    client_order_id=order.client_order_id,
                    broker_id=order.broker_id,
                    venue_id=order.venue_id,
                    sequence=index,
                    exec_type=exec_type,
                    last_quantity=record.last_qty,
                    last_price=last_price,
                    cumulative_quantity=record.cum_qty,
                    leaves_quantity=record.leaves_qty,
                    quote_unit=order.quote_unit,
                    fee_amount=fee,
                    fee_currency=order.settlement_currency,
                    settlement_currency=order.settlement_currency,
                    executed_at=clock + timedelta(milliseconds=index),
                    reject_reason=reject_reason,
                    source=SOURCE,
                )
            )
            details.append(
                {
                    "exec_id": f"{order.client_order_id}/{record.exec_id}",
                    "fix_exec_id": record.exec_id,
                    "fix_exec_type": record.exec_type,
                    "fix_ord_status": record.ord_status,
                    "fix_msg_seq_num": seq_by_exec.get(record.exec_id),
                    "venue_order_id": record.order_id,
                    "last_px_major": record.last_px,
                    "avg_px_major": record.avg_px,
                    "recovered_as_poss_dup": record.poss_dup,
                }
            )
        return reports, details

    def _run_order(
        self,
        order: Order,
        instrument: Instrument,
        *,
        fills: Sequence[tuple[Decimal, Decimal]],
        clock: datetime,
        fill_fees: Optional[Sequence[Decimal]],
        reference_price: Optional[Decimal],
        cancel_remaining: bool,
        venue_rule: Optional[Mapping[str, Any]] = None,
    ) -> dict[str, Any]:
        self._validate(order, instrument, clock)
        parsed_fills, fees = self._fills(order, fills, fill_fees)
        symbol = self._symbol(order, instrument)
        unit = order.quote_unit
        reference = reference_price if reference_price is not None else order.limit_price
        if reference is None:
            raise ValidationFailure("market orders need a reference_price for the FIX gateway's pre-trade gate")
        reference = to_decimal(reference, field="reference_price")
        if reference <= 0:
            raise ValidationFailure("reference_price must be positive")
        limit_major = to_major(order.limit_price, unit) if order.limit_price is not None else None

        session = _SimulatedSession(
            self,
            references={symbol: (order.settlement_currency, to_major(reference, unit))},
            venue_rules={symbol: dict(venue_rule or {"mode": "rest_open"})},
            as_of=clock,
        )
        try:
            session.logon(reset=True)
            request = NewOrderRequest(
                cl_ord_id=order.client_order_id,
                symbol=symbol,
                side="1" if order.side == Side.BUY else "2",
                ord_type="2" if order.order_type == OrderType.LIMIT else "1",
                order_qty=order.quantity,
                currency=order.settlement_currency,
                price=limit_major,
                time_in_force="0",
                account=order.account_id,
                correlation_id=order.correlation_id,
            )
            submitted = session.gateway.submit_order(request, now_utc=clock)
            if not submitted.accepted:
                raise PolicyDenied(
                    f"FIX gateway pre-trade gate blocked the order: {submitted.control_decision.reason}",
                    details={"code": submitted.control_decision.code, "client_order_id": order.client_order_id},
                )
            session.pump()
            for quantity, price in parsed_fills:
                sent = session.counterparty.emit_execution_for_resting_order(
                    order.client_order_id, quantity, to_major(price, unit)
                )
                if sent is None:
                    raise IntegrationFailure(
                        "simulated venue has no resting quantity for a scripted fill",
                        details={"client_order_id": order.client_order_id},
                    )
                session.pump()
            cancel_id: Optional[str] = None
            if cancel_remaining:
                cancel_id = f"{order.client_order_id}-CXL"
                session.gateway.cancel_order(
                    OrderCancelInput(
                        cl_ord_id=cancel_id,
                        orig_cl_ord_id=order.client_order_id,
                        symbol=symbol,
                        side=request.side,
                        order_qty=order.quantity,
                        correlation_id=order.correlation_id,
                    )
                )
                session.pump()
            state = session.order_state(order.client_order_id)
            unexpected_disconnects = list(session.disconnect_reasons)  # before the orderly Logout
            session.logout()
            reports, details = self._normalise(session, order, clock, fees)
            return {
                "client_order_id": order.client_order_id,
                "cancel_client_order_id": cancel_id,
                "fix_symbol": symbol,
                "session": {
                    "begin_string": "FIX.4.4",
                    "initiator_comp_id": session.initiator_id,
                    "acceptor_comp_id": session.acceptor_id,
                    "transport": "in-memory (no sockets)",
                    "config_version": session.config_version,
                    "sequences": session.sequences(),
                    "unexpected_disconnects": unexpected_disconnects,
                },
                "order_state": {
                    "fix_ord_status": state["ord_status"],
                    "venue_order_id": state["venue_order_id"],
                    "cumulative_quantity": state["cum_qty"],
                    "leaves_quantity": state["leaves_qty"],
                    "average_price": to_quote_unit(state["avg_px_major"], unit),
                    "average_price_unit": unit,
                    "reject_reason": state["reject_reason"],
                },
                "execution_reports": reports,
                "fix_details": details,
                "raw_messages": session.log,
                "masked_tags": {"52": "SendingTime", "60": "TransactTime", "122": "OrigSendingTime", "10": "CheckSum"},
                "price_unit_on_wire": f"{order.settlement_currency} major units",
                "notice": SYNTHETIC_NOTICE,
            }
        finally:
            session.close()

    # -- operations ---------------------------------------------------------

    def execute_order(
        self,
        order: Order,
        instrument: Instrument,
        *,
        fills: Sequence[tuple[Decimal, Decimal]],
        clock: datetime,
        fill_fees: Optional[Sequence[Decimal]] = None,
        reference_price: Optional[Decimal] = None,
    ) -> dict[str, Any]:
        """Send a NewOrderSingle and script the venue's fills over the simulated session.

        ``fills`` are ``(quantity, price)`` pairs in the order's quote unit.
        ``fill_fees`` (settlement currency, one per fill) are passed through to
        the normalised reports. ``reference_price`` (quote unit) feeds the FIX
        gateway's own price-deviation check and defaults to the limit price.
        """
        return self._run_order(
            order, instrument, fills=fills, clock=clock, fill_fees=fill_fees,
            reference_price=reference_price, cancel_remaining=False,
        )

    def cancel_order(
        self,
        order: Order,
        instrument: Instrument,
        *,
        clock: datetime,
        fills: Sequence[tuple[Decimal, Decimal]] = (),
        fill_fees: Optional[Sequence[Decimal]] = None,
        reference_price: Optional[Decimal] = None,
    ) -> dict[str, Any]:
        """Place the order, apply any scripted fills, then send an OrderCancelRequest for the remainder."""
        return self._run_order(
            order, instrument, fills=fills, clock=clock, fill_fees=fill_fees,
            reference_price=reference_price, cancel_remaining=True,
        )

    def reject_scenario(self) -> dict[str, Any]:
        """Venue reject (ExecutionReport ExecType=8) and a pre-trade block inside the FIX gateway."""
        order, instrument = _reference_order("REJ")
        result = self._run_order(
            order, instrument, fills=(), clock=_REFERENCE_CLOCK, fill_fees=None, reference_price=None,
            cancel_remaining=False,
            venue_rule={"mode": "reject", "ord_rej_reason": 2, "reject_text": "Simulated venue halt"},
        )
        report = result["execution_reports"][-1]
        blocked_code: Optional[str] = None
        try:
            self._run_order(
                order, instrument, fills=(), clock=_REFERENCE_CLOCK, fill_fees=None,
                reference_price=Decimal("8000"),  # limit 10,450 GBX is 30.6% away from an 8,000 GBX reference
                cancel_remaining=False,
            )
        except PolicyDenied as exc:
            blocked_code = str(exc.details.get("code"))
        return {
            "scenario": "venue reject and gateway pre-trade block",
            "venue_reject": {
                "exec_type": report.exec_type,
                "reject_reason": report.reject_reason,
                "fix_ord_status": result["order_state"]["fix_ord_status"],
                "cumulative_quantity": report.cumulative_quantity,
                "leaves_quantity": report.leaves_quantity,
            },
            "gateway_pre_trade_block": {"code": blocked_code, "fix_message_sent": False},
            "execution_reports": result["execution_reports"],
            "raw_messages": result["raw_messages"],
            "passed": report.exec_type == "REJECTED" and blocked_code == "PRICE_COLLAR_BREACH",
            "notice": SYNTHETIC_NOTICE,
        }

    def sequence_gap_recovery(self) -> dict[str, Any]:
        """Drop two venue messages on the wire and recover them with ResendRequest / GapFill.

        The venue's Heartbeat (admin) and the NEW acknowledgement are dropped;
        the following fill arrives with a too-high MsgSeqNum. The initiator
        sends a ResendRequest; the venue answers with SequenceReset-GapFill for
        the admin message and PossDup resends for the application messages.
        """
        order, instrument = _reference_order("GAP")
        symbol = self._symbol(order, instrument)
        price = to_major(Decimal("10410"), order.quote_unit)
        session = _SimulatedSession(
            self,
            references={symbol: ("GBP", to_major(Decimal("10450"), order.quote_unit))},
            venue_rules={symbol: {"mode": "rest_open"}},
            as_of=_REFERENCE_CLOCK,
        )
        try:
            session.logon(reset=True)
            first_dropped = session.counterparty.session.next_out_seq
            session.counterparty.drop_next_outbound_messages(2)
            session.counterparty.session.send_heartbeat()  # admin message, dropped on the wire
            submitted = session.gateway.submit_order(_request(order, symbol), now_utc=_REFERENCE_CLOCK)
            if not submitted.accepted:
                raise IntegrationFailure("gap scenario: order unexpectedly blocked")
            session.pump()  # NEW ack is dropped on the wire: the initiator has seen nothing yet
            before = session.order_state(order.client_order_id)
            session.counterparty.emit_execution_for_resting_order(order.client_order_id, Decimal("600"), price)
            session.pump()  # gap detected -> ResendRequest -> GapFill + PossDup resends
            state = session.order_state(order.client_order_id)
            executions = session.executions(order.client_order_id)
            metrics = session.session_metrics()
            sequences = session.sequences()
            session.logout()
            exec_ids = [record.exec_id for record in executions]
            passed = (
                before["ord_status"] == OrdStatus.PENDING_NEW
                and state["ord_status"] == OrdStatus.PARTIALLY_FILLED
                and state["cum_qty"] == Decimal("600")
                and len(exec_ids) == len(set(exec_ids)) == 2
                and metrics["resend_requests_sent"] >= 1
                and metrics["gap_fills_received"] >= 1
                and metrics["app_messages_resent"] >= 1
                and metrics["duplicate_exec_id_suppressed"] == 0
                and sequences["in_sync"]
            )
            return {
                "scenario": "sequence gap recovered by ResendRequest and SequenceReset-GapFill",
                "dropped_acceptor_seqs": [first_dropped, first_dropped + 1],
                "status_before_recovery": before["ord_status"],
                "status_after_recovery": state["ord_status"],
                "cumulative_quantity": state["cum_qty"],
                "leaves_quantity": state["leaves_qty"],
                "executions_applied": exec_ids,
                "application_state_duplicated": len(exec_ids) != len(set(exec_ids)) or state["cum_qty"] != Decimal("600"),
                "metrics": metrics,
                "sequences": sequences,
                "raw_messages": session.log,
                "passed": passed,
                "notice": SYNTHETIC_NOTICE,
            }
        finally:
            session.close()

    def duplicate_execution_handling(self) -> dict[str, Any]:
        """Replay a fill with the same ExecID under a fresh MsgSeqNum; the OMS must not apply it twice."""
        order, instrument = _reference_order("DUP")
        symbol = self._symbol(order, instrument)
        session = _SimulatedSession(
            self,
            references={symbol: ("GBP", to_major(Decimal("10450"), order.quote_unit))},
            venue_rules={symbol: {"mode": "rest_open"}},
            as_of=_REFERENCE_CLOCK,
        )
        try:
            session.logon(reset=True)
            session.gateway.submit_order(_request(order, symbol), now_utc=_REFERENCE_CLOCK)
            session.pump()
            for quantity, price in (("600", "10410"), ("900", "10420")):
                session.counterparty.emit_execution_for_resting_order(
                    order.client_order_id, Decimal(quantity), to_major(Decimal(price), order.quote_unit)
                )
                session.pump()
            before = session.order_state(order.client_order_id)
            executions_before = [record.exec_id for record in session.executions(order.client_order_id)]
            duplicate_exec_id = executions_before[-1]
            events_before = len(session.gateway.applied_events())
            replayed = session.counterparty.resend_duplicate_execution_as_new_seq(duplicate_exec_id)
            session.pump()
            after = session.order_state(order.client_order_id)
            executions_after = [record.exec_id for record in session.executions(order.client_order_id)]
            new_events = session.gateway.applied_events()[events_before:]
            metrics = session.session_metrics()
            sequences = session.sequences()
            session.logout()
            passed = (
                replayed is not None
                and len(new_events) == 1
                and new_events[0].duplicate
                and not new_events[0].applied
                and metrics["duplicate_exec_id_suppressed"] == 1
                and executions_after == executions_before
                and after["cum_qty"] == before["cum_qty"] == Decimal("1500")
                and after["avg_px_major"] == before["avg_px_major"]
                and sequences["in_sync"]
            )
            return {
                "scenario": "duplicate ExecutionReport (same ExecID, new MsgSeqNum) suppressed by the OMS",
                "duplicate_exec_id": duplicate_exec_id,
                "duplicate_msg_seq_num": replayed.seq_num if replayed is not None else None,
                "duplicate_detected": bool(new_events and new_events[0].duplicate),
                "applied_twice": bool(new_events and new_events[0].applied),
                "duplicates_suppressed": metrics["duplicate_exec_id_suppressed"],
                "executions_before": executions_before,
                "executions_after": executions_after,
                "cumulative_quantity_before": before["cum_qty"],
                "cumulative_quantity_after": after["cum_qty"],
                "average_price_after": to_quote_unit(after["avg_px_major"], order.quote_unit),
                "average_price_unit": order.quote_unit,
                "sequences": sequences,
                "raw_messages": session.log,
                "passed": passed,
                "notice": SYNTHETIC_NOTICE,
            }
        finally:
            session.close()

    def reconnect_scenario(self) -> dict[str, Any]:
        """Abrupt disconnect, a fill while offline, then restart and recovery from persisted sequences."""
        order, instrument = _reference_order("REC")
        symbol = self._symbol(order, instrument)
        session = _SimulatedSession(
            self,
            references={symbol: ("GBP", to_major(Decimal("10450"), order.quote_unit))},
            venue_rules={symbol: {"mode": "rest_open"}},
            as_of=_REFERENCE_CLOCK,
        )
        try:
            session.logon(reset=True)
            session.gateway.submit_order(_request(order, symbol), now_utc=_REFERENCE_CLOCK)
            session.pump()
            before = session.order_state(order.client_order_id)
            pre_crash = session.sequences()
            session.drop_link()
            session.counterparty.emit_execution_for_resting_order(
                order.client_order_id, Decimal("600"), to_major(Decimal("10410"), order.quote_unit)
            )
            offline = session.order_state(order.client_order_id)
            session.restart_initiator()
            session.logon(reset=False)  # persisted sequence numbers; the gap triggers a ResendRequest
            after = session.order_state(order.client_order_id)
            executions = [record.exec_id for record in session.executions(order.client_order_id)]
            metrics = session.session_metrics()
            sequences = session.sequences()
            session.logout()
            passed = (
                before["ord_status"] == OrdStatus.NEW
                and offline["cum_qty"] == Decimal("0")
                and after["ord_status"] == OrdStatus.PARTIALLY_FILLED
                and after["cum_qty"] == Decimal("600")
                and len(executions) == len(set(executions)) == 2
                and metrics["resend_requests_sent"] >= 1
                and sequences["in_sync"]
            )
            return {
                "scenario": "disconnect without Logout, offline fill, restart on persisted store, resend recovery",
                "sequences_before_disconnect": pre_crash,
                "cumulative_quantity_while_offline": offline["cum_qty"],
                "status_after_reconnect": after["ord_status"],
                "cumulative_quantity_after_reconnect": after["cum_qty"],
                "executions_applied": executions,
                "metrics": metrics,
                "sequences": sequences,
                "raw_messages": session.log,
                "passed": passed,
                "notice": SYNTHETIC_NOTICE,
            }
        finally:
            session.close()

    # -- self check ---------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        order, instrument = _reference_order("LIFE")
        lifecycle = self.execute_order(
            order, instrument,
            fills=[(Decimal("600"), Decimal("10410")), (Decimal("900"), Decimal("10420"))],
            clock=_REFERENCE_CLOCK,
        )
        reports = lifecycle["execution_reports"]
        kinds = [report.exec_type for report in reports]
        if kinds != ["NEW", "PARTIAL_FILL", "FILL"] or reports[-1].cumulative_quantity != Decimal("1500"):
            raise IntegrationFailure("FIX self-check: order lifecycle mismatch", details={"exec_types": kinds})
        gap = self.sequence_gap_recovery()
        duplicate = self.duplicate_execution_handling()
        if not gap["passed"] or not duplicate["passed"]:
            raise IntegrationFailure("FIX self-check: recovery scenario failed")
        summary = {
            "lifecycle": {
                "exec_types": kinds,
                "exec_ids": [report.exec_id for report in reports],
                "cumulative": [str(report.cumulative_quantity) for report in reports],
                "leaves": [str(report.leaves_quantity) for report in reports],
                "last_prices_gbx": [str(report.last_price) if report.last_price is not None else None for report in reports],
                "average_price_gbx": str(lifecycle["order_state"]["average_price"]),
                "message_types": [entry["msg_type"] for entry in lifecycle["raw_messages"]],
                "sequences_in_sync": lifecycle["session"]["sequences"]["in_sync"],
            },
            "sequence_gap_recovery": {
                "passed": gap["passed"],
                "dropped_acceptor_seqs": gap["dropped_acceptor_seqs"],
                "metrics": gap["metrics"],
            },
            "duplicate_execution_handling": {
                "passed": duplicate["passed"],
                "duplicate_exec_id": duplicate["duplicate_exec_id"],
                "duplicates_suppressed": duplicate["duplicates_suppressed"],
            },
            "notice": SYNTHETIC_NOTICE,
        }
        return self.evidence(
            invoked=[
                "fix_gateway.gateway.OrderExecutionGateway.submit_order / cancel_order",
                "fix_gateway.session.engine.FixSessionEngine (in-memory transport)",
                "fix_gateway.counterparty.simulator.MockCounterparty.emit_execution_for_resting_order",
                "fix_gateway.counterparty.simulator.MockCounterparty.resend_duplicate_execution_as_new_seq",
                "fix_gateway.oms.state_machine.OmsStateMachine.apply_execution_report",
                "fix_gateway.protocol.dictionary.DataDictionary.from_xml(configs/FIX44.xml)",
            ],
            summary=summary,
        )


# -- reference scenario for the session-level proofs ---------------------------
# BUY 1,500 AZN (LSE, GBX-quoted) limit 10,450 GBX: the flagship golden-path order.

_REFERENCE_CLOCK = datetime(2026, 11, 27, 9, 30, 0, tzinfo=timezone.utc)


def _reference_order(tag: str) -> tuple[Order, Instrument]:
    instrument = Instrument(
        instrument_id="EQ-AZN-XLON",
        symbol="AZN",
        name="AstraZeneca PLC (synthetic)",
        asset_class=AssetClass.EQUITY,
        venue_ids={"XLON": "AZN.L"},
        quote_unit="GBX",
        settlement_currency="GBP",
        tick_size=Decimal("1"),
        lot_size=Decimal("1"),
        provenance=Provenance(source_id="fix-self-check", synthetic=True),
    )
    order = Order(
        order_id=f"ord-fix-{tag.lower()}",
        client_order_id=f"CL-FIX-{tag}",
        proposal_id="prop-fix",
        leg_id="leg-1",
        account_id="ACC-DEMO-GBP-001",
        portfolio_id="PF-DEMO-001",
        broker_id="SIM-FIX",
        venue_id="XLON",
        instrument_id=instrument.instrument_id,
        side=Side.BUY,
        quantity=Decimal("1500"),
        order_type=OrderType.LIMIT,
        limit_price=Decimal("10450"),
        quote_unit="GBX",
        settlement_currency="GBP",
        created_at=_REFERENCE_CLOCK,
        correlation_id=f"corr-fix-{tag.lower()}",
    )
    return order, instrument


def _request(order: Order, symbol: str) -> NewOrderRequest:
    assert order.limit_price is not None
    return NewOrderRequest(
        cl_ord_id=order.client_order_id,
        symbol=symbol,
        side="1" if order.side == Side.BUY else "2",
        ord_type="2",
        order_qty=order.quantity,
        currency=order.settlement_currency,
        price=to_major(order.limit_price, order.quote_unit),
        time_in_force="0",
        account=order.account_id,
        correlation_id=order.correlation_id,
    )
