"""Fixture-driven local IBKR/LSE exchange simulator with deterministic fault injection."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional

from ib_engine.broker import BrokerCallbacks, BrokerDisconnectedError, BrokerTransport
from ib_engine.clock import Clock, SystemClock
from ib_engine.config import FeeConfig
from ib_engine.contracts import is_valid_tick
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
    quantize_money,
)


@dataclass
class _SimOrder:
    order_id: int
    perm_id: int
    client_id: int
    contract: ContractSpec
    side: OrderSide
    order_type: OrderType
    total_qty: Decimal
    filled_qty: Decimal
    remaining_qty: Decimal
    limit_price: Optional[Decimal]
    tif: TimeInForce
    status: OrderStatus
    order_ref: str
    avg_fill_price_quote: Decimal = Decimal("0")


@dataclass
class _SimPosition:
    contract: ContractSpec
    quantity: Decimal = Decimal("0")
    avg_cost_settlement: Decimal = Decimal("0")


class LocalExchangeSimulator(BrokerTransport):
    """In-memory IBKR TWS & LSE exchange simulator for offline testing and replay."""

    def __init__(
        self,
        *,
        account_id: str = "DU000001",
        starting_order_id: int = 1000,
        initial_cash: Optional[Dict[str, Decimal]] = None,
        fees: Optional[FeeConfig] = None,
        clock: Optional[Clock] = None,
        auto_fill: bool = False,
    ) -> None:
        self._account_id = account_id
        self._next_valid_id = starting_order_id
        self._next_perm_id = 900000
        self._next_exec_seq = 1
        self._fees = fees or FeeConfig()
        self._clock = clock or SystemClock()
        self._auto_fill = auto_fill

        self._callbacks: Optional[BrokerCallbacks] = None
        self._connected = False
        self._client_id = 0

        self._cash: Dict[str, Decimal] = {
            k.upper(): quantize_money(v)
            for k, v in (initial_cash or {"GBP": Decimal("100000.00")}).items()
        }
        self._orders: Dict[int, _SimOrder] = {}
        self._order_id_by_ref: Dict[str, int] = {}
        self._executions: Dict[str, ExecutionReport] = {}
        self._commissions: Dict[str, CommissionRecord] = {}
        self._positions: Dict[int, _SimPosition] = {}
        self._quotes: Dict[int, RawQuote] = {}
        self._subscriptions: Dict[int, ContractSpec] = {}

        # Fault injection knobs
        self._next_submission_fault: Optional[str] = None
        self._connect_failures_remaining = 0
        self.place_order_calls = 0

    def bind_callbacks(self, callbacks: BrokerCallbacks) -> None:
        self._callbacks = callbacks

    def set_auto_fill(self, enabled: bool) -> None:
        self._auto_fill = enabled

    def set_next_submission_fault(self, fault: Optional[str]) -> None:
        """Inject a one-shot fault on the next place_order call.

        Supported faults:
        - "DROP_AFTER_ACCEPT": broker accepts order internally then drops socket before ack.
        - "DROP_BEFORE_ACCEPT": socket drops before broker records the order.
        - "PACING_VIOLATION": emits IBKR error code 100.
        - "REJECT": rejects the order with IBKR error code 201.
        """
        self._next_submission_fault = fault

    def set_connect_failures(self, count: int) -> None:
        """Fail the next `count` connect() attempts to test reconnect backoff."""
        self._connect_failures_remaining = max(0, count)

    def seed_quote(self, quote: RawQuote) -> None:
        self._quotes[quote.con_id] = quote

    def publish_quote(self, quote: RawQuote) -> None:
        self._quotes[quote.con_id] = quote
        if self._connected and self._callbacks is not None:
            self._callbacks.tick_quote(quote)

    def inject_disconnect(self, reason: str = "simulated_disconnect") -> None:
        if not self._connected:
            return
        self._connected = False
        if self._callbacks is not None:
            self._callbacks.error(-1, 1100, f"Connectivity between IB and Trader Workstation has been lost: {reason}")
            self._callbacks.connection_closed(reason)

    # --- BrokerTransport implementation ---

    def connect(self, client_id: int) -> None:
        if self._connect_failures_remaining > 0:
            self._connect_failures_remaining -= 1
            raise BrokerDisconnectedError("Simulated transient connection failure")

        self._client_id = client_id
        self._connected = True
        if self._callbacks is not None:
            self._callbacks.managed_accounts([self._account_id])
            self._callbacks.error(-1, 2104, "Market data farm connection is OK:ukfarm.sim")
            self._callbacks.next_valid_id(self._next_valid_id)

    def disconnect(self, reason: str = "client_disconnect") -> None:
        was_connected = self._connected
        self._connected = False
        if was_connected and self._callbacks is not None:
            self._callbacks.connection_closed(reason)

    def is_connected(self) -> bool:
        return self._connected

    def req_market_data(self, req_id: int, contract: ContractSpec) -> None:
        self._require_connected()
        if not contract.market_data_entitled:
            if self._callbacks is not None:
                self._callbacks.error(req_id, 354, f"Requested market data is not subscribed for {contract.symbol}")
            return
        self._subscriptions[req_id] = contract
        if contract.con_id in self._quotes and self._callbacks is not None:
            self._callbacks.tick_quote(self._quotes[contract.con_id])

    def cancel_market_data(self, req_id: int) -> None:
        self._subscriptions.pop(req_id, None)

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
        self._require_connected()
        self.place_order_calls += 1

        if order_id in self._orders:
            if self._callbacks is not None:
                self._callbacks.error(order_id, 103, f"Duplicate order id {order_id}")
            return

        if order_id >= self._next_valid_id:
            self._next_valid_id = order_id + 1

        fault = self._next_submission_fault
        self._next_submission_fault = None

        if fault == "PACING_VIOLATION":
            if self._callbacks is not None:
                self._callbacks.error(order_id, 100, "Max rate of messages per second has been exceeded")
            return

        if fault == "DROP_BEFORE_ACCEPT":
            self.inject_disconnect("socket_drop_before_order_accept")
            return

        if fault == "REJECT":
            if self._callbacks is not None:
                self._callbacks.error(order_id, 201, "Order rejected - simulated exchange reject")
                self._callbacks.order_status(
                    order_id,
                    OrderStatus.REJECTED,
                    Decimal("0"),
                    Decimal("0"),
                    Decimal("0"),
                    0,
                    reason="Simulated exchange reject",
                )
            return

        # Validate tick size at exchange
        if order_type == OrderType.LMT:
            if limit_price is None or not is_valid_tick(limit_price, contract.min_tick):
                if self._callbacks is not None:
                    self._callbacks.error(
                        order_id,
                        110,
                        f"The price {limit_price} does not conform to min_tick {contract.min_tick}",
                    )
                    self._callbacks.order_status(
                        order_id,
                        OrderStatus.REJECTED,
                        Decimal("0"),
                        Decimal("0"),
                        Decimal("0"),
                        0,
                        reason="Invalid tick increment",
                    )
                return

        perm_id = self._next_perm_id
        self._next_perm_id += 1
        sim_order = _SimOrder(
            order_id=order_id,
            perm_id=perm_id,
            client_id=self._client_id,
            contract=contract,
            side=side,
            order_type=order_type,
            total_qty=quantity,
            filled_qty=Decimal("0"),
            remaining_qty=quantity,
            limit_price=limit_price,
            tif=tif,
            status=OrderStatus.SUBMITTED,
            order_ref=order_ref,
        )
        self._orders[order_id] = sim_order
        if order_ref:
            self._order_id_by_ref[order_ref] = order_id

        if fault == "DROP_AFTER_ACCEPT":
            # Broker accepted order, but socket dies BEFORE client receives ack!
            self.inject_disconnect("socket_drop_after_order_accept")
            return

        self._emit_open_order_and_status(sim_order)

        if self._auto_fill:
            fill_price = self._determine_auto_fill_price(sim_order)
            if fill_price is not None:
                self.simulate_fill(order_id, sim_order.remaining_qty, fill_price)

    def cancel_order(self, order_id: int) -> None:
        self._require_connected()
        order = self._orders.get(order_id)
        if order is None:
            if self._callbacks is not None:
                self._callbacks.error(order_id, 135, f"Can't find order with id = {order_id}")
            return
        if order.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED):
            return
        order.remaining_qty = Decimal("0")
        order.status = OrderStatus.CANCELLED
        if self._callbacks is not None:
            self._callbacks.error(order_id, 202, "Order Canceled - reason:client_request")
            self._callbacks.order_status(
                order.order_id,
                OrderStatus.CANCELLED,
                order.filled_qty,
                Decimal("0"),
                order.avg_fill_price_quote,
                order.perm_id,
                reason="Order Canceled",
            )

    def req_open_orders(self) -> None:
        self._require_connected()
        if self._callbacks is None:
            return
        for order in self._orders.values():
            if order.status in (OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED, OrderStatus.PENDING_CANCEL):
                self._callbacks.open_order(self._to_broker_open_order(order))
        self._callbacks.open_order_end()

    def req_executions(self, req_id: int) -> None:
        self._require_connected()
        if self._callbacks is None:
            return
        for execution in self._executions.values():
            self._callbacks.exec_details(execution)
            if execution.exec_id in self._commissions:
                self._callbacks.commission_report(self._commissions[execution.exec_id])
        self._callbacks.exec_details_end(req_id)

    def req_positions(self) -> None:
        self._require_connected()
        if self._callbacks is None:
            return
        for pos in self._positions.values():
            self._callbacks.position(
                BrokerPosition(
                    account_id=self._account_id,
                    con_id=pos.contract.con_id,
                    symbol=pos.contract.symbol,
                    settlement_currency=pos.contract.settlement_currency,
                    quantity=pos.quantity,
                    avg_cost_settlement=pos.avg_cost_settlement,
                )
            )
        self._callbacks.position_end()

    def req_account_summary(self) -> None:
        self._require_connected()
        if self._callbacks is None:
            return
        for currency, balance in self._cash.items():
            self._callbacks.account_cash(self._account_id, currency, balance)

    # --- Simulation controls for tests, demo, and replay ---

    def simulate_fill(
        self,
        order_id: int,
        fill_qty: Decimal,
        fill_price_quote: Decimal,
        *,
        exec_id: Optional[str] = None,
    ) -> ExecutionReport:
        """Apply a partial or complete fill on the simulated exchange and emit TWS callbacks."""
        order = self._orders[order_id]
        if order.status not in (OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED):
            raise ValueError(f"Order {order_id} cannot be filled in status {order.status.value}")
        if fill_qty <= 0 or fill_qty > order.remaining_qty:
            raise ValueError(f"Invalid fill_qty={fill_qty} for remaining_qty={order.remaining_qty}")

        if exec_id is None:
            exec_id = f"EX-SIM-{self._next_exec_seq:06d}"
            self._next_exec_seq += 1

        prev_notional_quote = order.avg_fill_price_quote * order.filled_qty
        new_filled = order.filled_qty + fill_qty
        order.avg_fill_price_quote = ((prev_notional_quote + fill_price_quote * fill_qty) / new_filled).quantize(
            Decimal("0.000001"), rounding=ROUND_HALF_UP
        )
        order.filled_qty = new_filled
        order.remaining_qty = order.total_qty - new_filled
        order.status = OrderStatus.FILLED if order.remaining_qty == 0 else OrderStatus.PARTIALLY_FILLED

        fill_price_settlement = order.contract.quote_to_settlement_price(fill_price_quote)
        commission, tax = self._calculate_fees(order.contract, order.side, fill_qty, fill_price_settlement)

        execution = ExecutionReport(
            exec_id=exec_id,
            order_id=order.order_id,
            perm_id=order.perm_id,
            client_id=order.client_id,
            con_id=order.contract.con_id,
            symbol=order.contract.symbol,
            side=order.side,
            shares=fill_qty,
            price_quote=fill_price_quote,
            price_settlement=fill_price_settlement,
            quote_currency=order.contract.currency,
            settlement_currency=order.contract.settlement_currency,
            exchange=order.contract.primary_exchange,
            timestamp=self._clock.now(),
            order_ref=order.order_ref,
            commission=commission,
            tax=tax,
            commission_currency=order.contract.settlement_currency,
        )
        comm_report = CommissionRecord(
            exec_id=exec_id,
            commission=commission,
            tax=tax,
            currency=order.contract.settlement_currency,
        )

        self._executions[exec_id] = execution
        self._commissions[exec_id] = comm_report
        self._apply_broker_ledger_fill(order.contract, order.side, fill_qty, fill_price_settlement, commission, tax)

        if self._connected and self._callbacks is not None:
            self._callbacks.exec_details(execution)
            self._callbacks.commission_report(comm_report)
            self._callbacks.order_status(
                order.order_id,
                order.status,
                order.filled_qty,
                order.remaining_qty,
                order.avg_fill_price_quote,
                order.perm_id,
            )
        return execution

    def redeliver_execution(self, exec_id: str) -> None:
        """Re-emit an existing execution callback to verify OMS deduplication."""
        self._require_connected()
        execution = self._executions[exec_id]
        if self._callbacks is not None:
            self._callbacks.exec_details(execution)
            if exec_id in self._commissions:
                self._callbacks.commission_report(self._commissions[exec_id])

    def get_order_id_by_ref(self, order_ref: str) -> Optional[int]:
        return self._order_id_by_ref.get(order_ref)

    def broker_cash_snapshot(self) -> Dict[str, Decimal]:
        return dict(self._cash)

    def broker_positions_snapshot(self) -> List[BrokerPosition]:
        return [
            BrokerPosition(
                account_id=self._account_id,
                con_id=pos.contract.con_id,
                symbol=pos.contract.symbol,
                settlement_currency=pos.contract.settlement_currency,
                quantity=pos.quantity,
                avg_cost_settlement=pos.avg_cost_settlement,
            )
            for pos in self._positions.values()
        ]

    # --- Internals ---

    def _require_connected(self) -> None:
        if not self._connected:
            raise BrokerDisconnectedError("Simulator transport is disconnected.")

    def _emit_open_order_and_status(self, order: _SimOrder) -> None:
        if self._callbacks is None:
            return
        self._callbacks.open_order(self._to_broker_open_order(order))
        self._callbacks.order_status(
            order.order_id,
            order.status,
            order.filled_qty,
            order.remaining_qty,
            order.avg_fill_price_quote,
            order.perm_id,
        )

    def _to_broker_open_order(self, order: _SimOrder) -> BrokerOpenOrder:
        return BrokerOpenOrder(
            order_id=order.order_id,
            perm_id=order.perm_id,
            client_id=order.client_id,
            con_id=order.contract.con_id,
            symbol=order.contract.symbol,
            side=order.side,
            order_type=order.order_type,
            total_qty=order.total_qty,
            filled_qty=order.filled_qty,
            remaining_qty=order.remaining_qty,
            limit_price=order.limit_price,
            status=order.status,
            order_ref=order.order_ref,
        )

    def _determine_auto_fill_price(self, order: _SimOrder) -> Optional[Decimal]:
        quote = self._quotes.get(order.contract.con_id)
        if order.order_type == OrderType.MKT:
            if quote is None:
                return None
            return quote.ask if order.side == OrderSide.BUY else quote.bid
        if order.order_type == OrderType.LMT and order.limit_price is not None:
            if quote is None:
                return None
            if order.side == OrderSide.BUY and quote.ask is not None and order.limit_price >= quote.ask:
                return quote.ask
            if order.side == OrderSide.SELL and quote.bid is not None and order.limit_price <= quote.bid:
                return quote.bid
        return None

    def _calculate_fees(
        self,
        contract: ContractSpec,
        side: OrderSide,
        qty: Decimal,
        price_settlement: Decimal,
    ) -> tuple[Decimal, Decimal]:
        gross = qty * price_settlement
        raw_comm = gross * (self._fees.commission_rate_bps / Decimal("10000"))
        commission = quantize_money(max(self._fees.min_commission_gbp, raw_comm))
        tax = Decimal("0.00")
        if side == OrderSide.BUY and contract.stamp_duty_applicable:
            tax = quantize_money(gross * self._fees.uk_stamp_duty_rate)
        return commission, tax

    def _apply_broker_ledger_fill(
        self,
        contract: ContractSpec,
        side: OrderSide,
        qty: Decimal,
        price_settlement: Decimal,
        commission: Decimal,
        tax: Decimal,
    ) -> None:
        ccy = contract.settlement_currency
        gross = quantize_money(qty * price_settlement)
        current_cash = self._cash.get(ccy, Decimal("0.00"))
        if side == OrderSide.BUY:
            self._cash[ccy] = quantize_money(current_cash - gross - commission - tax)
        else:
            self._cash[ccy] = quantize_money(current_cash + gross - commission - tax)

        pos = self._positions.get(contract.con_id)
        if pos is None:
            pos = _SimPosition(contract=contract)
            self._positions[contract.con_id] = pos

        if side == OrderSide.BUY:
            new_qty = pos.quantity + qty
            if pos.quantity >= 0 and new_qty > 0:
                total_cost = pos.quantity * pos.avg_cost_settlement + qty * price_settlement
                pos.avg_cost_settlement = (total_cost / new_qty).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
            elif new_qty == 0:
                pos.avg_cost_settlement = Decimal("0")
            pos.quantity = new_qty
        else:
            new_qty = pos.quantity - qty
            if new_qty == 0:
                pos.avg_cost_settlement = Decimal("0")
            elif pos.quantity <= 0 and new_qty < 0:
                total_cost = abs(pos.quantity) * pos.avg_cost_settlement + qty * price_settlement
                pos.avg_cost_settlement = (total_cost / abs(new_qty)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
            pos.quantity = new_qty
