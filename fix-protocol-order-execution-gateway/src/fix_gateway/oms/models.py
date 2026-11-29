"""Exact-Decimal OMS domain models, rounding helpers, and market reference structures."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP
import json
from pathlib import Path
from typing import Dict, FrozenSet, Optional

PRICE_QUANT = Decimal("0.000001")
NOTIONAL_QUANT = Decimal("0.01")
QTY_QUANT = Decimal("0.000001")


def quantize_price(value: Decimal) -> Decimal:
    """Round execution/average prices to 6 decimal places using banker's rounding (ROUND_HALF_EVEN)."""
    return value.quantize(PRICE_QUANT, rounding=ROUND_HALF_EVEN)


def quantize_notional(value: Decimal) -> Decimal:
    """Round monetary notional values to 2 decimal places using ROUND_HALF_UP."""
    return value.quantize(NOTIONAL_QUANT, rounding=ROUND_HALF_UP)


def quantize_qty(value: Decimal) -> Decimal:
    """Normalize quantity to exact fixed-point Decimal without scientific notation."""
    quantized = value.quantize(QTY_QUANT, rounding=ROUND_HALF_EVEN)
    if quantized == 0:
        return Decimal("0")
    fixed = format(quantized, "f")
    if "." in fixed:
        fixed = fixed.rstrip("0").rstrip(".")
    return Decimal(fixed)


@dataclass(frozen=True)
class InstrumentReference:
    symbol: str
    currency: str
    reference_price: Decimal
    tick_size: Decimal
    lot_size: Decimal


@dataclass(frozen=True)
class MarketReferenceSnapshot:
    as_of_utc: datetime
    instruments: Dict[str, InstrumentReference]

    @classmethod
    def from_json_file(cls, path: Path, as_of_override: Optional[datetime] = None) -> "MarketReferenceSnapshot":
        data = json.loads(path.read_text(encoding="utf-8"))
        as_of_raw = data["as_of_utc"].replace("Z", "+00:00")
        as_of_dt = as_of_override or datetime.fromisoformat(as_of_raw)
        if as_of_dt.tzinfo is None:
            as_of_dt = as_of_dt.replace(tzinfo=timezone.utc)
        instruments: Dict[str, InstrumentReference] = {}
        for sym, spec in data["instruments"].items():
            instruments[sym] = InstrumentReference(
                symbol=sym,
                currency=spec["currency"],
                reference_price=Decimal(spec["reference_price"]),
                tick_size=Decimal(spec["tick_size"]),
                lot_size=Decimal(spec["lot_size"]),
            )
        return cls(as_of_utc=as_of_dt, instruments=instruments)


@dataclass(frozen=True)
class ControlConfig:
    config_version: str = "1.0.0-local-sim"
    max_order_qty: Decimal = Decimal("100000")
    max_order_notional: Decimal = Decimal("5000000.00")
    max_price_deviation_bps: Decimal = Decimal("500")
    max_market_data_age_sec: int = 300
    allowed_currencies: FrozenSet[str] = field(default_factory=lambda: frozenset({"GBP", "EUR", "USD"}))
    allowed_symbols: FrozenSet[str] = field(
        default_factory=lambda: frozenset({"AZN.L", "HSBA.L", "VOD.L", "BARC.L", "BP.L"})
    )
    enforce_stale_data_check: bool = True

    @classmethod
    def from_dict(cls, data: Dict[str, object], config_version: str) -> "ControlConfig":
        return cls(
            config_version=config_version,
            max_order_qty=Decimal(str(data.get("max_order_qty", "100000"))),
            max_order_notional=Decimal(str(data.get("max_order_notional_gbp", "5000000.00"))),
            max_price_deviation_bps=Decimal(str(data.get("max_price_deviation_bps", "500"))),
            max_market_data_age_sec=int(data.get("max_market_data_age_sec", 300)),
            allowed_currencies=frozenset(data.get("allowed_currencies", ["GBP", "EUR", "USD"])),
            allowed_symbols=frozenset(
                data.get("allowed_symbols", ["AZN.L", "HSBA.L", "VOD.L", "BARC.L", "BP.L"])
            ),
            enforce_stale_data_check=bool(data.get("enforce_stale_data_check", True)),
        )


@dataclass(frozen=True)
class NewOrderRequest:
    cl_ord_id: str
    symbol: str
    side: str
    ord_type: str
    order_qty: Decimal
    currency: str
    price: Optional[Decimal] = None
    time_in_force: str = "0"
    account: Optional[str] = None
    correlation_id: Optional[str] = None


@dataclass(frozen=True)
class OrderCancelInput:
    cl_ord_id: str
    orig_cl_ord_id: str
    symbol: str
    side: str
    order_qty: Decimal
    order_id: Optional[str] = None
    correlation_id: Optional[str] = None


@dataclass
class OrderRecord:
    cl_ord_id: str
    orig_cl_ord_id: Optional[str]
    order_id: Optional[str]
    correlation_id: str
    session_id: str
    account: Optional[str]
    symbol: str
    side: str
    ord_type: str
    currency: str
    order_qty: Decimal
    price: Optional[Decimal]
    cum_qty: Decimal
    leaves_qty: Decimal
    avg_px: Decimal
    ord_status: str
    last_exec_id: Optional[str]
    reject_reason: Optional[str]
    config_version: str
    created_utc: str
    updated_utc: str


@dataclass(frozen=True)
class ExecutionRecord:
    session_id: str
    exec_id: str
    cl_ord_id: str
    order_id: str
    exec_type: str
    ord_status: str
    last_qty: Decimal
    last_px: Decimal
    cum_qty: Decimal
    leaves_qty: Decimal
    avg_px: Decimal
    poss_dup: bool
    recorded_utc: str
