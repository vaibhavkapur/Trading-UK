"""Optional authorised IBKR Paper-Only TWS/IB Gateway adapter.

Safety guardrails:
- Live ports (7496, 4001) are hard-blocked.
- Requires explicit IB_ENABLE_PAPER_CONNECTION=true environment opt-in.
- Requires paper account prefix (default 'DU').
- Official `ibapi` package is imported lazily only when enabled.
"""

from __future__ import annotations

from decimal import Decimal
import os
import threading
from typing import List, Optional

from ib_engine.broker import BrokerCallbacks, BrokerDisconnectedError, BrokerTransport, BrokerTransportError
from ib_engine.clock import SystemClock
from ib_engine.config import BLOCKED_LIVE_PORTS, TwsPaperConfig
from ib_engine.models import (
    ContractSpec,
    OrderSide,
    OrderType,
    TimeInForce,
)


class LiveTradingProhibitedError(BrokerTransportError):
    """Raised whenever configuration or runtime attempts to connect to a live IBKR endpoint."""


class TwsPaperTransport(BrokerTransport):
    """Thin transport wrapper around official IBKR `ibapi` restricted strictly to paper accounts."""

    def __init__(self, config: TwsPaperConfig, *, account_id: str) -> None:
        self._validate_paper_safety(config, account_id)
        self._config = config
        self._account_id = account_id
        self._callbacks: Optional[BrokerCallbacks] = None
        self._client = None
        self._reader_thread: Optional[threading.Thread] = None
        self._connected = False
        self._clock = SystemClock()

    @staticmethod
    def _validate_paper_safety(config: TwsPaperConfig, account_id: str) -> None:
        if not config.paper_only:
            raise LiveTradingProhibitedError("Live IBKR connections are disabled; paper_only must be True.")
        if config.port in BLOCKED_LIVE_PORTS:
            raise LiveTradingProhibitedError(
                f"Blocked live IBKR port {config.port}. Only paper ports {config.allowed_ports} are permitted."
            )
        if config.port not in config.allowed_ports:
            raise LiveTradingProhibitedError(
                f"Port {config.port} is outside allowed paper ports {config.allowed_ports}."
            )
        if not account_id.startswith(config.account_prefix):
            raise LiveTradingProhibitedError(
                f"Refusing non-paper account ID; expected prefix {config.account_prefix!r}."
            )

    def bind_callbacks(self, callbacks: BrokerCallbacks) -> None:
        self._callbacks = callbacks

    def connect(self, client_id: int) -> None:
        if os.environ.get("IB_ENABLE_PAPER_CONNECTION", "false").lower() != "true":
            raise LiveTradingProhibitedError(
                "External IBKR paper connection is disabled by default. "
                "Set IB_ENABLE_PAPER_CONNECTION=true explicitly to connect to local paper TWS/Gateway."
            )
        try:
            from ibapi.client import EClient  # type: ignore
            from ibapi.wrapper import EWrapper  # type: ignore
        except ImportError as exc:
            raise BrokerTransportError(
                "Official `ibapi` package is not installed. Install optional extra `[tws]` "
                "or run in default offline simulator mode."
            ) from exc

        callbacks = self._callbacks
        if callbacks is None:
            raise BrokerTransportError("Callbacks must be bound before connect().")

        class _PaperApp(EWrapper, EClient):
            def __init__(self) -> None:
                EWrapper.__init__(self)
                EClient.__init__(self, self)

            def nextValidId(self, orderId: int) -> None:
                callbacks.next_valid_id(orderId)

            def managedAccounts(self, accountsList: str) -> None:
                accounts = [a.strip() for a in accountsList.split(",") if a.strip()]
                callbacks.managed_accounts(accounts)

            def connectionClosed(self) -> None:
                callbacks.connection_closed("tws_connection_closed")

            def error(self, reqId: int, errorCode: int, errorString: str, advancedOrderRejectJson: str = "") -> None:
                callbacks.error(reqId, errorCode, errorString)

            def openOrderEnd(self) -> None:
                callbacks.open_order_end()

            def execDetailsEnd(self, reqId: int) -> None:
                callbacks.exec_details_end(reqId)

            def positionEnd(self) -> None:
                callbacks.position_end()

        app = _PaperApp()
        app.connect(self._config.host, self._config.port, clientId=client_id)
        self._client = app
        self._connected = True
        self._reader_thread = threading.Thread(target=app.run, name="ib-tws-paper-reader", daemon=True)
        self._reader_thread.start()

    def disconnect(self, reason: str = "client_disconnect") -> None:
        self._connected = False
        if self._client is not None:
            self._client.disconnect()
            self._client = None
        if self._callbacks is not None:
            self._callbacks.connection_closed(reason)

    def is_connected(self) -> bool:
        return self._connected and self._client is not None

    def req_market_data(self, req_id: int, contract: ContractSpec) -> None:
        self._require_client()
        ib_contract = self._to_ib_contract(contract)
        self._client.reqMktData(req_id, ib_contract, "", False, False, [])

    def cancel_market_data(self, req_id: int) -> None:
        self._require_client()
        self._client.cancelMktData(req_id)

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
        self._require_client()
        from ibapi.order import Order  # type: ignore

        ib_order = Order()
        ib_order.action = side.value
        ib_order.orderType = order_type.value
        ib_order.totalQuantity = quantity
        ib_order.tif = tif.value
        ib_order.orderRef = order_ref
        ib_order.account = self._account_id
        if order_type == OrderType.LMT and limit_price is not None:
            ib_order.lmtPrice = float(limit_price)
        self._client.placeOrder(order_id, self._to_ib_contract(contract), ib_order)

    def cancel_order(self, order_id: int) -> None:
        self._require_client()
        self._client.cancelOrder(order_id, "")

    def req_open_orders(self) -> None:
        self._require_client()
        self._client.reqOpenOrders()

    def req_executions(self, req_id: int) -> None:
        self._require_client()
        from ibapi.execution import ExecutionFilter  # type: ignore

        self._client.reqExecutions(req_id, ExecutionFilter())

    def req_positions(self) -> None:
        self._require_client()
        self._client.reqPositions()

    def req_account_summary(self) -> None:
        self._require_client()
        self._client.reqAccountSummary(9001, "All", "TotalCashValue")

    def _require_client(self) -> None:
        if not self.is_connected():
            raise BrokerDisconnectedError("TWS Paper transport is not connected.")

    @staticmethod
    def _to_ib_contract(spec: ContractSpec):
        from ibapi.contract import Contract  # type: ignore

        c = Contract()
        c.conId = spec.con_id
        c.symbol = spec.symbol
        c.secType = spec.sec_type
        c.exchange = spec.exchange
        c.primaryExchange = spec.primary_exchange
        c.currency = spec.currency
        return c
