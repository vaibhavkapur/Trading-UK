"""Abstract broker transport and TWS-compatible callback protocol."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import List, Optional

from ib_engine.models import (
    BrokerOpenOrder,
    BrokerPosition,
    CommissionRecord,
    ContractSpec,
    ExecutionReport,
    OrderSide,
    OrderStatus,
    OrderType,
    RawQuote,
    TimeInForce,
)


class BrokerTransportError(RuntimeError):
    """Raised when an external or simulated broker transport fails."""


class BrokerDisconnectedError(BrokerTransportError):
    """Raised when sending a request while the broker transport is disconnected."""


class BrokerCallbacks(ABC):
    """Callback contract mirroring IBKR TWS API EWrapper events."""

    @abstractmethod
    def next_valid_id(self, order_id: int) -> None:
        ...

    @abstractmethod
    def managed_accounts(self, accounts: List[str]) -> None:
        ...

    @abstractmethod
    def connection_closed(self, reason: str = "") -> None:
        ...

    @abstractmethod
    def error(self, req_id: int, error_code: int, error_string: str) -> None:
        ...

    @abstractmethod
    def tick_quote(self, raw_quote: RawQuote) -> None:
        ...

    @abstractmethod
    def open_order(self, open_order: BrokerOpenOrder) -> None:
        ...

    @abstractmethod
    def open_order_end(self) -> None:
        ...

    @abstractmethod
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
        ...

    @abstractmethod
    def exec_details(self, execution: ExecutionReport) -> None:
        ...

    @abstractmethod
    def exec_details_end(self, req_id: int) -> None:
        ...

    @abstractmethod
    def commission_report(self, report: CommissionRecord) -> None:
        ...

    @abstractmethod
    def position(self, pos: BrokerPosition) -> None:
        ...

    @abstractmethod
    def position_end(self) -> None:
        ...

    @abstractmethod
    def account_cash(self, account_id: str, currency: str, cash_balance: Decimal) -> None:
        ...


class BrokerTransport(ABC):
    """Abstract transport separating domain engine from simulator or IBKR TWS/Gateway."""

    @abstractmethod
    def bind_callbacks(self, callbacks: BrokerCallbacks) -> None:
        ...

    @abstractmethod
    def connect(self, client_id: int) -> None:
        ...

    @abstractmethod
    def disconnect(self, reason: str = "client_disconnect") -> None:
        ...

    @abstractmethod
    def is_connected(self) -> bool:
        ...

    @abstractmethod
    def req_market_data(self, req_id: int, contract: ContractSpec) -> None:
        ...

    @abstractmethod
    def cancel_market_data(self, req_id: int) -> None:
        ...

    @abstractmethod
    def place_order(
        self,
        *,
        order_id: int,
        contract: ContractSpec,
        side: OrderSide,
        order_type: OrderType,
        quantity: Decimal,
        limit_price: Optional[Decimal],
        tif: TimeInForce,
        order_ref: str,
    ) -> None:
        ...

    @abstractmethod
    def cancel_order(self, order_id: int) -> None:
        ...

    @abstractmethod
    def req_open_orders(self) -> None:
        ...

    @abstractmethod
    def req_executions(self, req_id: int) -> None:
        ...

    @abstractmethod
    def req_positions(self) -> None:
        ...

    @abstractmethod
    def req_account_summary(self) -> None:
        ...
