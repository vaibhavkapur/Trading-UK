"""Session protocol tests: Logon, Heartbeat, TestRequest, Reject, Sequence Gap, ResendRequest, GapFill, PossDup."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fix_gateway.observability.metrics import GatewayMetrics
from fix_gateway.protocol.constants import MsgType, SessionRejectReason, Tag
from fix_gateway.protocol.dictionary import DataDictionary
from fix_gateway.protocol.message import FixMessage, format_utc_timestamp
from fix_gateway.session.engine import FixSessionEngine, SessionConfig
from fix_gateway.storage.sqlite_store import SqliteGatewayStore


class InMemoryWirePair:
    """Connects an Initiator and Acceptor FixSessionEngine directly in memory for deterministic session tests."""

    def __init__(self, dictionary: DataDictionary) -> None:
        self.init_store = SqliteGatewayStore(":memory:")
        self.acc_store = SqliteGatewayStore(":memory:")
        self.init_metrics = GatewayMetrics()
        self.acc_metrics = GatewayMetrics()
        self.init_app_msgs: list[FixMessage] = []
        self.acc_app_msgs: list[FixMessage] = []
        self.init_sent_frames: list[bytes] = []
        self.acc_sent_frames: list[bytes] = []
        self.init_disconnects: list[str] = []
        self.acc_disconnects: list[str] = []
        self.drop_to_init = False

        self.initiator = FixSessionEngine(
            config=SessionConfig(
                sender_comp_id="INIT", target_comp_id="ACC", role="initiator", heartbeat_interval_sec=5
            ),
            dictionary=dictionary,
            store=self.init_store,
            on_send_bytes=self._init_to_acc,
            on_app_message=self.init_app_msgs.append,
            on_disconnect=self.init_disconnects.append,
            metrics=self.init_metrics,
        )
        self.acceptor = FixSessionEngine(
            config=SessionConfig(
                sender_comp_id="ACC", target_comp_id="INIT", role="acceptor", heartbeat_interval_sec=5
            ),
            dictionary=dictionary,
            store=self.acc_store,
            on_send_bytes=self._acc_to_init,
            on_app_message=self.acc_app_msgs.append,
            on_disconnect=self.acc_disconnects.append,
            metrics=self.acc_metrics,
        )

    def _init_to_acc(self, wire: bytes) -> None:
        self.init_sent_frames.append(wire)
        self.acceptor.on_wire_message(wire)

    def _acc_to_init(self, wire: bytes) -> None:
        self.acc_sent_frames.append(wire)
        if not self.drop_to_init:
            self.initiator.on_wire_message(wire)

    def close(self) -> None:
        self.init_store.close()
        self.acc_store.close()


class TestSessionAndRecovery(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dictionary = DataDictionary.from_xml(PROJECT_ROOT / "configs" / "FIX44.xml")

    def _make_exec_report(self, cl_ord_id: str, exec_id: str, exec_type: str = "0", ord_status: str = "0") -> FixMessage:
        msg = FixMessage()
        msg.set(Tag.MSG_TYPE, MsgType.EXECUTION_REPORT)
        msg.set(Tag.ORDER_ID, "OID-1")
        msg.set(Tag.CL_ORD_ID, cl_ord_id)
        msg.set(Tag.EXEC_ID, exec_id)
        msg.set(Tag.EXEC_TYPE, exec_type)
        msg.set(Tag.ORD_STATUS, ord_status)
        msg.set(Tag.SYMBOL, "AZN.L")
        msg.set(Tag.SIDE, "1")
        msg.set(Tag.LEAVES_QTY, "100")
        msg.set(Tag.CUM_QTY, "0")
        msg.set(Tag.AVG_PX, "0")
        return msg

    def test_logon_test_request_heartbeat_and_logout(self) -> None:
        pair = InMemoryWirePair(self.dictionary)
        try:
            pair.initiator.initiate_logon()
            self.assertTrue(pair.initiator.is_logged_on)
            self.assertTrue(pair.acceptor.is_logged_on)
            self.assertEqual(pair.initiator.next_in_seq, 2)
            self.assertEqual(pair.initiator.next_out_seq, 2)

            pair.initiator.send_test_request("TR-42")
            self.assertEqual(pair.init_metrics.get("session.heartbeats_received"), 1)
            last_acc_msg = FixMessage.decode(pair.acc_sent_frames[-1])
            self.assertEqual(last_acc_msg.msg_type, MsgType.HEARTBEAT)
            self.assertEqual(last_acc_msg.get(Tag.TEST_REQ_ID), "TR-42")

            pair.initiator.send_logout("Done")
            self.assertFalse(pair.initiator.is_logged_on)
            self.assertFalse(pair.acceptor.is_logged_on)
            self.assertGreaterEqual(len(pair.init_disconnects), 1)
        finally:
            pair.close()

    def test_sequence_gap_triggers_resend_and_gap_fill_in_order(self) -> None:
        pair = InMemoryWirePair(self.dictionary)
        try:
            pair.initiator.initiate_logon()
            # Acceptor sends: seq 2 (Heartbeat - admin), seq 3 (ExecReport #1), seq 4 (ExecReport #2)
            # Drop seq 2 and seq 3 on wire so Initiator receives seq 4 directly -> gap!
            pair.drop_to_init = True
            pair.acceptor.send_heartbeat()  # seq 2 (admin -> should become GapFill)
            pair.acceptor.send_message(self._make_exec_report("ORD-1", "EX-1"))  # seq 3 (app -> resent PossDup)
            pair.drop_to_init = False
            pair.acceptor.send_message(self._make_exec_report("ORD-1", "EX-2", "F", "2"))  # seq 4 (triggers ResendRequest)

            # Initiator must have recovered seq 2 (GapFill), seq 3 (EX-1), and then drained queued seq 4 (EX-2) IN ORDER!
            self.assertEqual(pair.initiator.next_in_seq, 5)
            self.assertEqual([m.get(Tag.EXEC_ID) for m in pair.init_app_msgs], ["EX-1", "EX-2"])
            self.assertTrue(pair.init_app_msgs[0].poss_dup)
            self.assertFalse(pair.init_app_msgs[1].poss_dup)
            self.assertEqual(pair.init_metrics.get("session.resend_requests_sent"), 1)
            self.assertEqual(pair.acc_metrics.get("session.gap_fills_sent"), 1)
            # EndSeqNo=0 requests through latest sent seq (3 and 4); duplicate seq 4 is suppressed via PossDup
            self.assertEqual(pair.acc_metrics.get("session.app_messages_resent"), 2)
            self.assertEqual(pair.init_metrics.get("session.poss_dup_ignored"), 1)
        finally:
            pair.close()

    def test_poss_dup_duplicate_sequence_ignored_safely(self) -> None:
        pair = InMemoryWirePair(self.dictionary)
        try:
            pair.initiator.initiate_logon()
            sent = pair.acceptor.send_message(self._make_exec_report("ORD-1", "EX-1"))
            self.assertEqual(len(pair.init_app_msgs), 1)
            self.assertEqual(pair.initiator.next_in_seq, 3)

            # Replay seq 2 with PossDupFlag=Y & OrigSendingTime
            replay = sent.clone()
            replay.set(Tag.POSS_DUP_FLAG, "Y")
            replay.set(Tag.ORIG_SENDING_TIME, sent.get(Tag.SENDING_TIME, format_utc_timestamp()))
            replay.set(Tag.SENDING_TIME, format_utc_timestamp())
            pair.initiator.on_wire_message(replay.encode())

            # Must not re-dispatch to app or alter next_in_seq
            self.assertEqual(len(pair.init_app_msgs), 1)
            self.assertEqual(pair.initiator.next_in_seq, 3)
            self.assertEqual(pair.init_metrics.get("session.poss_dup_ignored"), 1)
        finally:
            pair.close()

    def test_seq_too_low_without_poss_dup_triggers_logout_and_disconnect(self) -> None:
        pair = InMemoryWirePair(self.dictionary)
        try:
            pair.initiator.initiate_logon()
            sent = pair.acceptor.send_message(self._make_exec_report("ORD-1", "EX-1"))
            # Resend seq 2 WITHOUT PossDupFlag -> fatal session violation
            pair.initiator.on_wire_message(sent.encode())
            self.assertEqual(pair.init_metrics.get("session.seq_too_low_disconnects"), 1)
            self.assertGreaterEqual(len(pair.init_disconnects), 1)
            self.assertFalse(pair.initiator.is_logged_on)
        finally:
            pair.close()

    def test_invalid_dictionary_message_produces_session_reject(self) -> None:
        pair = InMemoryWirePair(self.dictionary)
        try:
            pair.initiator.initiate_logon()
            # Craft message missing required TestReqID (112) for TestRequest (35=1)
            bad = FixMessage()
            bad.set(Tag.BEGIN_STRING, "FIX.4.4")
            bad.set(Tag.MSG_TYPE, MsgType.TEST_REQUEST)
            bad.set(Tag.SENDER_COMP_ID, "INIT")
            bad.set(Tag.TARGET_COMP_ID, "ACC")
            bad.set(Tag.MSG_SEQ_NUM, "2")
            bad.set(Tag.SENDING_TIME, format_utc_timestamp())
            pair.acceptor.on_wire_message(bad.encode())

            self.assertEqual(pair.acc_metrics.get("session.rejects_sent"), 1)
            rej = FixMessage.decode(pair.acc_sent_frames[-1])
            self.assertEqual(rej.msg_type, MsgType.REJECT)
            self.assertEqual(rej.get_int(Tag.REF_SEQ_NUM), 2)
            self.assertEqual(rej.get_int(Tag.REF_TAG_ID), int(Tag.TEST_REQ_ID))
            self.assertEqual(
                rej.get_int(Tag.SESSION_REJECT_REASON),
                int(SessionRejectReason.REQUIRED_TAG_MISSING),
            )
        finally:
            pair.close()

    def test_stale_sending_time_triggers_reject_and_logout(self) -> None:
        pair = InMemoryWirePair(self.dictionary)
        try:
            pair.initiator.initiate_logon()
            old_ts = format_utc_timestamp(datetime.now(timezone.utc) - timedelta(minutes=10))
            hb = FixMessage()
            hb.set(Tag.BEGIN_STRING, "FIX.4.4")
            hb.set(Tag.MSG_TYPE, MsgType.HEARTBEAT)
            hb.set(Tag.SENDER_COMP_ID, "INIT")
            hb.set(Tag.TARGET_COMP_ID, "ACC")
            hb.set(Tag.MSG_SEQ_NUM, "2")
            hb.set(Tag.SENDING_TIME, old_ts)
            pair.acceptor.on_wire_message(hb.encode())

            self.assertGreaterEqual(len(pair.acc_disconnects), 1)
            msgs = [FixMessage.decode(f) for f in pair.acc_sent_frames[-2:]]
            self.assertEqual(msgs[0].msg_type, MsgType.REJECT)
            self.assertEqual(
                msgs[0].get_int(Tag.SESSION_REJECT_REASON),
                int(SessionRejectReason.SENDINGTIME_ACCURACY_PROBLEM),
            )
            self.assertEqual(msgs[1].msg_type, MsgType.LOGOUT)
        finally:
            pair.close()


if __name__ == "__main__":
    unittest.main()
