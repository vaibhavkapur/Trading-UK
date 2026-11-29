"""FIX 4.4 message model, wire serialization/deserialization, and timestamp utilities."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Dict, Iterable, List, Optional, Tuple, Union

from .constants import BEGIN_STRING_FIX44, SENSITIVE_TAGS, SOH, Tag

HEADER_ORDER = (
    int(Tag.BEGIN_STRING),
    int(Tag.BODY_LENGTH),
    int(Tag.MSG_TYPE),
    int(Tag.SENDER_COMP_ID),
    int(Tag.TARGET_COMP_ID),
    int(Tag.MSG_SEQ_NUM),
    int(Tag.POSS_DUP_FLAG),
    int(Tag.POSS_RESEND),
    int(Tag.SENDING_TIME),
    int(Tag.ORIG_SENDING_TIME),
)
HEADER_TAGS = frozenset(HEADER_ORDER)
TRAILER_TAGS = frozenset({int(Tag.CHECKSUM)})


class FixParseError(ValueError):
    """Raised when a raw FIX wire frame fails structural parsing or checksum validation."""

    def __init__(
        self,
        message: str,
        ref_tag_id: Optional[int] = None,
        reject_reason: int = 99,
    ) -> None:
        super().__init__(message)
        self.ref_tag_id = ref_tag_id
        self.reject_reason = reject_reason


def compute_checksum(payload: bytes) -> str:
    """Compute FIX 3-digit zero-padded modulo-256 checksum over bytes preceding tag 10."""
    return f"{sum(payload) % 256:03d}"


def format_utc_timestamp(dt: Optional[datetime] = None) -> str:
    """Format a datetime as FIX 4.4 UTCTimestamp: YYYYMMDD-HH:MM:SS.sss (UTC)."""
    if dt is None:
        dt = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    ms = dt.microsecond // 1000
    return dt.strftime("%Y%m%d-%H:%M:%S") + f".{ms:03d}"


def parse_utc_timestamp(raw: str) -> datetime:
    """Parse FIX 4.4 UTCTimestamp (with or without milliseconds) into timezone-aware UTC datetime."""
    for fmt in ("%Y%m%d-%H:%M:%S.%f", "%Y%m%d-%H:%M:%S"):
        try:
            dt = datetime.strptime(raw, fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise ValueError(f"Invalid FIX UTCTimestamp: {raw!r}")


class FixMessage:
    """Ordered FIX 4.4 tag-value message supporting deterministic wire framing."""

    def __init__(
        self,
        fields: Optional[Iterable[Tuple[int, str]]] = None,
        begin_string: str = BEGIN_STRING_FIX44,
    ) -> None:
        self._fields: Dict[int, str] = {}
        self._order: List[int] = []
        self._begin_string = begin_string
        if fields:
            for tag, value in fields:
                self.set(tag, value)

    def set(self, tag: Union[int, Tag], value: Union[str, int, Decimal]) -> "FixMessage":
        tag_int = int(tag)
        str_val = str(value)
        if tag_int not in self._fields:
            self._order.append(tag_int)
        self._fields[tag_int] = str_val
        if tag_int == int(Tag.BEGIN_STRING):
            self._begin_string = str_val
        return self

    def get(self, tag: Union[int, Tag], default: Optional[str] = None) -> Optional[str]:
        return self._fields.get(int(tag), default)

    def get_int(self, tag: Union[int, Tag], default: Optional[int] = None) -> Optional[int]:
        raw = self._fields.get(int(tag))
        if raw is None:
            return default
        return int(raw)

    def get_decimal(
        self, tag: Union[int, Tag], default: Optional[Decimal] = None
    ) -> Optional[Decimal]:
        raw = self._fields.get(int(tag))
        if raw is None:
            return default
        return Decimal(raw)

    def has(self, tag: Union[int, Tag]) -> bool:
        return int(tag) in self._fields

    def remove(self, tag: Union[int, Tag]) -> None:
        tag_int = int(tag)
        if tag_int in self._fields:
            del self._fields[tag_int]
            self._order = [t for t in self._order if t != tag_int]

    def items(self) -> List[Tuple[int, str]]:
        return [(t, self._fields[t]) for t in self._order]

    @property
    def msg_type(self) -> str:
        return self._fields.get(int(Tag.MSG_TYPE), "")

    @property
    def seq_num(self) -> Optional[int]:
        return self.get_int(Tag.MSG_SEQ_NUM)

    @property
    def sender_comp_id(self) -> str:
        return self._fields.get(int(Tag.SENDER_COMP_ID), "")

    @property
    def target_comp_id(self) -> str:
        return self._fields.get(int(Tag.TARGET_COMP_ID), "")

    @property
    def poss_dup(self) -> bool:
        return self._fields.get(int(Tag.POSS_DUP_FLAG)) == "Y"

    def clone(self) -> "FixMessage":
        return FixMessage(self.items(), begin_string=self._begin_string)

    def encode(self) -> bytes:
        """Encode to standard FIX 4.4 SOH-delimited wire bytes with recalculated BodyLength & CheckSum."""
        begin_string = self._fields.get(int(Tag.BEGIN_STRING), self._begin_string)
        if int(Tag.MSG_TYPE) not in self._fields:
            raise ValueError("Cannot encode FIX message without MsgType (tag 35)")

        body_parts: List[str] = []
        # Canonical header tags after 8 and 9
        for tag_int in HEADER_ORDER[2:]:
            if tag_int in self._fields:
                body_parts.append(f"{tag_int}={self._fields[tag_int]}{SOH}")

        # Application / non-standard-header body fields in insertion order
        for tag_int in self._order:
            if tag_int in HEADER_TAGS or tag_int in TRAILER_TAGS:
                continue
            body_parts.append(f"{tag_int}={self._fields[tag_int]}{SOH}")

        body_bytes = "".join(body_parts).encode("ascii")
        prefix = f"8={begin_string}{SOH}9={len(body_bytes)}{SOH}".encode("ascii")
        without_checksum = prefix + body_bytes
        checksum = compute_checksum(without_checksum)
        return without_checksum + f"10={checksum}{SOH}".encode("ascii")

    def to_wire_str(self) -> str:
        return self.encode().decode("ascii")

    def to_human_readable(self, redact_sensitive: bool = True) -> str:
        """Format wire message with '|' separator and optional redaction of secret tags."""
        raw = self.to_wire_str()
        parts = [p for p in raw.split(SOH) if p]
        if not redact_sensitive:
            return "|".join(parts)
        redacted: List[str] = []
        for part in parts:
            tag_s, _, val = part.partition("=")
            if tag_s.isdigit() and int(tag_s) in SENSITIVE_TAGS:
                redacted.append(f"{tag_s}=<REDACTED>")
            else:
                redacted.append(f"{tag_s}={val}")
        return "|".join(redacted)

    @classmethod
    def decode(cls, raw: Union[bytes, str], validate_framing: bool = True) -> "FixMessage":
        """Parse raw SOH-delimited FIX wire bytes/string and validate BodyLength & CheckSum."""
        if isinstance(raw, str):
            raw_bytes = raw.encode("ascii")
        else:
            raw_bytes = raw

        if not raw_bytes or not raw_bytes.endswith(b"\x01"):
            raise FixParseError("FIX message must be non-empty and terminate with SOH (0x01)")

        tokens = raw_bytes[:-1].split(b"\x01")
        if len(tokens) < 4:
            raise FixParseError("FIX message too short; missing required envelope fields")

        parsed: List[Tuple[int, str]] = []
        seen_tags = set()
        for tok in tokens:
            if b"=" not in tok:
                raise FixParseError(f"Malformed FIX field without '=': {tok!r}", reject_reason=6)
            tag_b, val_b = tok.split(b"=", 1)
            if not tag_b.isdigit():
                raise FixParseError(f"Non-numeric FIX tag: {tag_b!r}", reject_reason=0)
            tag_int = int(tag_b)
            try:
                val_str = val_b.decode("ascii")
            except UnicodeDecodeError as exc:
                raise FixParseError(
                    f"Non-ASCII value in tag {tag_int}", ref_tag_id=tag_int, reject_reason=6
                ) from exc
            if val_str == "":
                raise FixParseError(
                    f"Tag {tag_int} specified without value",
                    ref_tag_id=tag_int,
                    reject_reason=4,
                )
            if tag_int in seen_tags:
                raise FixParseError(
                    f"Duplicate tag {tag_int} in non-repeating-group message",
                    ref_tag_id=tag_int,
                    reject_reason=99,
                )
            seen_tags.add(tag_int)
            parsed.append((tag_int, val_str))

        if validate_framing:
            if parsed[0][0] != int(Tag.BEGIN_STRING):
                raise FixParseError("First tag must be BeginString (8)", ref_tag_id=8, reject_reason=1)
            if parsed[1][0] != int(Tag.BODY_LENGTH):
                raise FixParseError("Second tag must be BodyLength (9)", ref_tag_id=9, reject_reason=1)
            if parsed[2][0] != int(Tag.MSG_TYPE):
                raise FixParseError("Third tag must be MsgType (35)", ref_tag_id=35, reject_reason=1)
            if parsed[-1][0] != int(Tag.CHECKSUM):
                raise FixParseError("Last tag must be CheckSum (10)", ref_tag_id=10, reject_reason=1)

            # Verify BodyLength (bytes between '9=...\x01' and '10=...')
            idx_body_start = raw_bytes.find(b"\x01", raw_bytes.find(b"\x01") + 1) + 1
            idx_checksum = raw_bytes.rfind(b"\x0110=")
            if idx_checksum == -1:
                raise FixParseError("Missing CheckSum (10) boundary", ref_tag_id=10, reject_reason=1)
            idx_checksum += 1  # start of '10='

            actual_body_len = idx_checksum - idx_body_start
            try:
                declared_body_len = int(parsed[1][1])
            except ValueError as exc:
                raise FixParseError(
                    f"Invalid BodyLength value: {parsed[1][1]!r}",
                    ref_tag_id=9,
                    reject_reason=6,
                ) from exc
            if declared_body_len != actual_body_len:
                raise FixParseError(
                    f"BodyLength mismatch: declared={declared_body_len}, actual={actual_body_len}",
                    ref_tag_id=9,
                    reject_reason=6,
                )

            # Verify CheckSum
            declared_cs = parsed[-1][1]
            expected_cs = compute_checksum(raw_bytes[:idx_checksum])
            if declared_cs != expected_cs:
                raise FixParseError(
                    f"CheckSum mismatch: declared={declared_cs}, expected={expected_cs}",
                    ref_tag_id=10,
                    reject_reason=6,
                )

        return cls(parsed)
