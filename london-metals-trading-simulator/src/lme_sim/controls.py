"""Pre-trade controls, stale-data enforcement, concentration limits, and retry reconciliation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from .calendar import PromptCalendar
from .contracts import ContractRegistry
from .ledger import PortfolioLedger
from .market import MarketSnapshot
from .types import OrderSide, OrderType, SpreadStrategy, parse_iso_date, to_decimal


@dataclass(frozen=True)
class RiskControlConfig:
    max_market_data_age_seconds: int = 300
    max_order_lots: int = 100
    max_net_lots_per_prompt: int = 40
    max_gross_lots_per_metal: int = 120
    max_single_prompt_concentration_ratio: Decimal = Decimal("0.65")
    min_gross_lots_for_concentration_check: int = 20
    max_unhedged_spread_leg_lots: int = 15
    max_margin_utilization_ratio: Decimal = Decimal("0.80")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "RiskControlConfig":
        return cls(
            max_market_data_age_seconds=int(data.get("max_market_data_age_seconds", 300)),
            max_order_lots=int(data.get("max_order_lots", 100)),
            max_net_lots_per_prompt=int(data.get("max_net_lots_per_prompt", 40)),
            max_gross_lots_per_metal=int(data.get("max_gross_lots_per_metal", 120)),
            max_single_prompt_concentration_ratio=to_decimal(
                data.get("max_single_prompt_concentration_ratio", "0.65"),
                "max_single_prompt_concentration_ratio",
            ),
            min_gross_lots_for_concentration_check=int(
                data.get("min_gross_lots_for_concentration_check", 20)
            ),
            max_unhedged_spread_leg_lots=int(data.get("max_unhedged_spread_leg_lots", 15)),
            max_margin_utilization_ratio=to_decimal(
                data.get("max_margin_utilization_ratio", "0.80"),
                "max_margin_utilization_ratio",
            ),
        )


@dataclass(frozen=True)
class ControlCheckResult:
    passed: bool
    code: str
    reason: str
    details: Dict[str, Any] = field(default_factory=dict)


class PreTradeController:
    """Enforces domain validity, staleness, concentration limits, and duplicate reconciliation."""

    def __init__(
        self,
        contracts: ContractRegistry,
        calendar: PromptCalendar,
        config: RiskControlConfig,
    ) -> None:
        self.contracts = contracts
        self.calendar = calendar
        self.config = config
        self._seen_client_orders: Dict[str, Dict[str, Any]] = {}

    def register_order_outcome(self, client_order_id: str, outcome: Dict[str, Any]) -> None:
        self._seen_client_orders[client_order_id] = dict(outcome)

    def lookup_prior_order(self, client_order_id: str) -> Optional[Dict[str, Any]]:
        return self._seen_client_orders.get(client_order_id)

    def check_market_data_freshness(
        self,
        snapshot: Optional[MarketSnapshot],
        current_utc: datetime,
    ) -> ControlCheckResult:
        if snapshot is None:
            return ControlCheckResult(
                False,
                "NO_MARKET_DATA",
                "No market data snapshot available for execution",
            )
        age = snapshot.age_seconds(current_utc)
        if age < 0:
            return ControlCheckResult(
                False,
                "FUTURE_MARKET_DATA",
                f"Market snapshot timestamp {snapshot.as_of_utc.isoformat()} is ahead of order time",
                {"age_seconds": age},
            )
        if age > self.config.max_market_data_age_seconds:
            return ControlCheckResult(
                False,
                "STALE_MARKET_DATA",
                (
                    f"Market snapshot {snapshot.snapshot_id} is stale "
                    f"({age:.1f}s > {self.config.max_market_data_age_seconds}s)"
                ),
                {"age_seconds": age, "max_age_seconds": self.config.max_market_data_age_seconds},
            )
        return ControlCheckResult(True, "OK", "Market data fresh", {"age_seconds": age})

    def _validate_quantity(self, lots: Any) -> ControlCheckResult:
        if isinstance(lots, bool) or not isinstance(lots, int):
            return ControlCheckResult(
                False,
                "INVALID_QUANTITY",
                f"Order quantity must be a positive integer number of lots (got {lots!r})",
            )
        if lots <= 0:
            return ControlCheckResult(
                False,
                "INVALID_QUANTITY",
                f"Order quantity must be strictly positive (got {lots})",
            )
        if lots > self.config.max_order_lots:
            return ControlCheckResult(
                False,
                "MAX_ORDER_SIZE_EXCEEDED",
                f"Order size {lots} lots exceeds limit {self.config.max_order_lots} lots",
                {"lots": lots, "limit": self.config.max_order_lots},
            )
        return ControlCheckResult(True, "OK", "Quantity valid")

    def _validate_concentration(
        self,
        ledger: PortfolioLedger,
        symbol: str,
        projected_deltas: List[Tuple[date, int]],
    ) -> ControlCheckResult:
        # Build projected net lots per prompt for this metal
        projected: Dict[date, int] = {}
        for (sym, p_date), pos in ledger.positions.items():
            if sym == symbol and pos.net_lots != 0:
                projected[p_date] = pos.net_lots
        for p_date, delta in projected_deltas:
            projected[p_date] = projected.get(p_date, 0) + delta

        # Check single-prompt net lot cap (allow risk-reducing orders even if currently over)
        for p_date, new_net in projected.items():
            old_net = ledger.get_position(symbol, p_date).net_lots
            if abs(new_net) > self.config.max_net_lots_per_prompt and abs(new_net) > abs(old_net):
                return ControlCheckResult(
                    False,
                    "PROMPT_NET_LIMIT_EXCEEDED",
                    (
                        f"Projected net exposure {new_net} lots on {symbol} {p_date.isoformat()} "
                        f"exceeds per-prompt limit {self.config.max_net_lots_per_prompt} lots"
                    ),
                    {"symbol": symbol, "prompt_date": p_date.isoformat(), "projected_net_lots": new_net},
                )

        current_gross = ledger.gross_lots_for_symbol(symbol)
        projected_gross = sum(abs(v) for v in projected.values())
        if projected_gross > self.config.max_gross_lots_per_metal and projected_gross > current_gross:
            return ControlCheckResult(
                False,
                "GROSS_METAL_LIMIT_EXCEEDED",
                (
                    f"Projected gross lots {projected_gross} for {symbol} exceeds "
                    f"limit {self.config.max_gross_lots_per_metal}"
                ),
                {"symbol": symbol, "projected_gross_lots": projected_gross},
            )

        # Single-prompt concentration ratio check once book exceeds minimum gross threshold
        if (
            projected_gross >= self.config.min_gross_lots_for_concentration_check
            and projected_gross > current_gross
        ):
            active_prompts = [abs(v) for v in projected.values() if v != 0]
            if len(active_prompts) >= 2:
                max_bucket = max(active_prompts)
                ratio = (Decimal(max_bucket) / Decimal(projected_gross)).quantize(Decimal("0.0001"))
                if ratio > self.config.max_single_prompt_concentration_ratio:
                    return ControlCheckResult(
                        False,
                        "PROMPT_CONCENTRATION_LIMIT_EXCEEDED",
                        (
                            f"Single-prompt concentration {ratio} exceeds limit "
                            f"{self.config.max_single_prompt_concentration_ratio} for {symbol}"
                        ),
                        {
                            "symbol": symbol,
                            "concentration_ratio": str(ratio),
                            "limit": str(self.config.max_single_prompt_concentration_ratio),
                        },
                    )

        return ControlCheckResult(True, "OK", "Concentration checks passed")

    def validate_outright(
        self,
        snapshot: Optional[MarketSnapshot],
        ledger: PortfolioLedger,
        current_utc: datetime,
        symbol: str,
        prompt_date: date,
        side: OrderSide,
        lots: Any,
        order_type: OrderType,
        limit_price: Optional[Decimal] = None,
    ) -> ControlCheckResult:
        fresh = self.check_market_data_freshness(snapshot, current_utc)
        if not fresh.passed:
            return fresh
        assert snapshot is not None

        if not self.contracts.contains(symbol):
            return ControlCheckResult(
                False, "UNKNOWN_CONTRACT", f"Unknown contract symbol: {symbol!r}"
            )
        spec = self.contracts.get(symbol)

        qty_check = self._validate_quantity(lots)
        if not qty_check.passed:
            return qty_check

        p_date = parse_iso_date(prompt_date)
        prompt_res = self.calendar.validate_prompt_date(p_date, snapshot.valuation_date)
        if not prompt_res.valid:
            return ControlCheckResult(
                False,
                "INVALID_PROMPT_DATE",
                f"Rejected prompt date for {symbol}: {prompt_res.reason}",
                {"prompt_date": p_date.isoformat()},
            )

        if order_type is OrderType.LIMIT:
            if limit_price is None:
                return ControlCheckResult(
                    False, "MISSING_LIMIT_PRICE", "Limit order requires limit_price"
                )
            if not spec.is_valid_price(limit_price):
                return ControlCheckResult(
                    False,
                    "INVALID_TICK_PRICE",
                    f"Limit price {limit_price} is not a positive multiple of tick {spec.tick_size}",
                )

        return self._validate_concentration(ledger, symbol, [(p_date, lots * side.sign)])

    def validate_spread(
        self,
        snapshot: Optional[MarketSnapshot],
        ledger: PortfolioLedger,
        current_utc: datetime,
        symbol: str,
        near_prompt_date: date,
        far_prompt_date: date,
        strategy: SpreadStrategy,
        lots: Any,
        order_type: OrderType,
        near_limit_price: Optional[Decimal] = None,
        far_limit_price: Optional[Decimal] = None,
    ) -> ControlCheckResult:
        fresh = self.check_market_data_freshness(snapshot, current_utc)
        if not fresh.passed:
            return fresh
        assert snapshot is not None

        if not self.contracts.contains(symbol):
            return ControlCheckResult(
                False, "UNKNOWN_CONTRACT", f"Unknown contract symbol: {symbol!r}"
            )
        spec = self.contracts.get(symbol)

        qty_check = self._validate_quantity(lots)
        if not qty_check.passed:
            return qty_check

        near_d = parse_iso_date(near_prompt_date)
        far_d = parse_iso_date(far_prompt_date)
        if far_d <= near_d:
            return ControlCheckResult(
                False,
                "INVALID_SPREAD_PROMPTS",
                f"Far prompt {far_d.isoformat()} must be strictly after near prompt {near_d.isoformat()}",
            )

        for label, d in (("near", near_d), ("far", far_d)):
            res = self.calendar.validate_prompt_date(d, snapshot.valuation_date)
            if not res.valid:
                return ControlCheckResult(
                    False,
                    "INVALID_PROMPT_DATE",
                    f"Rejected {label} prompt date for {symbol}: {res.reason}",
                    {"leg": label, "prompt_date": d.isoformat()},
                )

        if order_type is OrderType.LIMIT:
            for label, lp in (("near", near_limit_price), ("far", far_limit_price)):
                if lp is None:
                    return ControlCheckResult(
                        False, "MISSING_LIMIT_PRICE", f"Limit spread requires {label}_limit_price"
                    )
                if not spec.is_valid_price(lp):
                    return ControlCheckResult(
                        False,
                        "INVALID_TICK_PRICE",
                        f"{label} limit price {lp} is not aligned to tick {spec.tick_size}",
                    )

        near_sign = 1 if strategy is SpreadStrategy.BORROW else -1
        far_sign = -near_sign
        return self._validate_concentration(
            ledger,
            symbol,
            [(near_d, lots * near_sign), (far_d, lots * far_sign)],
        )
