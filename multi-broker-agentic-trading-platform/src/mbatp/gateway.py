"""Broker gateway abstraction and deterministic simulated paper broker adapters."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from mbatp.clock import Clock
from mbatp.models import (
    AccountSnapshot,
    OrderSide,
    OrderStatus,
    OrderType,
    Position,
    TradingMode,
    quantize_money,
    to_decimal,
)
from mbatp.network_policy import NetworkPolicy
from mbatp.registry import BrokerCapabilityRegistry


class BrokerOutageError(RuntimeError):
    """Raised when a broker endpoint is unavailable (e.g. HTTP 503 outage)."""


class BrokerAmbiguousTimeoutError(RuntimeError):
    """Raised when order submission times out with uncertain broker execution state."""

    def __init__(self, message: str, broker_id: str, account_id: str, client_order_id: str) -> None:
        super().__init__(message)
        self.broker_id = broker_id
        self.account_id = account_id
        self.client_order_id = client_order_id


class BrokerFaultMode(str, Enum):
    HEALTHY = "healthy"
    OUTAGE_503 = "outage_503"
    TIMEOUT_AMBIGUOUS_FILLED = "timeout_ambiguous_filled"
    TIMEOUT_AMBIGUOUS_NOT_FILLED = "timeout_ambiguous_not_filled"
    BROKER_REJECT = "broker_reject"


@dataclass(frozen=True)
class BrokerOrderResponse:
    broker_order_id: str
    client_order_id: str
    broker_id: str
    account_id: str
    instrument: str
    side: OrderSide
    quantity: Decimal
    fill_price: Optional[Decimal]
    commission_gbp: Decimal
    status: OrderStatus
    timestamp_utc: str
    message: str


class MockPaperBrokerAdapter:
    """In-memory simulated paper broker supporting deterministic fills and fault injection."""

    def __init__(
        self,
        *,
        broker_id: str,
        endpoint: str,
        account_id: str,
        currency: str,
        initial_cash_gbp: Decimal,
        initial_positions: Tuple[Position, ...],
        commission_flat_gbp: Decimal,
        snapshot_timestamp_utc: str,
        clock: Clock,
        network_policy: NetworkPolicy,
    ) -> None:
        self.broker_id = broker_id
        self.endpoint = endpoint
        self.account_id = account_id
        self.currency = currency
        self.commission_flat_gbp = commission_flat_gbp
        self._cash_gbp = quantize_money(initial_cash_gbp)
        self._positions: Dict[str, Position] = {p.instrument: p for p in initial_positions}
        self._last_snapshot_utc = snapshot_timestamp_utc
        self._clock = clock
        self._network_policy = network_policy
        self._fault_mode: BrokerFaultMode = BrokerFaultMode.HEALTHY
        self._orders_by_client_id: Dict[str, BrokerOrderResponse] = {}
        self._order_seq = 0

    def set_fault_mode(self, mode: BrokerFaultMode) -> None:
        self._fault_mode = mode

    @property
    def fault_mode(self) -> BrokerFaultMode:
        return self._fault_mode

    def _assert_transport_and_account(self, account_id: str) -> None:
        self._network_policy.assert_allowed(self.endpoint)
        if not account_id or account_id != self.account_id:
            raise ValueError(
                f"Account mismatch for broker {self.broker_id!r}: "
                f"requested {account_id!r}, expected {self.account_id!r}"
            )

    def get_account_snapshot(self, account_id: str) -> AccountSnapshot:
        self._assert_transport_and_account(account_id)
        if self._fault_mode == BrokerFaultMode.OUTAGE_503:
            raise BrokerOutageError(
                f"Broker {self.broker_id} returned HTTP 503 Service Unavailable during snapshot"
            )
        return AccountSnapshot(
            broker_id=self.broker_id,
            account_id=self.account_id,
            currency=self.currency,
            cash_gbp=self._cash_gbp,
            positions=tuple(self._positions[k] for k in sorted(self._positions.keys())),
            timestamp_utc=self._last_snapshot_utc,
            provenance=f"{self.endpoint}/accounts/{self.account_id}/snapshot",
        )

    def _apply_fill(
        self,
        *,
        client_order_id: str,
        instrument: str,
        side: OrderSide,
        quantity: Decimal,
        fill_price: Decimal,
    ) -> BrokerOrderResponse:
        self._order_seq += 1
        broker_order_id = f"{self.broker_id.upper()}-PAPER-{self._order_seq:05d}"
        notional = quantize_money(quantity * fill_price)
        commission = quantize_money(self.commission_flat_gbp)

        existing = self._positions.get(instrument)
        if side == OrderSide.BUY:
            total_cost = quantize_money(notional + commission)
            if total_cost > self._cash_gbp:
                resp = BrokerOrderResponse(
                    broker_order_id=broker_order_id,
                    client_order_id=client_order_id,
                    broker_id=self.broker_id,
                    account_id=self.account_id,
                    instrument=instrument,
                    side=side,
                    quantity=quantity,
                    fill_price=None,
                    commission_gbp=Decimal("0.00"),
                    status=OrderStatus.REJECTED_BROKER,
                    timestamp_utc=self._clock.now_iso(),
                    message=f"Insufficient paper cash: needed {total_cost}, available {self._cash_gbp}",
                )
                self._orders_by_client_id[client_order_id] = resp
                return resp

            self._cash_gbp = quantize_money(self._cash_gbp - total_cost)
            if existing is None:
                self._positions[instrument] = Position(
                    instrument=instrument,
                    quantity=quantity,
                    avg_cost_gbp=fill_price,
                )
            else:
                new_qty = existing.quantity + quantity
                weighted_cost = (
                    existing.quantity * existing.avg_cost_gbp + quantity * fill_price
                ) / new_qty
                self._positions[instrument] = Position(
                    instrument=instrument,
                    quantity=new_qty,
                    avg_cost_gbp=quantize_money(weighted_cost),
                )
        else:
            if existing is None or existing.quantity < quantity:
                resp = BrokerOrderResponse(
                    broker_order_id=broker_order_id,
                    client_order_id=client_order_id,
                    broker_id=self.broker_id,
                    account_id=self.account_id,
                    instrument=instrument,
                    side=side,
                    quantity=quantity,
                    fill_price=None,
                    commission_gbp=Decimal("0.00"),
                    status=OrderStatus.REJECTED_BROKER,
                    timestamp_utc=self._clock.now_iso(),
                    message="Insufficient paper position quantity for SELL",
                )
                self._orders_by_client_id[client_order_id] = resp
                return resp

            proceeds = quantize_money(notional - commission)
            self._cash_gbp = quantize_money(self._cash_gbp + proceeds)
            remaining = existing.quantity - quantity
            if remaining == Decimal("0"):
                del self._positions[instrument]
            else:
                self._positions[instrument] = Position(
                    instrument=instrument,
                    quantity=remaining,
                    avg_cost_gbp=existing.avg_cost_gbp,
                )

        self._last_snapshot_utc = self._clock.now_iso()
        resp = BrokerOrderResponse(
            broker_order_id=broker_order_id,
            client_order_id=client_order_id,
            broker_id=self.broker_id,
            account_id=self.account_id,
            instrument=instrument,
            side=side,
            quantity=quantity,
            fill_price=fill_price,
            commission_gbp=commission,
            status=OrderStatus.FILLED_PAPER,
            timestamp_utc=self._clock.now_iso(),
            message="Simulated paper fill executed",
        )
        self._orders_by_client_id[client_order_id] = resp
        return resp

    def submit_paper_order(
        self,
        *,
        client_order_id: str,
        mode: TradingMode,
        account_id: str,
        instrument: str,
        side: OrderSide,
        quantity: Decimal,
        order_type: OrderType,
        limit_price: Decimal,
    ) -> BrokerOrderResponse:
        if mode == TradingMode.LIVE:
            raise PermissionError("Paper broker adapter refuses LIVE orders")
        self._assert_transport_and_account(account_id)

        # Idempotent replay protection inside broker adapter
        if client_order_id in self._orders_by_client_id:
            return self._orders_by_client_id[client_order_id]

        if self._fault_mode == BrokerFaultMode.OUTAGE_503:
            raise BrokerOutageError(
                f"Broker {self.broker_id} returned HTTP 503 Service Unavailable during order submission"
            )

        if self._fault_mode == BrokerFaultMode.BROKER_REJECT:
            self._order_seq += 1
            resp = BrokerOrderResponse(
                broker_order_id=f"{self.broker_id.upper()}-REJ-{self._order_seq:05d}",
                client_order_id=client_order_id,
                broker_id=self.broker_id,
                account_id=self.account_id,
                instrument=instrument,
                side=side,
                quantity=quantity,
                fill_price=None,
                commission_gbp=Decimal("0.00"),
                status=OrderStatus.REJECTED_BROKER,
                timestamp_utc=self._clock.now_iso(),
                message="Simulated broker-side rejection (instrument halted)",
            )
            self._orders_by_client_id[client_order_id] = resp
            return resp

        if self._fault_mode == BrokerFaultMode.TIMEOUT_AMBIGUOUS_FILLED:
            # Broker actually filled the order, but the acknowledgement timed out in transit!
            self._apply_fill(
                client_order_id=client_order_id,
                instrument=instrument,
                side=side,
                quantity=quantity,
                fill_price=limit_price,
            )
            raise BrokerAmbiguousTimeoutError(
                f"Timed out awaiting ACK from {self.broker_id}; broker state uncertain — reconcile required",
                broker_id=self.broker_id,
                account_id=self.account_id,
                client_order_id=client_order_id,
            )

        if self._fault_mode == BrokerFaultMode.TIMEOUT_AMBIGUOUS_NOT_FILLED:
            # Timed out before broker persisted the order.
            raise BrokerAmbiguousTimeoutError(
                f"Timed out awaiting ACK from {self.broker_id}; order may not have reached venue — reconcile required",
                broker_id=self.broker_id,
                account_id=self.account_id,
                client_order_id=client_order_id,
            )

        return self._apply_fill(
            client_order_id=client_order_id,
            instrument=instrument,
            side=side,
            quantity=quantity,
            fill_price=limit_price,
        )

    def query_order_status(self, account_id: str, client_order_id: str) -> Optional[BrokerOrderResponse]:
        self._assert_transport_and_account(account_id)
        if self._fault_mode == BrokerFaultMode.OUTAGE_503:
            raise BrokerOutageError(
                f"Broker {self.broker_id} returned HTTP 503 during reconciliation query"
            )
        return self._orders_by_client_id.get(client_order_id)


class BrokerGateway:
    """Domain gateway routing verified paper requests to registered broker adapters."""

    def __init__(
        self,
        registry: BrokerCapabilityRegistry,
        adapters: Dict[str, MockPaperBrokerAdapter],
    ) -> None:
        self._registry = registry
        self._adapters = dict(adapters)

    @classmethod
    def from_fixture(
        cls,
        *,
        fixture: Dict[str, Any],
        registry: BrokerCapabilityRegistry,
        clock: Clock,
        network_policy: NetworkPolicy,
    ) -> "BrokerGateway":
        adapters: Dict[str, MockPaperBrokerAdapter] = {}
        accounts_fixture = fixture["accounts"]
        for cap in registry.list_brokers():
            acc_data = accounts_fixture[cap.broker_id]
            positions = tuple(
                Position(
                    instrument=str(p["instrument"]),
                    quantity=to_decimal(p["quantity"], "quantity"),
                    avg_cost_gbp=to_decimal(p["avg_cost_gbp"], "avg_cost_gbp"),
                )
                for p in acc_data["positions"]
            )
            adapters[cap.broker_id] = MockPaperBrokerAdapter(
                broker_id=cap.broker_id,
                endpoint=cap.endpoint,
                account_id=str(acc_data["account_id"]),
                currency=str(acc_data["currency"]),
                initial_cash_gbp=to_decimal(acc_data["cash_gbp"], "cash_gbp"),
                initial_positions=positions,
                commission_flat_gbp=cap.commission_flat_gbp,
                snapshot_timestamp_utc=str(acc_data["timestamp_utc"]),
                clock=clock,
                network_policy=network_policy,
            )
        return cls(registry=registry, adapters=adapters)

    def get_adapter(self, broker_id: str) -> MockPaperBrokerAdapter:
        if broker_id not in self._adapters:
            raise KeyError(f"No broker adapter configured for {broker_id!r}")
        return self._adapters[broker_id]

    def set_fault_mode(self, broker_id: str, mode: BrokerFaultMode) -> None:
        self.get_adapter(broker_id).set_fault_mode(mode)

    def get_account_snapshot(self, broker_id: str, account_id: str) -> AccountSnapshot:
        self._registry.validate_explicit_account(broker_id, account_id)
        return self.get_adapter(broker_id).get_account_snapshot(account_id)

    def submit_paper_order(
        self,
        *,
        client_order_id: str,
        mode: TradingMode,
        broker_id: str,
        account_id: str,
        instrument: str,
        side: OrderSide,
        quantity: Decimal,
        order_type: OrderType,
        limit_price: Decimal,
    ) -> BrokerOrderResponse:
        if mode == TradingMode.LIVE:
            raise PermissionError("BrokerGateway refuses LIVE execution")
        self._registry.validate_explicit_account(broker_id, account_id)
        return self.get_adapter(broker_id).submit_paper_order(
            client_order_id=client_order_id,
            mode=mode,
            account_id=account_id,
            instrument=instrument,
            side=side,
            quantity=quantity,
            order_type=order_type,
            limit_price=limit_price,
        )

    def query_order_status(
        self,
        *,
        broker_id: str,
        account_id: str,
        client_order_id: str,
    ) -> Optional[BrokerOrderResponse]:
        self._registry.validate_explicit_account(broker_id, account_id)
        return self.get_adapter(broker_id).query_order_status(account_id, client_order_id)

    def list_broker_ids(self) -> List[str]:
        return sorted(self._adapters.keys())
