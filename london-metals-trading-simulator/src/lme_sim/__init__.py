"""London Metals Trading Simulator (offline-first LME-inspired prototype)."""

from .types import (
    MONEY_QUANT,
    MONEY_ROUNDING,
    OrderSide,
    OrderType,
    SpreadStrategy,
    to_decimal,
    quantize_money,
    parse_utc_timestamp,
    format_utc_timestamp,
)
from .contracts import ContractSpec, ContractRegistry, LotRoundingMode
from .calendar import PromptCalendar, PromptValidationResult

__all__ = [
    "MONEY_QUANT",
    "MONEY_ROUNDING",
    "OrderSide",
    "OrderType",
    "SpreadStrategy",
    "to_decimal",
    "quantize_money",
    "parse_utc_timestamp",
    "format_utc_timestamp",
    "ContractSpec",
    "ContractRegistry",
    "LotRoundingMode",
    "PromptCalendar",
    "PromptValidationResult",
]
__version__ = "0.1.0"
