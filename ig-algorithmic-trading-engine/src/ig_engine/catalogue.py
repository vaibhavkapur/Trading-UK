"""EPIC instrument catalogue, market metadata parsing, and fixture loader."""

from __future__ import annotations

import json
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from .errors import InstrumentNotFoundError
from .types import (
    DealingRules,
    DistanceUnit,
    Instrument,
    MarginFactorUnit,
    MarketSnapshot,
    MarketStatus,
    PriceTick,
    ProductType,
    parse_utc,
)


def parse_instrument(raw: dict) -> Instrument:
    """Parse an IG market fixture dictionary into an immutable Instrument contract."""
    rules_raw = raw["dealing_rules"]
    snap_raw = raw["snapshot"]
    return Instrument(
        epic=str(raw["epic"]),
        instrument_name=str(raw["instrument_name"]),
        instrument_type=str(raw["instrument_type"]),
        product_type=ProductType(raw["product_type"]),
        expiry=str(raw.get("expiry", "DFB")),
        market_status=MarketStatus(raw["market_status"]),
        currency_code=str(raw["currency_code"]).upper(),
        scaling_factor=Decimal(str(raw["scaling_factor"])),
        value_of_one_pip=Decimal(str(raw["value_of_one_pip"])),
        one_pip_means=str(raw["one_pip_means"]),
        contract_size=Decimal(str(raw["contract_size"])),
        margin_factor=Decimal(str(raw["margin_factor"])),
        margin_factor_unit=MarginFactorUnit(raw.get("margin_factor_unit", "PERCENTAGE")),
        dealing_rules=DealingRules(
            min_deal_size=Decimal(str(rules_raw["min_deal_size"])),
            max_deal_size=Decimal(str(rules_raw["max_deal_size"])),
            size_increment=Decimal(str(rules_raw["size_increment"])),
            min_normal_stop_or_limit_distance=Decimal(
                str(rules_raw["min_normal_stop_or_limit_distance"])
            ),
            min_normal_stop_or_limit_distance_unit=DistanceUnit(
                rules_raw.get("min_normal_stop_or_limit_distance_unit", "POINTS")
            ),
            min_controlled_risk_stop_distance=Decimal(
                str(rules_raw["min_controlled_risk_stop_distance"])
            ),
            min_controlled_risk_stop_distance_unit=DistanceUnit(
                rules_raw.get("min_controlled_risk_stop_distance_unit", "POINTS")
            ),
            max_stop_or_limit_distance=Decimal(str(rules_raw["max_stop_or_limit_distance"])),
            max_stop_or_limit_distance_unit=DistanceUnit(
                rules_raw.get("max_stop_or_limit_distance_unit", "POINTS")
            ),
            min_step_distance=Decimal(str(rules_raw.get("min_step_distance", "1.0"))),
            market_order_preference=str(
                rules_raw.get("market_order_preference", "AVAILABLE_DEFAULT_ON")
            ),
            trailing_stops_preference=str(
                rules_raw.get("trailing_stops_preference", "AVAILABLE")
            ),
        ),
        snapshot=MarketSnapshot(
            bid=Decimal(str(snap_raw["bid"])),
            offer=Decimal(str(snap_raw["offer"])),
            high=Decimal(str(snap_raw["high"])) if snap_raw.get("high") is not None else None,
            low=Decimal(str(snap_raw["low"])) if snap_raw.get("low") is not None else None,
            net_change=(
                Decimal(str(snap_raw["net_change"]))
                if snap_raw.get("net_change") is not None
                else None
            ),
            delay_time=int(snap_raw.get("delay_time", 0)),
            update_time_utc=parse_utc(str(snap_raw["update_time_utc"])),
        ),
    )


class InstrumentCatalogue:
    """In-memory EPIC catalogue with fixture loading and live quote updates."""

    def __init__(self, instruments: Iterable[Instrument] = ()) -> None:
        self._by_epic: Dict[str, Instrument] = {inst.epic: inst for inst in instruments}

    @classmethod
    def from_fixture(cls, path: Path) -> "InstrumentCatalogue":
        data = json.loads(path.read_text(encoding="utf-8"))
        instruments = [parse_instrument(item) for item in data.get("markets", [])]
        return cls(instruments)

    def get(self, epic: str) -> Instrument:
        if epic not in self._by_epic:
            raise InstrumentNotFoundError(f"Unknown EPIC: {epic!r}")
        return self._by_epic[epic]

    def list_all(self) -> List[Instrument]:
        return sorted(self._by_epic.values(), key=lambda inst: inst.epic)

    def search(self, query: str) -> List[Instrument]:
        needle = query.strip().lower()
        return [
            inst
            for inst in self.list_all()
            if needle in inst.epic.lower()
            or needle in inst.instrument_name.lower()
            or needle in inst.instrument_type.lower()
        ]

    def apply_tick(self, tick: PriceTick) -> Instrument:
        """Update cached market status and snapshot from a streaming quote tick."""
        inst = self.get(tick.epic)
        updated = replace(
            inst,
            market_status=tick.market_status,
            snapshot=tick.to_snapshot(),
        )
        self._by_epic[tick.epic] = updated
        return updated

    def set_market_status(self, epic: str, status: MarketStatus) -> Instrument:
        inst = self.get(epic)
        updated = replace(inst, market_status=status)
        self._by_epic[epic] = updated
        return updated
