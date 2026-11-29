"""Transport-agnostic FIX 4.4 Session Engine with sequence recovery, GapFill, and PossDup handling."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import threading
import time
from typing import Callable, Dict, Optional

from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.observability.trace import ProtocolTracer
from fix_gateway.protocol.constants import (
    ADMIN_MSG_TYPES,
    BEGIN_STRING_FIX44,
    MsgType,
    SessionRejectReason,
    Tag,
)
from fix_gateway.protocol.dictionary import DataDictionary, ValidationError
from fix_gateway.protocol.message import (
    FixMessage,
    FixParseError,
    format_utc_timestamp,
    parse_utc_timestamp,
)
from fix_gateway.storage.base import SessionStore


@dataclass(frozen=True)
class SessionConfig:
    sender_comp_id: str
    target_comp_id: str
    role: str  # "initiator" or "acceptor"
    begin_string: str = BEGIN_STRING_FIX44
    heartbeat_interval_sec: int = 10
    sending_time_tolerance_sec: int = 120
    config_version: str = "1.0.0-local-sim"

    @property
    def session_id(self) -> str:
        return f"{self.begin_string}:{self.sender_comp_id}->{self.target_comp_id}"


class FixSessionEngine:
    """Implements FIX 4.4 session state machine decoupled from sockets/transports."""

    def __init__(
        self,
        config: SessionConfig,
        dictionary: DataDictionary,
        store: SessionStore,
        on_send_bytes: Callable[[bytes], None],
        on_app_message: Optional[Callable[[FixMessage], None]] = None,
        on_disconnect: Optional[Callable[[str], None]] = None,
        tracer: Optional[ProtocolTracer] = None,
        metrics: Optional[GatewayMetrics] = None,
    ) -> None:
        self.config = config
        self._dictionary = dictionary
        self._store = store
        self._on_send_bytes = on_send_bytes
        self._on_app_message = on_app_message
        self._on_disconnect = on_disconnect
        self._tracer = tracer
        self._metrics = metrics or GatewayMetrics()
        self._lock = threading.RLock()

        state = self._store.load_or_create_session(
            session_id=config.session_id,
            begin_string=config.begin_string,
            sender_comp_id=config.sender_comp_id,
            target_comp_id=config.target_comp_id,
            config_version=config.config_version,
        )
        self._next_in_seq: int = state.next_in_seq
        self._next_out_seq: int = state.next_out_seq
        self._logged_on: bool = False
        self._logout_sent: bool = False
        self._out_of_order_queue: Dict[int, FixMessage] = {}
        self._active_resend_end: Optional[int] = None
        self._last_sent_monotonic: float = time.monotonic()
        self._last_recv_monotonic: float = time.monotonic()
        self._pending_test_req_id: Optional[str] = None
        self._logon_event = threading.Event()
        self._logout_event = threading.Event()

        # Optional test/demo fault-injection hook: if set, callback(msg, seq) -> bool (False drops wire send while keeping persisted seq)
        self.outbound_wire_filter: Optional[Callable[[FixMessage, int], bool]] = None

    @property
    def session_id(self) -> str:
        return self.config.session_id

    @property
    def next_in_seq(self) -> int:
        with self._lock:
            return self._next_in_seq

    @property
    def next_out_seq(self) -> int:
        with self._lock:
            return self._next_out_seq

    @property
    def is_logged_on(self) -> bool:
        with self._lock:
            return self._logged_on

    def wait_for_logon(self, timeout: float = 5.0) -> bool:
        return self._logon_event.wait(timeout=timeout)

    def wait_for_logout(self, timeout: float = 5.0) -> bool:
        return self._logout_event.wait(timeout=timeout)

    def set_app_handler(self, handler: Callable[[FixMessage], None]) -> None:
        self._on_app_message = handler

    def set_send_handler(self, handler: Callable[[bytes], None]) -> None:
        self._on_send_bytes = handler

    def set_disconnect_handler(self, handler: Callable[[str], None]) -> None:
        self._on_disconnect = handler

    def on_transport_disconnected(self) -> None:
        with self._lock:
            self._logged_on = False
            self._logout_sent = False
            self._active_resend_end = None
            self._out_of_order_queue.clear()
            self._logon_event.clear()

    # ---- Outbound construction & dispatch ----

    def initiate_logon(self, reset_seq_num: bool = False) -> FixMessage:
        with self._lock:
            if reset_seq_num:
                self._reset_sequences_locked()
            msg = FixMessage()
            msg.set(Tag.MSG_TYPE, MsgType.LOGON)
            msg.set(Tag.ENCRYPT_METHOD, "0")
            msg.set(Tag.HEART_BT_INT, str(self.config.heartbeat_interval_sec))
            if reset_seq_num:
                msg.set(Tag.RESET_SEQ_NUM_FLAG, "Y")
            return self.send_message(msg, correlation_id="SESSION_LOGON")

    def send_logout(self, text: Optional[str] = None) -> FixMessage:
        with self._lock:
            self._logout_sent = True
            msg = FixMessage()
            msg.set(Tag.MSG_TYPE, MsgType.LOGOUT)
            if text:
                msg.set(Tag.TEXT, text)
            sent = self.send_message(msg, correlation_id="SESSION_LOGOUT")
            self._logged_on = False
            self._logon_event.clear()
            return sent

    def send_heartbeat(self, test_req_id: Optional[str] = None) -> FixMessage:
        msg = FixMessage()
        msg.set(Tag.MSG_TYPE, MsgType.HEARTBEAT)
        if test_req_id:
            msg.set(Tag.TEST_REQ_ID, test_req_id)
        return self.send_message(msg)

    def send_test_request(self, test_req_id: Optional[str] = None) -> FixMessage:
        req_id = test_req_id or f"TEST-{int(time.time() * 1000)}"
        with self._lock:
            self._pending_test_req_id = req_id
            msg = FixMessage()
            msg.set(Tag.MSG_TYPE, MsgType.TEST_REQUEST)
            msg.set(Tag.TEST_REQ_ID, req_id)
            return self.send_message(msg)

    def send_resend_request(self, begin_seq_no: int, end_seq_no: int = 0) -> FixMessage:
        msg = FixMessage()
        msg.set(Tag.MSG_TYPE, MsgType.RESEND_REQUEST)
        msg.set(Tag.BEGIN_SEQ_NO, str(begin_seq_no))
        msg.set(Tag.END_SEQ_NO, str(end_seq_no))
        self._metrics.inc("session.resend_requests_sent")
        return self.send_message(msg, correlation_id="SESSION_RECOVERY")

    def send_message(
        self,
        msg: FixMessage,
        correlation_id: Optional[str] = None,
    ) -> FixMessage:
        """Assign header & sequence number, persist, validate, trace, and emit to transport."""
        with self._lock:
            seq = self._next_out_seq
            sending_time = format_utc_timestamp()
            out = msg.clone()
            out.set(Tag.BEGIN_STRING, self.config.begin_string)
            out.set(Tag.SENDER_COMP_ID, self.config.sender_comp_id)
            out.set(Tag.TARGET_COMP_ID, self.config.target_comp_id)
            out.set(Tag.MSG_SEQ_NUM, str(seq))
            out.set(Tag.SENDING_TIME, sending_time)

            self._dictionary.validate(out, check_envelope=False)
            wire = out.encode()
            wire_str = wire.decode("ascii")

            self._next_out_seq += 1
            self._store.store_message(
                session_id=self.session_id,
                direction="OUT",
                msg_seq_num=seq,
                msg_type=out.msg_type,
                sending_time=sending_time,
                raw_message=wire_str,
                poss_dup=False,
                correlation_id=correlation_id,
            )
            self._store.save_sequences(self.session_id, self._next_in_seq, self._next_out_seq)
            self._last_sent_monotonic = time.monotonic()
            self._metrics.inc(f"fix.out.msg_type.{out.msg_type}")

            should_transmit = True
            if self.outbound_wire_filter is not None:
                should_transmit = bool(self.outbound_wire_filter(out, seq))

            if self._tracer is not None:
                self._tracer.record(
                    session_id=self.session_id,
                    direction="OUT",
                    message=out,
                    correlation_id=correlation_id,
                    note=None if should_transmit else "DROPPED_BY_FAULT_INJECTION",
                )

            if should_transmit:
                self._on_send_bytes(wire)
            else:
                self._metrics.inc("session.fault_injected_drops")
            return out

    def _send_wire_without_seq_increment(
        self,
        msg: FixMessage,
        correlation_id: Optional[str] = None,
        note: Optional[str] = None,
    ) -> None:
        """Transmit a PossDup replay or GapFill message without advancing next_out_seq."""
        self._dictionary.validate(msg, check_envelope=False)
        wire = msg.encode()
        self._last_sent_monotonic = time.monotonic()
        self._metrics.inc(f"fix.out.resend.msg_type.{msg.msg_type}")
        if self._tracer is not None:
            self._tracer.record(
                session_id=self.session_id,
                direction="OUT",
                message=msg,
                correlation_id=correlation_id,
                note=note or "RESEND_POSS_DUP",
            )
        self._on_send_bytes(wire)

    def _send_session_reject(
        self,
        ref_seq_num: int,
        ref_tag_id: Optional[int],
        ref_msg_type: Optional[str],
        reason: SessionRejectReason,
        text: str,
    ) -> None:
        rej = FixMessage()
        rej.set(Tag.MSG_TYPE, MsgType.REJECT)
        rej.set(Tag.REF_SEQ_NUM, str(ref_seq_num))
        if ref_tag_id is not None:
            rej.set(Tag.REF_TAG_ID, str(ref_tag_id))
        if ref_msg_type:
            rej.set(Tag.REF_MSG_TYPE, ref_msg_type)
        rej.set(Tag.SESSION_REJECT_REASON, str(int(reason)))
        rej.set(Tag.TEXT, text)
        self._metrics.inc("session.rejects_sent")
        self.send_message(rej, correlation_id="SESSION_REJECT")

    # ---- Inbound wire frame handling ----

    def on_wire_message(self, raw_frame: bytes) -> None:
        with self._lock:
            self._last_recv_monotonic = time.monotonic()
            try:
                msg = FixMessage.decode(raw_frame, validate_framing=True)
            except FixParseError as exc:
                self._metrics.inc("session.garbled_messages")
                self._store.record_audit_event(
                    correlation_id="SESSION_PARSE_ERROR",
                    session_id=self.session_id,
                    event_type="FIX_PARSE_ERROR",
                    config_version=self.config.config_version,
                    payload={"error": str(exc)},
                    outcome="GARBLED_IGNORED",
                )
                return

            if self._tracer is not None:
                self._tracer.record(
                    session_id=self.session_id,
                    direction="IN",
                    message=msg,
                    correlation_id=msg.get(Tag.CL_ORD_ID),
                )
            self._metrics.inc(f"fix.in.msg_type.{msg.msg_type}")

            # Validate CompIDs and BeginString
            if (
                msg.get(Tag.BEGIN_STRING) != self.config.begin_string
                or msg.sender_comp_id != self.config.target_comp_id
                or msg.target_comp_id != self.config.sender_comp_id
            ):
                self._metrics.inc("session.comp_id_mismatch")
                if self._on_disconnect:
                    self._on_disconnect("Invalid BeginString/SenderCompID/TargetCompID")
                return

            # Validate against FIX 4.4 XML Data Dictionary
            seq_num = msg.seq_num or 1
            try:
                self._dictionary.validate(msg, check_envelope=True)
            except ValidationError as exc:
                self._metrics.inc("session.dictionary_validation_errors")
                self._send_session_reject(
                    ref_seq_num=seq_num,
                    ref_tag_id=exc.ref_tag_id,
                    ref_msg_type=exc.ref_msg_type,
                    reason=exc.reject_reason,
                    text=str(exc),
                )
                if seq_num == self._next_in_seq:
                    self._next_in_seq += 1
                    self._store.save_sequences(self.session_id, self._next_in_seq, self._next_out_seq)
                    self._drain_out_of_order_queue()
                return

            # SendingTime accuracy check
            sending_time_str = msg.get(Tag.SENDING_TIME, "")
            if not self._validate_sending_time(sending_time_str):
                self._send_session_reject(
                    ref_seq_num=seq_num,
                    ref_tag_id=int(Tag.SENDING_TIME),
                    ref_msg_type=msg.msg_type,
                    reason=SessionRejectReason.SENDINGTIME_ACCURACY_PROBLEM,
                    text="SendingTime outside configured tolerance",
                )
                self.send_logout("SendingTime accuracy problem")
                if self._on_disconnect:
                    self._on_disconnect("SendingTime accuracy problem")
                return

            # PossDupFlag=Y requires OrigSendingTime <= SendingTime
            if msg.poss_dup:
                orig_ts = parse_utc_timestamp(msg.get(Tag.ORIG_SENDING_TIME, ""))
                send_ts = parse_utc_timestamp(sending_time_str)
                if orig_ts > send_ts:
                    self._send_session_reject(
                        ref_seq_num=seq_num,
                        ref_tag_id=int(Tag.ORIG_SENDING_TIME),
                        ref_msg_type=msg.msg_type,
                        reason=SessionRejectReason.SENDINGTIME_ACCURACY_PROBLEM,
                        text="OrigSendingTime is later than SendingTime",
                    )
                    self.send_logout("OrigSendingTime after SendingTime")
                    if self._on_disconnect:
                        self._on_disconnect("OrigSendingTime after SendingTime")
                    return

            # Special handling for Logon before logged on
            if msg.msg_type == MsgType.LOGON:
                self._handle_logon(msg)
                return

            if not self._logged_on and msg.msg_type != MsgType.LOGOUT:
                if self._on_disconnect:
                    self._on_disconnect("First message must be Logon (35=A)")
                return

            # SequenceReset in Reset mode (GapFillFlag != Y) bypasses sequence number check
            if msg.msg_type == MsgType.SEQUENCE_RESET and msg.get(Tag.GAP_FILL_FLAG) != "Y":
                self._handle_sequence_reset_hard(msg)
                return

            # Sequence number evaluation
            incoming_seq = msg.seq_num
            assert incoming_seq is not None

            if incoming_seq < self._next_in_seq:
                if msg.poss_dup:
                    self._metrics.inc("session.poss_dup_ignored")
                    self._store.record_audit_event(
                        correlation_id=msg.get(Tag.CL_ORD_ID) or "SESSION_POSSDUP",
                        session_id=self.session_id,
                        event_type="POSS_DUP_IGNORED",
                        config_version=self.config.config_version,
                        payload={"msg_seq_num": incoming_seq, "expected": self._next_in_seq, "msg_type": msg.msg_type},
                        outcome="IGNORED_ALREADY_PROCESSED",
                    )
                    return
                reason = f"MsgSeqNum too low, expecting {self._next_in_seq} but received {incoming_seq}"
                self._metrics.inc("session.seq_too_low_disconnects")
                self.send_logout(reason)
                if self._on_disconnect:
                    self._on_disconnect(reason)
                return

            if incoming_seq > self._next_in_seq:
                # ResendRequest with higher seq must still be serviced so both sides don't deadlock
                if msg.msg_type == MsgType.RESEND_REQUEST:
                    self._handle_resend_request(msg)
                self._out_of_order_queue[incoming_seq] = msg
                self._metrics.inc("session.sequence_gaps_detected")
                if self._active_resend_end is None or incoming_seq > self._active_resend_end:
                    self._active_resend_end = incoming_seq
                    self.send_resend_request(self._next_in_seq, 0)
                return

            # Exact expected sequence number!
            self._process_in_order_message(msg)
            self._drain_out_of_order_queue()

    def _process_in_order_message(self, msg: FixMessage) -> None:
        incoming_seq = msg.seq_num
        assert incoming_seq is not None

        if msg.msg_type == MsgType.SEQUENCE_RESET and msg.get(Tag.GAP_FILL_FLAG) == "Y":
            new_seq = msg.get_int(Tag.NEW_SEQ_NO) or 0
            if new_seq <= self._next_in_seq:
                self._send_session_reject(
                    ref_seq_num=incoming_seq,
                    ref_tag_id=int(Tag.NEW_SEQ_NO),
                    ref_msg_type=MsgType.SEQUENCE_RESET,
                    reason=SessionRejectReason.VALUE_IS_INCORRECT,
                    text=f"SequenceReset-GapFill NewSeqNo ({new_seq}) must be > {self._next_in_seq}",
                )
                return
            self._next_in_seq = new_seq
            self._store.save_sequences(self.session_id, self._next_in_seq, self._next_out_seq)
            self._metrics.inc("session.gap_fills_received")
            if self._active_resend_end is not None and self._next_in_seq > self._active_resend_end:
                self._active_resend_end = None
            return

        # Persist inbound message and advance expected sequence number
        self._store.store_message(
            session_id=self.session_id,
            direction="IN",
            msg_seq_num=incoming_seq,
            msg_type=msg.msg_type,
            sending_time=msg.get(Tag.SENDING_TIME, ""),
            raw_message=msg.to_wire_str(),
            poss_dup=msg.poss_dup,
            correlation_id=msg.get(Tag.CL_ORD_ID),
        )
        self._next_in_seq += 1
        self._store.save_sequences(self.session_id, self._next_in_seq, self._next_out_seq)
        if self._active_resend_end is not None and self._next_in_seq > self._active_resend_end:
            self._active_resend_end = None

        # Dispatch by MsgType
        mtype = msg.msg_type
        if mtype == MsgType.HEARTBEAT:
            if msg.get(Tag.TEST_REQ_ID) == self._pending_test_req_id:
                self._pending_test_req_id = None
            self._metrics.inc("session.heartbeats_received")
        elif mtype == MsgType.TEST_REQUEST:
            self.send_heartbeat(test_req_id=msg.get(Tag.TEST_REQ_ID))
        elif mtype == MsgType.RESEND_REQUEST:
            self._handle_resend_request(msg)
        elif mtype == MsgType.REJECT:
            self._metrics.inc("session.rejects_received")
        elif mtype == MsgType.LOGOUT:
            self._handle_logout(msg)
        elif mtype not in ADMIN_MSG_TYPES:
            if self._on_app_message is not None:
                self._on_app_message(msg)

    def _drain_out_of_order_queue(self) -> None:
        stale_keys = [k for k in self._out_of_order_queue if k < self._next_in_seq]
        for k in stale_keys:
            self._out_of_order_queue.pop(k, None)
        while self._next_in_seq in self._out_of_order_queue:
            queued = self._out_of_order_queue.pop(self._next_in_seq)
            self._process_in_order_message(queued)
        if not self._out_of_order_queue:
            self._active_resend_end = None

    def _handle_logon(self, msg: FixMessage) -> None:
        reset_flag = msg.get(Tag.RESET_SEQ_NUM_FLAG) == "Y"
        if reset_flag:
            if self.config.role == "acceptor":
                self._reset_sequences_locked()
            else:
                # Initiator already reset before sending Logon(141=Y)
                self._next_in_seq = 1
                self._store.save_sequences(self.session_id, self._next_in_seq, self._next_out_seq)

        incoming_seq = msg.seq_num or 1
        if incoming_seq < self._next_in_seq:
            reason = f"Logon MsgSeqNum too low, expecting {self._next_in_seq} but received {incoming_seq}"
            self._metrics.inc("session.seq_too_low_disconnects")
            self.send_logout(reason)
            if self._on_disconnect:
                self._on_disconnect(reason)
            return

        gap_detected = incoming_seq > self._next_in_seq

        if not gap_detected:
            self._store.store_message(
                session_id=self.session_id,
                direction="IN",
                msg_seq_num=incoming_seq,
                msg_type=MsgType.LOGON,
                sending_time=msg.get(Tag.SENDING_TIME, ""),
                raw_message=msg.to_wire_str(),
                poss_dup=msg.poss_dup,
                correlation_id="SESSION_LOGON",
            )
            self._next_in_seq += 1
            self._store.save_sequences(self.session_id, self._next_in_seq, self._next_out_seq)
        else:
            # Queue the Logon seq or let GapFill skip it when ResendRequest is answered
            self._out_of_order_queue[incoming_seq] = msg

        self._logged_on = True
        self._logout_sent = False
        self._logout_event.clear()
        self._metrics.inc("session.logons_completed")

        if self.config.role == "acceptor":
            resp = FixMessage()
            resp.set(Tag.MSG_TYPE, MsgType.LOGON)
            resp.set(Tag.ENCRYPT_METHOD, "0")
            resp.set(Tag.HEART_BT_INT, msg.get(Tag.HEART_BT_INT, str(self.config.heartbeat_interval_sec)))
            if reset_flag:
                resp.set(Tag.RESET_SEQ_NUM_FLAG, "Y")
            self.send_message(resp, correlation_id="SESSION_LOGON")

        self._logon_event.set()

        if gap_detected:
            self._metrics.inc("session.sequence_gaps_detected")
            self._active_resend_end = incoming_seq
            self.send_resend_request(self._next_in_seq, 0)

    def _handle_logout(self, msg: FixMessage) -> None:
        self._logged_on = False
        self._logon_event.clear()
        if not self._logout_sent:
            self.send_logout("Logout acknowledged")
        self._logout_event.set()
        if self._on_disconnect:
            self._on_disconnect(msg.get(Tag.TEXT) or "Peer logged out")

    def _handle_sequence_reset_hard(self, msg: FixMessage) -> None:
        new_seq = msg.get_int(Tag.NEW_SEQ_NO) or 0
        if new_seq < self._next_in_seq:
            self._send_session_reject(
                ref_seq_num=msg.seq_num or 1,
                ref_tag_id=int(Tag.NEW_SEQ_NO),
                ref_msg_type=MsgType.SEQUENCE_RESET,
                reason=SessionRejectReason.VALUE_IS_INCORRECT,
                text=f"Cannot reset sequence backwards from {self._next_in_seq} to {new_seq}",
            )
            return
        self._next_in_seq = new_seq
        self._store.save_sequences(self.session_id, self._next_in_seq, self._next_out_seq)
        self._drain_out_of_order_queue()

    def _handle_resend_request(self, msg: FixMessage) -> None:
        begin_seq = msg.get_int(Tag.BEGIN_SEQ_NO) or 1
        end_seq = msg.get_int(Tag.END_SEQ_NO)
        if end_seq is None:
            end_seq = 0
        self._metrics.inc("session.resend_requests_received")

        latest_sent = self._next_out_seq - 1
        effective_end = latest_sent if end_seq == 0 or end_seq > latest_sent else end_seq
        if begin_seq > effective_end:
            return

        stored = self._store.get_outbound_messages(self.session_id, begin_seq, effective_end)
        by_seq = {m.msg_seq_num: m for m in stored}

        gap_start: Optional[int] = None

        def flush_gap_fill(new_seq_no: int) -> None:
            nonlocal gap_start
            if gap_start is None:
                return
            gf = FixMessage()
            gf.set(Tag.BEGIN_STRING, self.config.begin_string)
            gf.set(Tag.MSG_TYPE, MsgType.SEQUENCE_RESET)
            gf.set(Tag.SENDER_COMP_ID, self.config.sender_comp_id)
            gf.set(Tag.TARGET_COMP_ID, self.config.target_comp_id)
            gf.set(Tag.MSG_SEQ_NUM, str(gap_start))
            gf.set(Tag.POSS_DUP_FLAG, "Y")
            now_ts = format_utc_timestamp()
            gf.set(Tag.SENDING_TIME, now_ts)
            gf.set(Tag.ORIG_SENDING_TIME, now_ts)
            gf.set(Tag.GAP_FILL_FLAG, "Y")
            gf.set(Tag.NEW_SEQ_NO, str(new_seq_no))
            self._metrics.inc("session.gap_fills_sent")
            self._send_wire_without_seq_increment(gf, correlation_id="SESSION_RECOVERY", note="GAP_FILL")
            gap_start = None

        for seq in range(begin_seq, effective_end + 1):
            rec = by_seq.get(seq)
            if rec is None or rec.msg_type in ADMIN_MSG_TYPES:
                if gap_start is None:
                    gap_start = seq
                continue

            # Flush any pending admin gap before resending this application message
            flush_gap_fill(seq)

            replay = FixMessage.decode(rec.raw_message, validate_framing=True)
            orig_time = replay.get(Tag.SENDING_TIME, rec.sending_time)
            replay.set(Tag.POSS_DUP_FLAG, "Y")
            replay.set(Tag.ORIG_SENDING_TIME, orig_time)
            replay.set(Tag.SENDING_TIME, format_utc_timestamp())
            self._metrics.inc("session.app_messages_resent")
            self._send_wire_without_seq_increment(
                replay,
                correlation_id=rec.correlation_id,
                note=f"RESEND_SEQ_{seq}",
            )

        flush_gap_fill(effective_end + 1)

    def _validate_sending_time(self, raw_ts: str) -> bool:
        try:
            dt = parse_utc_timestamp(raw_ts)
        except ValueError:
            return False
        delta = abs((datetime.now(timezone.utc) - dt).total_seconds())
        return delta <= self.config.sending_time_tolerance_sec

    def _reset_sequences_locked(self) -> None:
        self._store.reset_session(self.session_id)
        self._next_in_seq = 1
        self._next_out_seq = 1
        self._out_of_order_queue.clear()
        self._active_resend_end = None

    def check_heartbeat(self) -> None:
        """Periodic liveness check: send Heartbeat or TestRequest if idle."""
        with self._lock:
            if not self._logged_on:
                return
            now = time.monotonic()
            hb = float(self.config.heartbeat_interval_sec)
            if now - self._last_sent_monotonic >= hb:
                self.send_heartbeat()
            if now - self._last_recv_monotonic >= hb * 1.5 and self._pending_test_req_id is None:
                self.send_test_request()
