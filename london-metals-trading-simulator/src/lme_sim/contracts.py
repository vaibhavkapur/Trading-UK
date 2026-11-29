"""Synthetic LME-inspired metal contract specifications and lot/tonne conversions."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from enum import Enum
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from .types import to_decimal


class LotRoundingMode(str, Enum):
    """Explicit rounding rules when converting physical metric tonnes to whole lots."""

    STRICT = "STRICT"
    ROUND_DOWN = "ROUND_DOWN"
    ROUND_HALF_UP = "ROUND_HALF_UP"


@dataclass(frozen=True)
class ContractSpec:
    """Metadata for a synthetic metal forward contract (not exchange-certified)."""

    symbol: str
    name: str
    inspired_by: str
    currency: str
    tonnes_per_lot: int
    tick_size: Decimal
    reference_cash_price: Decimal
    default_half_spread: Decimal
    warehouse_rent_per_tonne_day: Decimal
    exchange_certified: bool = False

    def __post_init__(self) -> None:
        if not self.symbol or not self.symbol.strip():
            raise ValueError("Contract symbol must be non-empty")
        if self.tonnes_per_lot <= 0:
            raise ValueError(f"tonnes_per_lot must be positive for {self.symbol}")
        if self.tick_size <= Decimal("0"):
            raise ValueError(f"tick_size must be positive for {self.symbol}")
        if self.reference_cash_price <= Decimal("0"):
            raise ValueError(f"reference_cash_price must be positive for {self.symbol}")
        if self.default_half_spread < Decimal("0"):
            raise ValueError(f"default_half_spread must be non-negative for {self.symbol}")
        if self.warehouse_rent_per_tonne_day < Decimal("0"):
            raise ValueError(f"warehouse_rent_per_tonne_day must be non-negative for {self.symbol}")
        if self.exchange_certified:
            raise ValueError("This simulator does not claim exchange-certified contracts")

    def lots_to_tonnes(self, lots: int) -> Decimal:
        """Convert signed or unsigned integer lots into exact metric tonnes."""
        if isinstance(lots, bool) or not isinstance(lots, int):
            raise ValueError(f"Lots must be an integer, got {lots!r}")
        return Decimal(lots) * Decimal(self.tonnes_per_lot)

    def tonnes_to_lots(
        self,
        tonnes: Decimal,
        mode: LotRoundingMode = LotRoundingMode.STRICT,
    ) -> Tuple[int, Decimal]:
        """Convert metric tonnes into integer lots and residual unallocated tonnes.

        In STRICT mode, raises ValueError if tonnes is not an exact positive multiple
        of tonnes_per_lot. In ROUND_DOWN or ROUND_HALF_UP mode, returns
        (rounded_lots, residual_tonnes) where residual_tonnes = tonnes - lots * tonnes_per_lot.
        """
        qty = to_decimal(tonnes, "tonnes")
        if qty <= Decimal("0"):
            raise ValueError(f"Tonnes must be strictly positive, got {qty}")
        lot_size = Decimal(self.tonnes_per_lot)
        exact_lots = qty / lot_size

        if mode is LotRoundingMode.STRICT:
            if exact_lots != exact_lots.to_integral_value():
                raise ValueError(
                    f"Quantity {qty}t is not an exact multiple of {self.tonnes_per_lot}t/lot for {self.symbol}"
                )
            lots = int(exact_lots)
            return lots, Decimal("0")

        if mode is LotRoundingMode.ROUND_DOWN:
            lots = int(exact_lots.to_integral_value(rounding=ROUND_DOWN))
        elif mode is LotRoundingMode.ROUND_HALF_UP:
            lots = int(exact_lots.to_integral_value(rounding=ROUND_HALF_UP))
        else:
            raise ValueError(f"Unsupported rounding mode: {mode}")

        residual = qty - Decimal(lots) * lot_size
        return lots, residual

    def is_valid_price(self, price: Decimal) -> bool:
        """Check that a price is positive and aligned to contract tick_size."""
        p = to_decimal(price, "price")
        if p <= Decimal("0"):
            return False
        return (p % self.tick_size) == Decimal("0")

    def notional_value(self, lots: int, price_per_tonne: Decimal) -> Decimal:
        """Compute exact gross notional in contract currency (abs(lots) * tonnes_per_lot * price)."""
        p = to_decimal(price_per_tonne, "price_per_tonne")
        return abs(self.lots_to_tonnes(lots)) * p


class ContractRegistry:
    """Immutable lookup table of synthetic metal contracts with fixture provenance."""

    def __init__(
        self,
        contracts: Iterable[ContractSpec],
        provenance: Optional[Dict[str, str]] = None,
    ) -> None:
        self._contracts: Dict[str, ContractSpec] = {}
        for spec in contracts:
            if spec.symbol in self._contracts:
                raise ValueError(f"Duplicate contract symbol: {spec.symbol}")
            self._contracts[spec.symbol] = spec
        self.provenance: Dict[str, str] = dict(provenance or {})

    @classmethod
    def from_json_file(cls, path: Path) -> "ContractRegistry":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        specs: List[ContractSpec] = []
        for item in payload.get("contracts", []):
            specs.append(
                ContractSpec(
                    symbol=item["symbol"],
                    name=item["name"],
                    inspired_by=item["inspired_by"],
                    currency=item["currency"],
                    tonnes_per_lot=int(item["tonnes_per_lot"]),
                    tick_size=to_decimal(item["tick_size"], "tick_size"),
                    reference_cash_price=to_decimal(
                        item["reference_cash_price"], "reference_cash_price"
                    ),
                    default_half_spread=to_decimal(
                        item["default_half_spread"], "default_half_spread"
                    ),
                    warehouse_rent_per_tonne_day=to_decimal(
                        item["warehouse_rent_per_tonne_day"], "warehouse_rent_per_tonne_day"
                    ),
                    exchange_certified=bool(item.get("exchange_certified", False)),
                )
            )
        return cls(specs, provenance=payload.get("provenance"))

    def get(self, symbol: str) -> ContractSpec:
        if symbol not in self._contracts:
            raise KeyError(f"Unknown contract symbol: {symbol!r}")
        return self._contracts[symbol]

    def contains(self, symbol: str) -> bool:
        return symbol in self._contracts

    def symbols(self) -> List[str]:
        return sorted(self._contracts.keys())

    def all(self) -> List[ContractSpec]:
        return [self._contracts[s] for s in self.symbols()]
