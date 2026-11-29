"""Base offline fixture broker adapter with realistic accounting, execution, and fault injection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from ..clock import Clock
from ..domain.capabilities import BrokerCapability
from ..domain.exceptions import (
    BrokerRejectionError,
    BrokerTransportError,
    CredentialStaleError,
    InstrumentNotFoundError,
    OrderNotFoundError,
)
from ..domain.models import (
    AccountSnapshot,
    AccountType,
    BrokerId,
    CanonicalOrder,
    CredentialStatus,
    Fill,
    Instrument,
    OrderSide,
    OrderState,
    OrderType,
    Position,
    ProductClass,
    Quote,
)
from ..domain.money import CurrencyCode, FxRateTable, Price, quantize_currency
from ..fixtures_loader import materialize_quote
from ..ports.broker import BrokerOrderView, BrokerSubmitResult, FaultType


@dataclass
class _PositionBookEntry:
    instrument: Instrument
    quantity: Decimal
    average_entry_price: Decimal  # in instrument.quote_currency
    margin_required_settlement: Decimal


@dataclass
class _BrokerOrderRecord:
    broker_order_id: str
    client_order_id: str
    canonical_symbol: str
    side: OrderSide
    quantity: Decimal
    filled_quantity: Decimal
    average_fill_price: Optional[Decimal]
    state: OrderState
    fills: List[Fill]
    rejection_reason: Optional[str] = None


class BaseFixtureBrokerAdapter:
    """Deterministic in-memory broker double implementing the BrokerAdapter protocol."""

    broker_id: BrokerId
    order_id_prefix: str = "BRK"
    exec_id_prefix: str = "EX"
    spread_bps_adjustment: Decimal = Decimal("0")

    def __init__(
        self,
        *,
        capability: BrokerCapability,
        account: AccountSnapshot,
        instruments: Dict[str, Instrument],
        quote_templates: Dict[str, Dict[str, Any]],
        fx_rates: FxRateTable,
        clock: Clock,
        credential_ttl_seconds: int = 3600,
    ) -> None:
        self._capability = capability
        self._clock = clock
        self._fx_rates = fx_rates
        self._instruments = instruments
        self._quote_templates = quote_templates
        self._account_id = account.account_id
        self._account_type: AccountType = account.account_type
        self._base_currency = account.base_currency
        self._cash: Dict[CurrencyCode, Decimal] = dict(account.cash_balances)
        self._margin_used_gbp = account.margin_used_gbp
        self._credential_expires_at = clock.now_utc() + timedelta(seconds=credential_ttl_seconds)
        self._authenticated = True

        self._seq = 1000
        self._exec_seq = 5000
        self._orders_by_client_id: Dict[str, _BrokerOrderRecord] = {}
        self._all_fills: List[Fill] = []
        self._positions: Dict[str, _PositionBookEntry] = {}

        # Fault injection state
        self._queued_faults: Dict[FaultType, int] = {}
        self._stale_quote_symbols: set[str] = set()
        self._unentitled_symbols: set[str] = set()
        self._duplicate_fill_mode: bool = False

    def capability(self) -> BrokerCapability:
        return self._capability

    def credential_status(self) -> CredentialStatus:
        return CredentialStatus(
            broker=self.broker_id,
            account_id=self._account_id,
            authenticated=self._authenticated,
            expires_at_utc=self._credential_expires_at,
            mode="fixture",
        )

    def refresh_credentials(self, ttl_seconds: int = 3600) -> CredentialStatus:
        self._authenticated = True
        self._credential_expires_at = self._clock.now_utc() + timedelta(seconds=ttl_seconds)
        return self.credential_status()

    def expire_credentials(self) -> None:
        self._credential_expires_at = self._clock.now_utc() - timedelta(seconds=10)

    def inject_fault(self, fault: FaultType, *, count: int = 1, symbol: Optional[str] = None) -> None:
        if fault is FaultType.STALE_CREDENTIAL:
            self.expire_credentials()
            return
        if fault is FaultType.STALE_QUOTE:
            self._stale_quote_symbols.add(symbol or "*")
            return
        if fault is FaultType.UNENTITLED_QUOTE:
            self._unentitled_symbols.add(symbol or "*")
            return
        if fault is FaultType.DUPLICATE_FILL_EVENT:
            self._duplicate_fill_mode = True
            return
        self._queued_faults[fault] = self._queued_faults.get(fault, 0) + count

    def clear_faults(self) -> None:
        self._queued_faults.clear()
        self._stale_quote_symbols.clear()
        self._unentitled_symbols.clear()
        self._duplicate_fill_mode = False
        self.refresh_credentials()

    def _consume_fault(self, fault: FaultType) -> bool:
        remaining = self._queued_faults.get(fault, 0)
        if remaining > 0:
            if remaining == 1:
                del self._queued_faults[fault]
            else:
                self._queued_faults[fault] = remaining - 1
            return True
        return False

    def _assert_credentials(self) -> None:
        status = self.credential_status()
        if not status.is_valid(self._clock.now_utc()):
            raise CredentialStaleError(
                f"Credentials for broker {self.broker_id.value} are expired or unauthenticated.",
                details=status.to_dict(self._clock.now_utc()),
            )

    def get_quote(self, instrument: Instrument) -> Quote:
        self._assert_credentials()
        sym = instrument.canonical_symbol
        if sym not in self._quote_templates:
            raise InstrumentNotFoundError(f"No fixture quote for {sym} on {self.broker_id.value}")
        force_age = 60 if (sym in self._stale_quote_symbols or "*" in self._stale_quote_symbols) else None
        force_ent = False if (sym in self._unentitled_symbols or "*" in self._unentitled_symbols) else None
        return materialize_quote(
            self.broker_id,
            sym,
            self._quote_templates[sym],
            self._clock,
            spread_bps_adjustment=self.spread_bps_adjustment,
            force_age_seconds=force_age,
            force_entitled=force_ent,
        )

    # ---- Broker-specific fee hooks (overridden by each concrete fixture adapter) ----

    def compute_fees(
        self,
        *,
        instrument: Instrument,
        side: OrderSide,
        gross_settlement: Decimal,
        guaranteed_stop: bool,
    ) -> Tuple[Decimal, Decimal, Decimal, Decimal]:
        """Return (commission, stamp_duty, fx_fee, financing_fee) in settlement currency."""
        return (Decimal("0.00"), Decimal("0.00"), Decimal("0.00"), Decimal("0.00"))

    def _next_broker_order_id(self) -> str:
        self._seq += 1
        return f"{self.order_id_prefix}-{self._seq}"

    def _next_exec_id(self) -> str:
        self._exec_seq += 1
        return f"{self.exec_id_prefix}-{self._exec_seq}"

    def _can_fill_immediately(self, order: CanonicalOrder, quote: Quote) -> Tuple[bool, Decimal]:
        if order.order_type is OrderType.MARKET:
            fill_price = quote.ask if order.side is OrderSide.BUY else quote.bid
            return True, fill_price
        if order.order_type is OrderType.LIMIT and order.limit_price is not None:
            if order.side is OrderSide.BUY and order.limit_price >= quote.ask:
                return True, quote.ask
            if order.side is OrderSide.SELL and order.limit_price <= quote.bid:
                return True, quote.bid
            return False, order.limit_price
        # STOP, STOP_LIMIT, TRAILING_STOP, MARKET_IF_TOUCHED rest as working orders
        return False, order.limit_price or order.stop_price or quote.mid

    def _apply_fill_accounting(self, fill: Fill, instrument: Instrument) -> None:
        settle = instrument.settlement_currency
        signed_qty = fill.quantity if fill.side is OrderSide.BUY else -fill.quantity
        current_cash = self._cash.get(settle, Decimal("0.00"))

        if instrument.product_class is ProductClass.CASH_EQUITY:
            # Cash equity: pay principal + fees on BUY, receive principal - fees on SELL
            if fill.side is OrderSide.BUY:
                delta = -(fill.gross_notional_settlement + fill.total_fees)
            else:
                delta = fill.gross_notional_settlement - fill.total_fees
            self._cash[settle] = quantize_currency(current_cash + delta, settle)
        else:
            # Leveraged CFD / FX: deduct fees immediately; cash principal is not exchanged up front,
            # margin requirement is tracked separately on the position.
            self._cash[settle] = quantize_currency(current_cash - fill.total_fees, settle)

        # Update position book (netting per canonical_symbol)
        existing = self._positions.get(instrument.canonical_symbol)
        if existing is None:
            margin_req = Decimal("0.00")
            if instrument.is_leveraged and instrument.margin_rate is not None:
                margin_req = quantize_currency(
                    fill.gross_notional_settlement * instrument.margin_rate, settle
                )
            self._positions[instrument.canonical_symbol] = _PositionBookEntry(
                instrument=instrument,
                quantity=signed_qty,
                average_entry_price=fill.price,
                margin_required_settlement=margin_req,
            )
        else:
            new_qty = existing.quantity + signed_qty
            if new_qty == Decimal("0"):
                del self._positions[instrument.canonical_symbol]
            else:
                if (existing.quantity > 0 and signed_qty > 0) or (existing.quantity < 0 and signed_qty < 0):
                    total_cost = abs(existing.quantity) * existing.average_entry_price + abs(signed_qty) * fill.price
                    avg_px = (total_cost / abs(new_qty)).quantize(Decimal("0.000001"))
                else:
                    avg_px = existing.average_entry_price if (existing.quantity * new_qty > 0) else fill.price
                margin_req = Decimal("0.00")
                if instrument.is_leveraged and instrument.margin_rate is not None:
                    settle_px = Price(value=avg_px, currency=instrument.quote_currency).to_settlement_price().value
                    notional = abs(new_qty) * settle_px * instrument.contract_multiplier
                    margin_req = quantize_currency(notional * instrument.margin_rate, settle)
                self._positions[instrument.canonical_symbol] = _PositionBookEntry(
                    instrument=instrument,
                    quantity=new_qty,
                    average_entry_price=avg_px,
                    margin_required_settlement=margin_req,
                )

        # Recompute margin_used_gbp
        total_margin_gbp = Decimal("0.00")
        for pos in self._positions.values():
            if pos.margin_required_settlement > Decimal("0"):
                total_margin_gbp += self._fx_rates.convert_to_gbp(
                    pos.margin_required_settlement, pos.instrument.settlement_currency
                ).amount
        self._margin_used_gbp = quantize_currency(total_margin_gbp, CurrencyCode.GBP)

    def submit_order(self, order: CanonicalOrder, instrument: Instrument, quote: Quote) -> BrokerSubmitResult:
        self._assert_credentials()

        # Faults occurring BEFORE broker acceptance
        if self._consume_fault(FaultType.HTTP_503):
            raise BrokerTransportError(
                f"{self.broker_id.value} returned HTTP 503 Service Unavailable",
                ambiguous=False,
                details={"broker": self.broker_id.value, "status": 503},
            )
        if self._consume_fault(FaultType.RATE_LIMIT_429):
            raise BrokerTransportError(
                f"{self.broker_id.value} returned HTTP 429 Too Many Requests",
                ambiguous=False,
                details={"broker": self.broker_id.value, "status": 429},
            )
        if self._consume_fault(FaultType.TIMEOUT_BEFORE_ACCEPT):
            raise BrokerTransportError(
                f"Transport timeout waiting for {self.broker_id.value} acknowledgement (order state unknown)",
                ambiguous=True,
                details={"broker": self.broker_id.value, "fault": FaultType.TIMEOUT_BEFORE_ACCEPT.value},
            )
        if self._consume_fault(FaultType.REJECT_ORDER):
            raise BrokerRejectionError(
                f"{self.broker_id.value} rejected order {order.order_id}: venue risk/margin rejection",
                details={"broker": self.broker_id.value, "order_id": order.order_id},
            )

        # Broker accepts the order!
        broker_order_id = self._next_broker_order_id()
        drop_after_accept = self._consume_fault(FaultType.DROP_AFTER_ACCEPT)
        partial_only = self._consume_fault(FaultType.PARTIAL_FILL_ONLY)

        can_fill, fill_price = self._can_fill_immediately(order, quote)
        fills: List[Fill] = []
        filled_qty = Decimal("0")
        avg_fill_price: Optional[Decimal] = None
        final_state = OrderState.SUBMITTED

        if can_fill:
            if partial_only and order.quantity >= Decimal("2"):
                exec_qty = (order.quantity / Decimal("2")).to_integral_value()
                if exec_qty <= Decimal("0"):
                    exec_qty = order.quantity / Decimal("2")
                final_state = OrderState.PARTIALLY_FILLED
            else:
                exec_qty = order.quantity
                final_state = OrderState.FILLED

            gross = instrument.notional_in_settlement(exec_qty, fill_price).amount
            comm, sdrt, fx_fee, fin_fee = self.compute_fees(
                instrument=instrument,
                side=order.side,
                gross_settlement=gross,
                guaranteed_stop=order.guaranteed_stop,
            )
            fill = Fill(
                fill_id=f"FILL-{self.broker_id.value.upper()}-{self._exec_seq + 1}",
                order_id=order.order_id,
                broker=self.broker_id,
                broker_exec_id=self._next_exec_id(),
                canonical_symbol=instrument.canonical_symbol,
                product_class=instrument.product_class,
                side=order.side,
                quantity=exec_qty,
                price=fill_price,
                price_currency=instrument.quote_currency,
                settlement_currency=instrument.settlement_currency,
                gross_notional_settlement=gross,
                commission=comm,
                stamp_duty=sdrt,
                fx_fee=fx_fee,
                financing_fee=fin_fee,
                executed_at_utc=self._clock.now_utc(),
            )
            self._apply_fill_accounting(fill, instrument)
            fills.append(fill)
            self._all_fills.append(fill)
            filled_qty = exec_qty
            avg_fill_price = fill_price

        rec = _BrokerOrderRecord(
            broker_order_id=broker_order_id,
            client_order_id=order.order_id,
            canonical_symbol=order.canonical_symbol,
            side=order.side,
            quantity=order.quantity,
            filled_quantity=filled_qty,
            average_fill_price=avg_fill_price,
            state=final_state,
            fills=fills,
        )
        self._orders_by_client_id[order.order_id] = rec

        if drop_after_accept:
            # Order IS live/filled on the broker, but the client never receives the ack!
            raise BrokerTransportError(
                f"Connection dropped after {self.broker_id.value} accepted order (reconciliation required)",
                ambiguous=True,
                details={"broker": self.broker_id.value, "fault": FaultType.DROP_AFTER_ACCEPT.value},
            )

        return BrokerSubmitResult(
            broker=self.broker_id,
            broker_order_id=broker_order_id,
            state=final_state,
            fills=fills,
            message=f"Accepted by {self.broker_id.value} ({broker_order_id})",
            raw_metadata={"native_instrument_id": order.broker_native_instrument_id},
        )

    def cancel_order(self, order: CanonicalOrder) -> BrokerOrderView:
        self._assert_credentials()
        rec = self._orders_by_client_id.get(order.order_id)
        if rec is None:
            raise OrderNotFoundError(
                f"Order {order.order_id} not found on broker {self.broker_id.value}"
            )
        if rec.state in (OrderState.SUBMITTED, OrderState.PARTIALLY_FILLED):
            rec.state = OrderState.CANCELLED
        return self._to_view(rec)

    def fetch_order_by_client_id(self, order_id: str) -> Optional[BrokerOrderView]:
        self._assert_credentials()
        rec = self._orders_by_client_id.get(order_id)
        if rec is None:
            return None
        return self._to_view(rec)

    def fetch_open_orders(self) -> List[BrokerOrderView]:
        self._assert_credentials()
        return [
            self._to_view(rec)
            for rec in self._orders_by_client_id.values()
            if rec.state in (OrderState.SUBMITTED, OrderState.PARTIALLY_FILLED)
        ]

    def fetch_fills(self, order_id: Optional[str] = None) -> List[Fill]:
        self._assert_credentials()
        fills = [f for f in self._all_fills if order_id is None or f.order_id == order_id]
        if self._duplicate_fill_mode and fills:
            # Deliberately return a duplicate execution event to exercise deduplication
            return fills + [fills[-1]]
        return list(fills)

    def fetch_positions(self) -> List[Position]:
        self._assert_credentials()
        result: List[Position] = []
        for sym, entry in sorted(self._positions.items()):
            inst = entry.instrument
            ref = inst.ref_for(self.broker_id)
            native_id = ref.native_id if ref else sym
            quote_tpl = self._quote_templates.get(sym)
            mark = (
                (to_decimal_safe(quote_tpl["bid"]) + to_decimal_safe(quote_tpl["ask"])) / Decimal("2")
                if quote_tpl
                else entry.average_entry_price
            )
            mark_settle = Price(value=mark, currency=inst.quote_currency).to_settlement_price().value
            entry_settle = Price(value=entry.average_entry_price, currency=inst.quote_currency).to_settlement_price().value
            mv = quantize_currency(entry.quantity * mark_settle * inst.contract_multiplier, inst.settlement_currency)
            upnl = quantize_currency(
                entry.quantity * (mark_settle - entry_settle) * inst.contract_multiplier,
                inst.settlement_currency,
            )
            result.append(
                Position(
                    broker=self.broker_id,
                    account_id=self._account_id,
                    canonical_symbol=sym,
                    broker_native_instrument_id=native_id,
                    product_class=inst.product_class,
                    asset_class=inst.asset_class,
                    quantity=entry.quantity,
                    average_entry_price=entry.average_entry_price,
                    price_currency=inst.quote_currency,
                    settlement_currency=inst.settlement_currency,
                    mark_price=mark,
                    market_value_settlement=mv,
                    unrealized_pnl_settlement=upnl,
                    margin_required_settlement=entry.margin_required_settlement,
                )
            )
        return result

    def fetch_account_snapshot(self) -> AccountSnapshot:
        self._assert_credentials()
        total_cash_gbp = Decimal("0.00")
        for curr, amt in self._cash.items():
            total_cash_gbp += self._fx_rates.convert_to_gbp(amt, curr).amount
        margin_avail = (
            Decimal("0.00")
            if self._account_type in (AccountType.CASH, AccountType.ISA)
            else quantize_currency(max(Decimal("0.00"), total_cash_gbp - self._margin_used_gbp), CurrencyCode.GBP)
        )
        return AccountSnapshot(
            broker=self.broker_id,
            account_id=self._account_id,
            account_type=self._account_type,
            base_currency=self._base_currency,
            cash_balances=dict(self._cash),
            margin_used_gbp=self._margin_used_gbp,
            margin_available_gbp=margin_avail,
            as_of_utc=self._clock.now_utc(),
        )

    def _to_view(self, rec: _BrokerOrderRecord) -> BrokerOrderView:
        fills = list(rec.fills)
        if self._duplicate_fill_mode and fills:
            fills.append(fills[-1])
        return BrokerOrderView(
            broker=self.broker_id,
            broker_order_id=rec.broker_order_id,
            client_order_id=rec.client_order_id,
            canonical_symbol=rec.canonical_symbol,
            state=rec.state,
            filled_quantity=rec.filled_quantity,
            average_fill_price=rec.average_fill_price,
            fills=fills,
            rejection_reason=rec.rejection_reason,
        )


def to_decimal_safe(val: Any) -> Decimal:
    return Decimal(str(val))
