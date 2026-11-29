"""Instrument catalog, pip location math, precision quantization, and signed unit conventions."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Iterable, Mapping

from oanda_engine.models import Instrument, PriceQuote
from oanda_engine.types import (
    InstrumentNotFoundError,
    OrderSide,
    round_pips,
    round_price,
    to_decimal,
)


def signed_units_to_side(units: Decimal) -> OrderSide:
    """Interpret OANDA signed units (>0 BUY / long, <0 SELL / short)."""
    dec = to_decimal(units)
    if dec == 0:
        raise ValueError("Signed units must be non-zero.")
    return OrderSide.BUY if dec > 0 else OrderSide.SELL


class InstrumentCatalog:
    """In-memory catalog discovered from OANDA v20 /accounts/{accountID}/instruments."""

    def __init__(self, instruments: Iterable[Instrument] = ()) -> None:
        self._by_name: dict[str, Instrument] = {inst.name: inst for inst in instruments}

    @classmethod
    def from_v20_payload(cls, payload: Mapping[str, Any]) -> InstrumentCatalog:
        raw_items = payload.get("instruments", [])
        return cls(Instrument.from_v20(item) for item in raw_items)

    def get(self, name: str) -> Instrument:
        key = name.upper()
        if key not in self._by_name:
            raise InstrumentNotFoundError(f"Instrument {key!r} is not in the discovered catalog.")
        return self._by_name[key]

    def __contains__(self, name: str) -> bool:
        return name.upper() in self._by_name

    def list_instruments(self) -> list[Instrument]:
        return sorted(self._by_name.values(), key=lambda i: i.name)

    def price_delta_to_pips(self, instrument_name: str, price_delta: Decimal) -> Decimal:
        """Convert a raw price difference into pips using the instrument's pipLocation."""
        inst = self.get(instrument_name)
        return round_pips(to_decimal(price_delta) / inst.pip_size)

    def pips_to_price_delta(self, instrument_name: str, pips: Decimal) -> Decimal:
        """Convert a pip count into a raw price delta quantized to displayPrecision."""
        inst = self.get(instrument_name)
        return round_price(to_decimal(pips) * inst.pip_size, inst.display_precision)

    def spread_in_pips(self, quote: PriceQuote) -> Decimal:
        """Calculate the bid-ask spread in pips for a quote."""
        return self.price_delta_to_pips(quote.instrument, quote.spread)

    def pip_value_quote(self, instrument_name: str, units: Decimal) -> Decimal:
        """Value of 1 pip in the instrument's quote currency for the given signed units."""
        inst = self.get(instrument_name)
        return abs(to_decimal(units)) * inst.pip_size

    def quantize_price(self, instrument_name: str, price: Decimal) -> Decimal:
        inst = self.get(instrument_name)
        return round_price(to_decimal(price), inst.display_precision)

    def validate_units(self, instrument_name: str, signed_units: Decimal) -> Decimal:
        """Validate signed order units against tradeUnitsPrecision and min/max bounds."""
        inst = self.get(instrument_name)
        units = to_decimal(signed_units)
        if units == 0:
            raise ValueError("Order units cannot be zero.")
        abs_units = abs(units)
        if abs_units < inst.minimum_trade_size:
            raise ValueError(
                f"Absolute units {abs_units} below minimumTradeSize {inst.minimum_trade_size} for {inst.name}."
            )
        if abs_units > inst.maximum_order_units:
            raise ValueError(
                f"Absolute units {abs_units} exceed maximumOrderUnits {inst.maximum_order_units} for {inst.name}."
            )
        quantum = Decimal("1").scaleb(-inst.trade_units_precision)
        if units != units.quantize(quantum):
            raise ValueError(
                f"Units {units} do not match tradeUnitsPrecision={inst.trade_units_precision} for {inst.name}."
            )
        return units
