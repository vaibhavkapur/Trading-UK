"""Unit tests for FIX 4.4 wire codec, stream framing, XML DataDictionary, and secret redaction."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from fix_gateway.observability.trace import ProtocolTracer
from fix_gateway.protocol.constants import MsgType, SessionRejectReason, Tag
from fix_gateway.protocol.dictionary import DataDictionary, ValidationError
from fix_gateway.protocol.message import FixMessage, FixParseError, format_utc_timestamp
from fix_gateway.transport.framing import FixStreamFramer


class TestProtocolAndDictionary(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dictionary = DataDictionary.from_xml(PROJECT_ROOT / "configs" / "FIX44.xml")

    def _sample_logon(self) -> FixMessage:
        msg = FixMessage()
        msg.set(Tag.BEGIN_STRING, "FIX.4.4")
        msg.set(Tag.MSG_TYPE, MsgType.LOGON)
        msg.set(Tag.SENDER_COMP_ID, "UK_BUY_OMS")
        msg.set(Tag.TARGET_COMP_ID, "SIM_LSE_VENUE")
        msg.set(Tag.MSG_SEQ_NUM, "1")
        msg.set(Tag.SENDING_TIME, format_utc_timestamp())
        msg.set(Tag.ENCRYPT_METHOD, "0")
        msg.set(Tag.HEART_BT_INT, "10")
        return msg

    def test_encode_decode_roundtrip_and_checksum(self) -> None:
        msg = self._sample_logon()
        wire = msg.encode()
        decoded = FixMessage.decode(wire, validate_framing=True)
        self.assertEqual(decoded.msg_type, MsgType.LOGON)
        self.assertEqual(decoded.seq_num, 1)
        self.assertEqual(decoded.sender_comp_id, "UK_BUY_OMS")
        self.assertEqual(decoded.target_comp_id, "SIM_LSE_VENUE")
        self.dictionary.validate(decoded, check_envelope=True)

    def test_corrupted_checksum_and_body_length_rejected(self) -> None:
        wire = self._sample_logon().encode()
        bad_checksum = wire[:-4] + b"999\x01"
        with self.assertRaises(FixParseError):
            FixMessage.decode(bad_checksum, validate_framing=True)

        bad_len = wire.replace(b"9=", b"9=9", 1)
        with self.assertRaises(FixParseError):
            FixMessage.decode(bad_len, validate_framing=True)

    def test_stream_framer_handles_partial_and_coalesced_chunks(self) -> None:
        f1 = self._sample_logon().encode()
        m2 = self._sample_logon()
        m2.set(Tag.MSG_SEQ_NUM, "2")
        f2 = m2.encode()

        combined = b"GARBAGE" + f1 + f2
        framer = FixStreamFramer()
        extracted = []
        # Feed 7 bytes at a time to exercise arbitrary TCP fragmentation
        for i in range(0, len(combined), 7):
            extracted.extend(framer.feed(combined[i : i + 7]))

        self.assertEqual(len(extracted), 2)
        self.assertEqual(FixMessage.decode(extracted[0]).seq_num, 1)
        self.assertEqual(FixMessage.decode(extracted[1]).seq_num, 2)

    def test_dictionary_rejects_missing_required_tag(self) -> None:
        msg = self._sample_logon()
        msg.remove(Tag.HEART_BT_INT)
        decoded = FixMessage.decode(msg.encode())
        with self.assertRaises(ValidationError) as ctx:
            self.dictionary.validate(decoded, check_envelope=True)
        self.assertEqual(ctx.exception.reject_reason, SessionRejectReason.REQUIRED_TAG_MISSING)
        self.assertEqual(ctx.exception.ref_tag_id, int(Tag.HEART_BT_INT))

    def test_dictionary_rejects_limit_order_without_price(self) -> None:
        msg = FixMessage()
        msg.set(Tag.BEGIN_STRING, "FIX.4.4")
        msg.set(Tag.MSG_TYPE, MsgType.NEW_ORDER_SINGLE)
        msg.set(Tag.SENDER_COMP_ID, "UK_BUY_OMS")
        msg.set(Tag.TARGET_COMP_ID, "SIM_LSE_VENUE")
        msg.set(Tag.MSG_SEQ_NUM, "2")
        msg.set(Tag.SENDING_TIME, format_utc_timestamp())
        msg.set(Tag.CL_ORD_ID, "ORD-1")
        msg.set(Tag.SYMBOL, "AZN.L")
        msg.set(Tag.SIDE, "1")
        msg.set(Tag.TRANSACT_TIME, format_utc_timestamp())
        msg.set(Tag.ORDER_QTY, "100")
        msg.set(Tag.ORD_TYPE, "2")  # Limit without Price (44)
        decoded = FixMessage.decode(msg.encode())
        with self.assertRaises(ValidationError) as ctx:
            self.dictionary.validate(decoded, check_envelope=True)
        self.assertEqual(ctx.exception.ref_tag_id, int(Tag.PRICE))

    def test_dictionary_rejects_poss_dup_without_orig_sending_time(self) -> None:
        msg = self._sample_logon()
        msg.set(Tag.POSS_DUP_FLAG, "Y")
        decoded = FixMessage.decode(msg.encode())
        with self.assertRaises(ValidationError) as ctx:
            self.dictionary.validate(decoded, check_envelope=True)
        self.assertEqual(ctx.exception.ref_tag_id, int(Tag.ORIG_SENDING_TIME))

    def test_dictionary_rejects_undefined_tag_and_invalid_enum(self) -> None:
        msg = self._sample_logon()
        msg.set(9999, "UNKNOWN")
        decoded = FixMessage.decode(msg.encode())
        with self.assertRaises(ValidationError) as ctx:
            self.dictionary.validate(decoded, check_envelope=True)
        self.assertEqual(ctx.exception.reject_reason, SessionRejectReason.UNDEFINED_TAG)

        msg2 = self._sample_logon()
        msg2.set(Tag.ENCRYPT_METHOD, "9")
        decoded2 = FixMessage.decode(msg2.encode())
        with self.assertRaises(ValidationError) as ctx2:
            self.dictionary.validate(decoded2, check_envelope=True)
        self.assertEqual(ctx2.exception.reject_reason, SessionRejectReason.VALUE_IS_INCORRECT)

    def test_sensitive_password_redacted_in_trace(self) -> None:
        msg = self._sample_logon()
        msg.set(Tag.USERNAME, "demo_user")
        msg.set(Tag.PASSWORD, "SUPER_SECRET_PASSWORD")
        readable = msg.to_human_readable(redact_sensitive=True)
        self.assertNotIn("SUPER_SECRET_PASSWORD", readable)
        self.assertIn("554=<REDACTED>", readable)

        tracer = ProtocolTracer(trace_path=None)
        entry = tracer.record("S1", "OUT", msg)
        self.assertNotIn("SUPER_SECRET_PASSWORD", entry["fix"])


if __name__ == "__main__":
    unittest.main()
