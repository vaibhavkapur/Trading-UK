"""FIX 4.4 XML Data Dictionary loader and strict message validator."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, FrozenSet, Optional, Set
import xml.etree.ElementTree as ET

from .constants import SessionRejectReason, Tag
from .message import FixMessage, parse_utc_timestamp


@dataclass(frozen=True)
class FieldSpec:
    number: int
    name: str
    field_type: str
    enums: FrozenSet[str]


@dataclass(frozen=True)
class MessageSpec:
    name: str
    msg_type: str
    category: str
    required_tags: FrozenSet[int]
    allowed_tags: FrozenSet[int]


class ValidationError(ValueError):
    """Raised when a FIX message violates the loaded XML data dictionary."""

    def __init__(
        self,
        message: str,
        ref_tag_id: Optional[int] = None,
        ref_msg_type: Optional[str] = None,
        reject_reason: SessionRejectReason = SessionRejectReason.OTHER,
    ) -> None:
        super().__init__(message)
        self.ref_tag_id = ref_tag_id
        self.ref_msg_type = ref_msg_type
        self.reject_reason = reject_reason


class DataDictionary:
    """Validates FIX 4.4 messages against a QuickFIX-compatible XML Data Dictionary."""

    def __init__(
        self,
        begin_string: str,
        fields_by_number: Dict[int, FieldSpec],
        header_required: FrozenSet[int],
        header_allowed: FrozenSet[int],
        trailer_required: FrozenSet[int],
        trailer_allowed: FrozenSet[int],
        messages: Dict[str, MessageSpec],
    ) -> None:
        self.begin_string = begin_string
        self.fields_by_number = fields_by_number
        self.header_required = header_required
        self.header_allowed = header_allowed
        self.trailer_required = trailer_required
        self.trailer_allowed = trailer_allowed
        self.messages = messages

    @classmethod
    def from_xml(cls, xml_path: Path) -> "DataDictionary":
        tree = ET.parse(str(xml_path))
        root = tree.getroot()
        fix_type = root.attrib.get("type", "FIX")
        major = root.attrib.get("major", "4")
        minor = root.attrib.get("minor", "4")
        begin_string = f"{fix_type}.{major}.{minor}"

        fields_by_number: Dict[int, FieldSpec] = {}
        name_to_number: Dict[str, int] = {}

        fields_el = root.find("fields")
        if fields_el is None:
            raise ValueError("Data dictionary XML missing <fields> section")

        for field_el in fields_el.findall("field"):
            number = int(field_el.attrib["number"])
            name = field_el.attrib["name"]
            ftype = field_el.attrib["type"]
            enums = frozenset(v.attrib["enum"] for v in field_el.findall("value"))
            fields_by_number[number] = FieldSpec(
                number=number, name=name, field_type=ftype, enums=enums
            )
            name_to_number[name] = number

        def parse_section(section_name: str) -> tuple[FrozenSet[int], FrozenSet[int]]:
            sec = root.find(section_name)
            req: Set[int] = set()
            allowed: Set[int] = set()
            if sec is not None:
                for f_el in sec.findall("field"):
                    num = name_to_number[f_el.attrib["name"]]
                    allowed.add(num)
                    if f_el.attrib.get("required") == "Y":
                        req.add(num)
            return frozenset(req), frozenset(allowed)

        header_req, header_allowed = parse_section("header")
        trailer_req, trailer_allowed = parse_section("trailer")

        messages: Dict[str, MessageSpec] = {}
        messages_el = root.find("messages")
        if messages_el is None:
            raise ValueError("Data dictionary XML missing <messages> section")

        for msg_el in messages_el.findall("message"):
            m_name = msg_el.attrib["name"]
            m_type = msg_el.attrib["msgtype"]
            m_cat = msg_el.attrib.get("msgcat", "app")
            req_tags: Set[int] = set()
            allowed_tags: Set[int] = set()
            for f_el in msg_el.findall("field"):
                num = name_to_number[f_el.attrib["name"]]
                allowed_tags.add(num)
                if f_el.attrib.get("required") == "Y":
                    req_tags.add(num)
            messages[m_type] = MessageSpec(
                name=m_name,
                msg_type=m_type,
                category=m_cat,
                required_tags=frozenset(req_tags),
                allowed_tags=frozenset(allowed_tags),
            )

        return cls(
            begin_string=begin_string,
            fields_by_number=fields_by_number,
            header_required=header_req,
            header_allowed=header_allowed,
            trailer_required=trailer_req,
            trailer_allowed=trailer_allowed,
            messages=messages,
        )

    def validate(self, message: FixMessage, check_envelope: bool = True) -> None:
        """Validate a FixMessage against FIX 4.4 message, required-field, type, and enum rules."""
        msg_type = message.msg_type
        if not msg_type:
            raise ValidationError(
                "Missing required header tag MsgType (35)",
                ref_tag_id=int(Tag.MSG_TYPE),
                reject_reason=SessionRejectReason.REQUIRED_TAG_MISSING,
            )

        msg_spec = self.messages.get(msg_type)
        if msg_spec is None:
            raise ValidationError(
                f"Invalid MsgType: {msg_type!r}",
                ref_tag_id=int(Tag.MSG_TYPE),
                ref_msg_type=msg_type,
                reject_reason=SessionRejectReason.INVALID_MSGTYPE,
            )

        envelope_tags = {int(Tag.BEGIN_STRING), int(Tag.BODY_LENGTH), int(Tag.CHECKSUM)}

        # Required header tags
        for req_tag in self.header_required:
            if not check_envelope and req_tag in envelope_tags:
                continue
            if not message.has(req_tag):
                raise ValidationError(
                    f"Required header tag {req_tag} missing",
                    ref_tag_id=req_tag,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.REQUIRED_TAG_MISSING,
                )

        # Required trailer tags
        if check_envelope:
            for req_tag in self.trailer_required:
                if not message.has(req_tag):
                    raise ValidationError(
                        f"Required trailer tag {req_tag} missing",
                        ref_tag_id=req_tag,
                        ref_msg_type=msg_type,
                        reject_reason=SessionRejectReason.REQUIRED_TAG_MISSING,
                    )

        # Required message body tags
        for req_tag in msg_spec.required_tags:
            if not message.has(req_tag):
                raise ValidationError(
                    f"Required tag {req_tag} missing for MsgType={msg_type} ({msg_spec.name})",
                    ref_tag_id=req_tag,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.REQUIRED_TAG_MISSING,
                )

        allowed_for_msg = self.header_allowed | self.trailer_allowed | msg_spec.allowed_tags

        # Validate every present tag
        for tag, value in message.items():
            if value == "":
                raise ValidationError(
                    f"Tag {tag} specified without value",
                    ref_tag_id=tag,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.TAG_SPECIFIED_WITHOUT_VALUE,
                )
            spec = self.fields_by_number.get(tag)
            if spec is None:
                raise ValidationError(
                    f"Undefined tag {tag}",
                    ref_tag_id=tag,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.UNDEFINED_TAG,
                )
            if tag not in allowed_for_msg:
                raise ValidationError(
                    f"Tag {tag} ({spec.name}) not defined for MsgType={msg_type} ({msg_spec.name})",
                    ref_tag_id=tag,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.TAG_NOT_DEFINED_FOR_THIS_MESSAGE_TYPE,
                )
            self._validate_field_value(spec, value, msg_type)

        # Conditional FIX 4.4 rule: PossDupFlag=Y requires OrigSendingTime (122)
        if message.get(Tag.POSS_DUP_FLAG) == "Y" and not message.has(Tag.ORIG_SENDING_TIME):
            raise ValidationError(
                "OrigSendingTime (122) required when PossDupFlag (43)=Y",
                ref_tag_id=int(Tag.ORIG_SENDING_TIME),
                ref_msg_type=msg_type,
                reject_reason=SessionRejectReason.REQUIRED_TAG_MISSING,
            )

        # Conditional FIX 4.4 rule: Limit NewOrderSingle (40=2) requires Price (44)
        if msg_type == "D" and message.get(Tag.ORD_TYPE) == "2" and not message.has(Tag.PRICE):
            raise ValidationError(
                "Price (44) required for Limit NewOrderSingle (OrdType=2)",
                ref_tag_id=int(Tag.PRICE),
                ref_msg_type=msg_type,
                reject_reason=SessionRejectReason.REQUIRED_TAG_MISSING,
            )

    def _validate_field_value(self, spec: FieldSpec, value: str, msg_type: str) -> None:
        ftype = spec.field_type

        if ftype in ("INT", "LENGTH", "SEQNUM"):
            try:
                int_val = int(value)
            except ValueError as exc:
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) expects integer, got {value!r}",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.INCORRECT_DATA_FORMAT_FOR_VALUE,
                ) from exc
            if ftype == "LENGTH" and int_val < 0:
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) must be >= 0",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.VALUE_IS_INCORRECT,
                )
            if ftype == "SEQNUM" and int_val < 0:
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) must be >= 0",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.VALUE_IS_INCORRECT,
                )
            if spec.number in (int(Tag.MSG_SEQ_NUM), int(Tag.BEGIN_SEQ_NO), int(Tag.NEW_SEQ_NO)) and int_val < 1:
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) must be >= 1",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.VALUE_IS_INCORRECT,
                )
        elif ftype in ("PRICE", "QTY", "AMT"):
            try:
                dec_val = Decimal(value)
            except InvalidOperation as exc:
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) expects decimal, got {value!r}",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.INCORRECT_DATA_FORMAT_FOR_VALUE,
                ) from exc
            if not dec_val.is_finite() or dec_val < 0:
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) must be finite and >= 0",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.VALUE_IS_INCORRECT,
                )
        elif ftype == "BOOLEAN":
            if value not in ("Y", "N"):
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) expects 'Y' or 'N', got {value!r}",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.INCORRECT_DATA_FORMAT_FOR_VALUE,
                )
        elif ftype == "CHAR":
            if len(value) != 1:
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) expects single char, got {value!r}",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.INCORRECT_DATA_FORMAT_FOR_VALUE,
                )
        elif ftype == "CURRENCY":
            if len(value) != 3 or not value.isalpha() or not value.isupper():
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) expects ISO-4217 3-letter currency, got {value!r}",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.VALUE_IS_INCORRECT,
                )
        elif ftype == "UTCTIMESTAMP":
            try:
                parse_utc_timestamp(value)
            except ValueError as exc:
                raise ValidationError(
                    f"Tag {spec.number} ({spec.name}) invalid UTCTimestamp {value!r}",
                    ref_tag_id=spec.number,
                    ref_msg_type=msg_type,
                    reject_reason=SessionRejectReason.INCORRECT_DATA_FORMAT_FOR_VALUE,
                ) from exc

        if spec.enums and value not in spec.enums:
            raise ValidationError(
                f"Tag {spec.number} ({spec.name}) value {value!r} not in allowed enum set",
                ref_tag_id=spec.number,
                ref_msg_type=msg_type,
                reject_reason=SessionRejectReason.VALUE_IS_INCORRECT,
            )
