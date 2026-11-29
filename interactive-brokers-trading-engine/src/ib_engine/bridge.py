"""TWS callback bridge translating IBKR EWrapper callbacks into typed domain events."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

from ib_engine.broker import BrokerCallbacks
from ib_engine.models import (
    BrokerOpenOrder,
    BrokerPosition,
    CommissionRecord,
    ExecutionReport,
    OrderStatus,
    RawQuote,
)


# Standard IBKR TWS API error code classifications
INFO_ERROR_CODES = frozenset({2104, 2106, 2107, 2108, 2158})
CONNECTIVITY_LOST_CODES = frozenset({1100, 1300})
CONNECTIVITY_RESTORED_CODES = frozenset({1101, 1102})
PACING_VIOLATION_CODES = frozenset({100, 162})
ORDER_REJECTED_CODES = frozenset({201, 203, 399, 434})
ORDER_CANCELLED_CODES = frozenset({202})
DUPLICATE_ORDER_ID_CODES = frozenset({103})


def classify_ib_error(error_code: int) -> str:
    if error_code in INFO_ERROR_CODES:
        return "INFO"
    if error_code in CONNECTIVITY_LOST_CODES:
        return "CONNECTIVITY_LOST"
    if error_code in CONNECTIVITY_RESTORED_CODES:
        return "CONNECTIVITY_RESTORED"
    if error_code in PACING_VIOLATION_CODES:
        return "PACING_VIOLATION"
    if error_code in ORDER_REJECTED_CODES:
        return "ORDER_REJECTED"
    if error_code in ORDER_CANCELLED_CODES:
        return "ORDER_CANCELLED"
    if error_code in DUPLICATE_ORDER_ID_CODES:
        return "DUPLICATE_ORDER_ID"
    return "ERROR"


@dataclass(frozen=True)
class BridgeEvent:
    event_type: str
    payload: Dict[str, Any]


EventHandler = Callable[[BridgeEvent], None]


class TwsCallbackBridge(BrokerCallbacks):
    """Bridges synchronous TWS callbacks into typed event handlers and optional asyncio queue."""

    def __init__(self, *, event_queue: Optional[asyncio.Queue] = None) -> None:
        self._handlers: Dict[str, List[EventHandler]] = {}
        self._event_queue = event_queue
        self._event_log: List[BridgeEvent] = []

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        self._handlers.setdefault(event_type, []).append(handler)

    @property
    def events(self) -> List[BridgeEvent]:
        return list(self._event_log)

    def _emit(self, event_type: str, payload: Dict[str, Any]) -> None:
        event = BridgeEvent(event_type=event_type, payload=payload)
        self._event_log.append(event)
        for handler in self._handlers.get(event_type, ()):
            handler(event)
        for handler in self._handlers.get("*", ()):
            handler(event)
        if self._event_queue is not None:
            self._event_queue.put_nowait(event)

    # --- BrokerCallbacks implementation ---

    def next_valid_id(self, order_id: int) -> None:
        self._emit("next_valid_id", {"order_id": order_id})

    def managed_accounts(self, accounts: List[str]) -> None:
        self._emit("managed_accounts", {"accounts": list(accounts)})

    def connection_closed(self, reason: str = "") -> None:
        self._emit("connection_closed", {"reason": reason})

    def error(self, req_id: int, error_code: int, error_string: str) -> None:
        category = classify_ib_error(error_code)
        self._emit(
            "error",
            {
                "req_id": req_id,
                "error_code": error_code,
                "error_string": error_string,
                "category": category,
            },
        )

    def tick_quote(self, raw_quote: RawQuote) -> None:
        self._emit("tick_quote", {"quote": raw_quote})

    def open_order(self, open_order: BrokerOpenOrder) -> None:
        self._emit("open_order", {"open_order": open_order})

    def open_order_end(self) -> None:
        self._emit("open_order_end", {})

    def order_status(
        self,
        order_id: int,
        status: OrderStatus,
        filled: Decimal,
        remaining: Decimal,
        avg_fill_price_quote: Decimal,
        perm_id: int,
        reason: str = "",
    ) -> None:
        self._emit(
            "order_status",
            {
                "order_id": order_id,
                "status": status,
                "filled": filled,
                "remaining": remaining,
                "avg_fill_price_quote": avg_fill_price_quote,
                "perm_id": perm_id,
                "reason": reason,
            },
        )

    def exec_details(self, execution: ExecutionReport) -> None:
        self._emit("exec_details", {"execution": execution})

    def exec_details_end(self, req_id: int) -> None:
        self._emit("exec_details_end", {"req_id": req_id})

    def commission_report(self, report: CommissionRecord) -> None:
        self._emit("commission_report", {"report": report})

    def position(self, pos: BrokerPosition) -> None:
        self._emit("position", {"position": pos})

    def position_end(self) -> None:
        self._emit("position_end", {})

    def account_cash(self, account_id: str, currency: str, cash_balance: Decimal) -> None:
        self._emit(
            "account_cash",
            {
                "account_id": account_id,
                "currency": currency,
                "cash_balance": cash_balance,
            },
        )
