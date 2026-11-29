"""Instrument lot accounting (FIFO and Average Cost) and corporate-action adjustments."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Mapping, Optional, Tuple

from portfolio_engine.config import EngineConfig
from portfolio_engine.errors import InsufficientPositionError, ValidationError
from portfolio_engine.models import CostBasisMethod
from portfolio_engine.money import (
    ZERO,
    format_utc,
    normalize_currency,
    quantize_internal,
    quantize_money,
)


@dataclass
class PositionLot:
    """Mutable open tax/accounting lot for a single instrument purchase."""

    lot_id: str
    instrument_id: str
    currency: str
    open_timestamp: datetime
    quantity: Decimal
    unit_cost: Decimal
    total_cost: Decimal
    source_event_id: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "lot_id": self.lot_id,
            "instrument_id": self.instrument_id,
            "currency": self.currency,
            "open_timestamp": format_utc(self.open_timestamp),
            "quantity": str(self.quantity),
            "unit_cost": str(self.unit_cost),
            "total_cost": str(self.total_cost),
            "source_event_id": self.source_event_id,
        }


@dataclass(frozen=True)
class LotDisposal:
    """Immutable audit record of a lot (or pool) consumption during a sale."""

    event_id: str
    timestamp: datetime
    instrument_id: str
    currency: str
    lot_id: str
    quantity_sold: Decimal
    proceeds_allocated: Decimal
    cost_basis_consumed: Decimal
    realised_pnl: Decimal
    cost_basis_method: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "event_id": self.event_id,
            "timestamp": format_utc(self.timestamp),
            "instrument_id": self.instrument_id,
            "currency": self.currency,
            "lot_id": self.lot_id,
            "quantity_sold": str(self.quantity_sold),
            "proceeds_allocated": str(self.proceeds_allocated),
            "cost_basis_consumed": str(self.cost_basis_consumed),
            "realised_pnl": str(self.realised_pnl),
            "cost_basis_method": self.cost_basis_method,
        }


@dataclass(frozen=True)
class PositionSummary:
    """Aggregated position snapshot for an instrument."""

    instrument_id: str
    currency: str
    quantity: Decimal
    total_cost: Decimal
    average_unit_cost: Decimal
    open_lot_count: int


class LotAccountingBook:
    """Tracks open security lots and computes realised P&L under FIFO or AVERAGE_COST."""

    def __init__(self, config: EngineConfig) -> None:
        self._config = config
        self._method = CostBasisMethod(config.cost_basis_method)
        self._lots: Dict[str, List[PositionLot]] = defaultdict(list)
        self._instrument_currency: Dict[str, str] = {}
        self._disposals: List[LotDisposal] = []
        self._lot_counter: int = 0

    @property
    def method(self) -> CostBasisMethod:
        return self._method

    @property
    def disposals(self) -> Tuple[LotDisposal, ...]:
        return tuple(self._disposals)

    def buy(
        self,
        event_id: str,
        timestamp: datetime,
        instrument_id: str,
        currency: str,
        quantity: Decimal,
        total_cost: Decimal,
    ) -> PositionLot:
        """Open a new position lot (or add to the average-cost pool)."""
        sym = instrument_id.strip().upper()
        ccy = normalize_currency(currency)
        if sym in self._instrument_currency and self._instrument_currency[sym] != ccy:
            raise ValidationError(
                f"Instrument {sym} already tracked in {self._instrument_currency[sym]}, "
                f"cannot trade in {ccy}"
            )
        self._instrument_currency[sym] = ccy

        cost_q = quantize_money(
            total_cost, ccy, self._config.currency_scales, self._config.decimal_rounding
        )
        unit_cost = quantize_internal(
            cost_q / quantity, self._config.internal_scale, self._config.decimal_rounding
        )

        self._lot_counter += 1
        lot_id = f"LOT-{sym}-{self._lot_counter:04d}"

        if self._method == CostBasisMethod.AVERAGE_COST and self._lots[sym]:
            pool = self._lots[sym][0]
            new_qty = pool.quantity + quantity
            new_cost = pool.total_cost + cost_q
            pool.quantity = new_qty
            pool.total_cost = new_cost
            pool.unit_cost = quantize_internal(
                new_cost / new_qty, self._config.internal_scale, self._config.decimal_rounding
            )
            return pool

        lot = PositionLot(
            lot_id=lot_id,
            instrument_id=sym,
            currency=ccy,
            open_timestamp=timestamp,
            quantity=quantity,
            unit_cost=unit_cost,
            total_cost=cost_q,
            source_event_id=event_id,
        )
        self._lots[sym].append(lot)
        return lot

    def sell(
        self,
        event_id: str,
        timestamp: datetime,
        instrument_id: str,
        currency: str,
        quantity: Decimal,
        gross_proceeds: Decimal,
    ) -> Tuple[Decimal, Decimal, List[LotDisposal]]:
        """Consume lots for a sale and return (total_cost_consumed, realised_pnl, disposals)."""
        sym = instrument_id.strip().upper()
        ccy = normalize_currency(currency)
        held_qty = self.quantity_held(sym)
        if quantity > held_qty:
            if not self._config.allow_short_positions:
                raise InsufficientPositionError(
                    f"Cannot sell {quantity} of {sym}: only {held_qty} held (short selling disabled)"
                )
            raise InsufficientPositionError(
                f"Short selling is not supported in lot book for {sym} (held={held_qty}, sell={quantity})"
            )

        if sym in self._instrument_currency and self._instrument_currency[sym] != ccy:
            raise ValidationError(
                f"Instrument {sym} tracked in {self._instrument_currency[sym]}, cannot sell in {ccy}"
            )

        proceeds_q = quantize_money(
            gross_proceeds, ccy, self._config.currency_scales, self._config.decimal_rounding
        )
        remaining_to_sell = quantity
        total_cost_consumed = ZERO
        remaining_proceeds = proceeds_q
        event_disposals: List[LotDisposal] = []

        lots = self._lots[sym]
        while remaining_to_sell > ZERO:
            lot = lots[0]
            consume_qty = min(lot.quantity, remaining_to_sell)

            if consume_qty == lot.quantity:
                cost_consumed = lot.total_cost
                lot.quantity = ZERO
                lot.total_cost = ZERO
                lots.pop(0)
            else:
                raw_cost = lot.total_cost * (consume_qty / lot.quantity)
                cost_consumed = quantize_money(
                    raw_cost, ccy, self._config.currency_scales, self._config.decimal_rounding
                )
                lot.quantity = lot.quantity - consume_qty
                lot.total_cost = lot.total_cost - cost_consumed
                lot.unit_cost = quantize_internal(
                    lot.total_cost / lot.quantity,
                    self._config.internal_scale,
                    self._config.decimal_rounding,
                )

            if consume_qty == remaining_to_sell:
                alloc_proceeds = remaining_proceeds
            else:
                alloc_proceeds = quantize_money(
                    proceeds_q * (consume_qty / quantity),
                    ccy,
                    self._config.currency_scales,
                    self._config.decimal_rounding,
                )
                remaining_proceeds -= alloc_proceeds

            realised = alloc_proceeds - cost_consumed
            total_cost_consumed += cost_consumed
            remaining_to_sell -= consume_qty

            disposal = LotDisposal(
                event_id=event_id,
                timestamp=timestamp,
                instrument_id=sym,
                currency=ccy,
                lot_id=lot.lot_id,
                quantity_sold=consume_qty,
                proceeds_allocated=alloc_proceeds,
                cost_basis_consumed=cost_consumed,
                realised_pnl=realised,
                cost_basis_method=self._method.value,
            )
            event_disposals.append(disposal)
            self._disposals.append(disposal)

        total_realised = proceeds_q - total_cost_consumed
        return total_cost_consumed, total_realised, event_disposals

    def apply_stock_split(
        self,
        instrument_id: str,
        numerator: Decimal,
        denominator: Decimal,
    ) -> Tuple[str, Decimal, Decimal]:
        """Adjust all open lots by numerator/denominator while preserving exact total_cost."""
        sym = instrument_id.strip().upper()
        ratio = numerator / denominator
        lots = self._lots.get(sym, [])
        if not lots:
            return (self._instrument_currency.get(sym, ""), ZERO, ZERO)

        qty_before = sum((lot.quantity for lot in lots), ZERO)
        qty_after = ZERO
        for lot in lots:
            new_qty = lot.quantity * ratio
            # Normalize clean integer/decimal representation without losing precision
            lot.quantity = new_qty.normalize() if new_qty == new_qty.to_integral_value() else quantize_internal(
                new_qty, self._config.internal_scale, self._config.decimal_rounding
            )
            lot.unit_cost = quantize_internal(
                lot.total_cost / lot.quantity,
                self._config.internal_scale,
                self._config.decimal_rounding,
            )
            qty_after += lot.quantity
        return (self._instrument_currency[sym], qty_before, qty_after)

    def quantity_held(self, instrument_id: str) -> Decimal:
        sym = instrument_id.strip().upper()
        return sum((lot.quantity for lot in self._lots.get(sym, [])), ZERO)

    def instrument_currency(self, instrument_id: str) -> Optional[str]:
        return self._instrument_currency.get(instrument_id.strip().upper())

    def open_lots(self, instrument_id: Optional[str] = None) -> List[PositionLot]:
        if instrument_id is not None:
            return list(self._lots.get(instrument_id.strip().upper(), []))
        out: List[PositionLot] = []
        for sym in sorted(self._lots.keys()):
            out.extend(self._lots[sym])
        return out

    def open_positions(self) -> Dict[str, PositionSummary]:
        """Return aggregated open position summaries for all instruments with qty > 0."""
        positions: Dict[str, PositionSummary] = {}
        for sym in sorted(self._lots.keys()):
            lots = self._lots[sym]
            if not lots:
                continue
            qty = sum((lot.quantity for lot in lots), ZERO)
            if qty <= ZERO:
                continue
            total_cost = sum((lot.total_cost for lot in lots), ZERO)
            avg_cost = quantize_internal(
                total_cost / qty,
                self._config.internal_scale,
                self._config.decimal_rounding,
            )
            positions[sym] = PositionSummary(
                instrument_id=sym,
                currency=self._instrument_currency[sym],
                quantity=qty,
                total_cost=total_cost,
                average_unit_cost=avg_cost,
                open_lot_count=len(lots),
            )
        return positions

    def total_cost_by_instrument(self) -> Dict[Tuple[str, str], Decimal]:
        """Return {(instrument_id, currency): total_cost} for ledger tie-out checks."""
        out: Dict[Tuple[str, str], Decimal] = {}
        for sym, summary in self.open_positions().items():
            out[(sym, summary.currency)] = summary.total_cost
        return out
