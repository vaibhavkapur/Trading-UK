"""Broker transport protocol and deterministic offline IG demo broker simulator."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from decimal import Decimal
from pathlib import Path
from typing import Dict, List, Optional, Protocol

from .auth import SessionTokenManager
from .catalogue import InstrumentCatalogue
from .errors import TransportTimeoutError
from .exposure import ExposureCalculator
from .streaming import MockLightstreamerClient
from .types import (
    AccountState,
    AffectedDeal,
    ClockFn,
    DealConfirmation,
    DealStatus,
    Direction,
    MarketStatus,
    OrderType,
    Position,
    PositionStatus,
    parse_utc,
    quantize_money,
    utc_now,
)


@dataclass(frozen=True)
class OpenPositionRequest:
    deal_reference: str
    epic: str
    direction: Direction
    size: Decimal
    order_type: OrderType
    currency_code: str
    stop_level: Optional[Decimal] = None
    limit_level: Optional[Decimal] = None
    guaranteed_stop: bool = False


@dataclass(frozen=True)
class ClosePositionRequest:
    deal_reference: str
    deal_id: str
    epic: str
    direction: Direction
    size: Decimal
    order_type: OrderType = OrderType.MARKET


class BrokerTransport(Protocol):
    """Port abstracting IG REST dealing endpoints."""

    def get_account(self) -> AccountState:
        ...

    def open_position(self, request: OpenPositionRequest) -> str:
        ...

    def close_position(self, request: ClosePositionRequest) -> str:
        ...

    def get_deal_confirmation(self, deal_reference: str) -> Optional[DealConfirmation]:
        ...

    def list_open_positions(self) -> List[Position]:
        ...


@dataclass
class FaultBehavior:
    """Scripted broker response override for deterministic failure/recovery testing."""

    reject_reason: Optional[str] = None
    delay_confirm_polls: int = 0
    drop_stream_confirm: bool = False
    simulate_submit_timeout: bool = False


class MockIGBroker:
    """Offline simulator faithfully modeling IG's two-step deal-reference protocol."""

    def __init__(
        self,
        catalogue: InstrumentCatalogue,
        exposure_calc: ExposureCalculator,
        account: AccountState,
        session_manager: SessionTokenManager,
        stream_client: Optional[MockLightstreamerClient] = None,
        clock: ClockFn = utc_now,
    ) -> None:
        self.catalogue = catalogue
        self.exposure_calc = exposure_calc
        self.account = account
        self.session_manager = session_manager
        self.stream_client = stream_client
        self._clock = clock

        self._deal_seq = 0
        self._positions: Dict[str, Position] = {}
        self._confirmations: Dict[str, DealConfirmation] = {}
        self._pending_poll_delays: Dict[str, int] = {}
        self._fault_queue: List[FaultBehavior] = []

    @classmethod
    def load_account_fixture(cls, path: Path) -> AccountState:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return AccountState(
            account_id=str(raw["account_id"]),
            account_name=str(raw["account_name"]),
            account_type=str(raw["account_type"]),
            currency=str(raw["currency"]).upper(),
            balance=Decimal(str(raw["balance"])),
            deposit=Decimal(str(raw["deposit"])),
            profit_loss=Decimal(str(raw["profit_loss"])),
            available=Decimal(str(raw["available"])),
            equity=Decimal(str(raw["equity"])),
            updated_at_utc=parse_utc(str(raw["updated_at_utc"])),
        )

    def enqueue_fault(self, fault: FaultBehavior) -> None:
        """Schedule a fault behavior for the next open or close submission."""
        self._fault_queue.append(fault)

    def _next_fault(self) -> FaultBehavior:
        if self._fault_queue:
            return self._fault_queue.pop(0)
        return FaultBehavior()

    def get_account(self) -> AccountState:
        self.session_manager.auth_headers(api_version="1")
        return self.account

    def list_open_positions(self) -> List[Position]:
        self.session_manager.auth_headers(api_version="2")
        return [
            replace(p)
            for p in self._positions.values()
            if p.status is PositionStatus.OPEN
        ]

    def open_position(self, request: OpenPositionRequest) -> str:
        # Validate auth headers on every broker request
        self.session_manager.auth_headers(api_version="2")
        fault = self._next_fault()
        now = self._clock()
        instrument = self.catalogue.get(request.epic)
        latest_tick = self.stream_client.latest_tick(request.epic) if self.stream_client else None
        quote = latest_tick.to_snapshot() if latest_tick else instrument.snapshot
        status = latest_tick.market_status if latest_tick else instrument.market_status
        fill_price = instrument.entry_price(request.direction, quote=quote)

        reject_reason = fault.reject_reason
        if reject_reason is None and status is not MarketStatus.TRADEABLE:
            reject_reason = "MARKET_CLOSED"

        if reject_reason is None:
            exp = self.exposure_calc.calculate_exposure(
                instrument=instrument,
                direction=request.direction,
                size=request.size,
                reference_price=fill_price,
                stop_level=request.stop_level,
            )
            if exp.required_margin_account_ccy > self.account.available:
                reject_reason = "INSUFFICIENT_FUNDS"

        if reject_reason is not None:
            confirmation = DealConfirmation(
                deal_reference=request.deal_reference,
                deal_id=None,
                epic=request.epic,
                direction=request.direction,
                deal_status=DealStatus.REJECTED,
                status="REJECTED",
                reason=reject_reason,
                size=request.size,
                level=None,
                stop_level=request.stop_level,
                limit_level=request.limit_level,
                profit=None,
                profit_currency=None,
                affected_deals=[],
                confirmed_at_utc=now,
            )
            self._confirmations[request.deal_reference] = confirmation
            self._pending_poll_delays[request.deal_reference] = fault.delay_confirm_polls
            if not fault.drop_stream_confirm and self.stream_client and not fault.simulate_submit_timeout:
                self.stream_client.publish_confirmation(self.account.account_id, confirmation)
            if fault.simulate_submit_timeout:
                raise TransportTimeoutError(
                    f"Simulated HTTP timeout after broker processed {request.deal_reference}"
                )
            return request.deal_reference

        self._deal_seq += 1
        deal_id = f"DIAAAA{self._deal_seq:08d}"
        exp = self.exposure_calc.calculate_exposure(
            instrument=instrument,
            direction=request.direction,
            size=request.size,
            reference_price=fill_price,
            stop_level=request.stop_level,
        )
        position = Position(
            deal_id=deal_id,
            deal_reference=request.deal_reference,
            epic=request.epic,
            product_type=instrument.product_type,
            direction=request.direction,
            size=request.size,
            open_level=fill_price,
            stop_level=request.stop_level,
            limit_level=request.limit_level,
            currency=instrument.currency_code,
            notional_gbp=exp.notional_account_ccy,
            margin_gbp=exp.required_margin_account_ccy,
            stop_risk_gbp=exp.stop_risk_account_ccy,
            status=PositionStatus.OPEN,
            opened_at_utc=now,
        )
        self._positions[deal_id] = position
        self._recompute_account(now)

        confirmation = DealConfirmation(
            deal_reference=request.deal_reference,
            deal_id=deal_id,
            epic=request.epic,
            direction=request.direction,
            deal_status=DealStatus.ACCEPTED,
            status="OPEN",
            reason="SUCCESS",
            size=request.size,
            level=fill_price,
            stop_level=request.stop_level,
            limit_level=request.limit_level,
            profit=None,
            profit_currency=None,
            affected_deals=[AffectedDeal(deal_id=deal_id, status="OPENED")],
            confirmed_at_utc=now,
        )
        self._confirmations[request.deal_reference] = confirmation
        self._pending_poll_delays[request.deal_reference] = fault.delay_confirm_polls

        if not fault.drop_stream_confirm and self.stream_client and not fault.simulate_submit_timeout:
            self.stream_client.publish_confirmation(self.account.account_id, confirmation)

        if fault.simulate_submit_timeout:
            # Deal WAS accepted on the broker side, but the HTTP response timed out!
            raise TransportTimeoutError(
                f"Simulated HTTP timeout after broker accepted {request.deal_reference}"
            )
        return request.deal_reference

    def close_position(self, request: ClosePositionRequest) -> str:
        self.session_manager.auth_headers(api_version="1")
        fault = self._next_fault()
        now = self._clock()
        pos = self._positions.get(request.deal_id)
        instrument = self.catalogue.get(request.epic)
        latest_tick = self.stream_client.latest_tick(request.epic) if self.stream_client else None
        quote = latest_tick.to_snapshot() if latest_tick else instrument.snapshot

        reject_reason = fault.reject_reason
        if reject_reason is None and (pos is None or pos.status is not PositionStatus.OPEN):
            reject_reason = "POSITION_NOT_FOUND"
        elif reject_reason is None and pos is not None and request.size > pos.size:
            reject_reason = "CLOSE_SIZE_EXCEEDS_OPEN_POSITION"

        if reject_reason is not None or pos is None:
            confirmation = DealConfirmation(
                deal_reference=request.deal_reference,
                deal_id=request.deal_id,
                epic=request.epic,
                direction=request.direction,
                deal_status=DealStatus.REJECTED,
                status="REJECTED",
                reason=reject_reason or "POSITION_NOT_FOUND",
                size=request.size,
                level=None,
                stop_level=None,
                limit_level=None,
                profit=None,
                profit_currency=None,
                affected_deals=[],
                confirmed_at_utc=now,
            )
            self._confirmations[request.deal_reference] = confirmation
            self._pending_poll_delays[request.deal_reference] = fault.delay_confirm_polls
            if not fault.drop_stream_confirm and self.stream_client and not fault.simulate_submit_timeout:
                self.stream_client.publish_confirmation(self.account.account_id, confirmation)
            if fault.simulate_submit_timeout:
                raise TransportTimeoutError(
                    f"Simulated HTTP timeout on close {request.deal_reference}"
                )
            return request.deal_reference

        close_price = instrument.exit_price(pos.direction, quote=quote)
        realized_pnl_gbp = self.exposure_calc.calculate_realized_pnl(
            instrument=instrument,
            position_direction=pos.direction,
            closed_size=request.size,
            open_level=pos.open_level,
            close_level=close_price,
        )

        remaining = pos.size - request.size
        if remaining == Decimal("0"):
            pos.status = PositionStatus.CLOSED
            pos.closed_at_utc = now
            pos.realized_pnl_gbp = quantize_money(
                (pos.realized_pnl_gbp or Decimal("0.00")) + realized_pnl_gbp
            )
            pos.notional_gbp = Decimal("0.00")
            pos.margin_gbp = Decimal("0.00")
            pos.stop_risk_gbp = Decimal("0.00")
            affected_status = "FULLY_CLOSED"
            confirm_status = "CLOSED"
        else:
            rem_exp = self.exposure_calc.calculate_exposure(
                instrument=instrument,
                direction=pos.direction,
                size=remaining,
                reference_price=pos.open_level,
                stop_level=pos.stop_level,
            )
            pos.size = remaining
            pos.notional_gbp = rem_exp.notional_account_ccy
            pos.margin_gbp = rem_exp.required_margin_account_ccy
            pos.stop_risk_gbp = rem_exp.stop_risk_account_ccy
            pos.realized_pnl_gbp = quantize_money(
                (pos.realized_pnl_gbp or Decimal("0.00")) + realized_pnl_gbp
            )
            affected_status = "PARTIALLY_CLOSED"
            confirm_status = "AMENDED"

        self.account = replace(
            self.account,
            balance=quantize_money(self.account.balance + realized_pnl_gbp),
            updated_at_utc=now,
        )
        self._recompute_account(now)

        confirmation = DealConfirmation(
            deal_reference=request.deal_reference,
            deal_id=pos.deal_id,
            epic=pos.epic,
            direction=request.direction,
            deal_status=DealStatus.ACCEPTED,
            status=confirm_status,
            reason="SUCCESS",
            size=request.size,
            level=close_price,
            stop_level=pos.stop_level if remaining > Decimal("0") else None,
            limit_level=pos.limit_level if remaining > Decimal("0") else None,
            profit=realized_pnl_gbp,
            profit_currency=self.account.currency,
            affected_deals=[AffectedDeal(deal_id=pos.deal_id, status=affected_status)],
            confirmed_at_utc=now,
        )
        self._confirmations[request.deal_reference] = confirmation
        self._pending_poll_delays[request.deal_reference] = fault.delay_confirm_polls

        if not fault.drop_stream_confirm and self.stream_client and not fault.simulate_submit_timeout:
            self.stream_client.publish_confirmation(self.account.account_id, confirmation)

        if fault.simulate_submit_timeout:
            raise TransportTimeoutError(
                f"Simulated HTTP timeout after broker closed {request.deal_reference}"
            )
        return request.deal_reference

    def get_deal_confirmation(self, deal_reference: str) -> Optional[DealConfirmation]:
        self.session_manager.auth_headers(api_version="1")
        remaining_delay = self._pending_poll_delays.get(deal_reference, 0)
        if remaining_delay > 0:
            self._pending_poll_delays[deal_reference] = remaining_delay - 1
            return None
        return self._confirmations.get(deal_reference)

    def _recompute_account(self, now) -> None:
        summary = self.exposure_calc.summarize_portfolio(self._positions.values())
        deposit = summary.total_margin_gbp
        equity = quantize_money(self.account.balance + self.account.profit_loss)
        available = quantize_money(equity - deposit)
        self.account = replace(
            self.account,
            deposit=deposit,
            equity=equity,
            available=available,
            updated_at_utc=now,
        )
        if self.stream_client and self.stream_client.is_connected:
            self.stream_client.publish_account_update(self.account)
