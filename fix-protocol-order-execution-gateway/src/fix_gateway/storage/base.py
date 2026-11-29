"""Abstract storage protocols decoupling domain logic from database engines."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol

from fix_gateway.oms.models import ExecutionRecord, OrderRecord


@dataclass
class SessionStateRecord:
    session_id: str
    begin_string: str
    sender_comp_id: str
    target_comp_id: str
    next_in_seq: int
    next_out_seq: int
    config_version: str
    created_utc: str
    updated_utc: str


@dataclass(frozen=True)
class StoredMessage:
    session_id: str
    direction: str
    msg_seq_num: int
    msg_type: str
    sending_time: str
    poss_dup: bool
    correlation_id: Optional[str]
    raw_message: str
    recorded_utc: str


class SessionStore(Protocol):
    def load_or_create_session(
        self,
        session_id: str,
        begin_string: str,
        sender_comp_id: str,
        target_comp_id: str,
        config_version: str,
    ) -> SessionStateRecord: ...

    def save_sequences(self, session_id: str, next_in_seq: int, next_out_seq: int) -> None: ...

    def reset_session(self, session_id: str) -> None: ...

    def store_message(
        self,
        session_id: str,
        direction: str,
        msg_seq_num: int,
        msg_type: str,
        sending_time: str,
        raw_message: str,
        poss_dup: bool = False,
        correlation_id: Optional[str] = None,
    ) -> None: ...

    def get_outbound_messages(
        self, session_id: str, begin_seq: int, end_seq: int
    ) -> List[StoredMessage]: ...

    def record_audit_event(
        self,
        correlation_id: str,
        session_id: Optional[str],
        event_type: str,
        config_version: str,
        payload: Dict[str, Any],
        outcome: str,
    ) -> None: ...


class OmsStore(Protocol):
    def upsert_order(self, order: OrderRecord) -> None: ...

    def get_order_by_cl_ord_id(self, cl_ord_id: str) -> Optional[OrderRecord]: ...

    def get_order_by_any_cl_ord_id(self, cl_ord_id: str) -> Optional[OrderRecord]: ...

    def link_cl_ord_id(self, child_cl_ord_id: str, root_cl_ord_id: str) -> None: ...

    def list_orders(self) -> List[OrderRecord]: ...

    def has_execution(self, session_id: str, exec_id: str) -> bool: ...

    def record_execution_if_new(self, execution: ExecutionRecord) -> bool: ...

    def list_executions(self, cl_ord_id: Optional[str] = None) -> List[ExecutionRecord]: ...

    def list_audit_events(self, correlation_id: Optional[str] = None) -> List[Dict[str, Any]]: ...
