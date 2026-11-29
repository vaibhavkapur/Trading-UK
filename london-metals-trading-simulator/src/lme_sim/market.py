"""Deterministic synthetic forward-curve and order-book depth generator.

Spread sign convention (explicitly documented & reconciled):
    calendar_spread(near_prompt, far_prompt) = mid(far_prompt) - mid(near_prompt)
    - Positive (> 0): Contango (far trades above near)
    - Negative (< 0): Backwardation (near trades above far)
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from .calendar import PromptCalendar
from .contracts import ContractRegistry, ContractSpec
from .types import (
    format_utc_timestamp,
    parse_iso_date,
    parse_utc_timestamp,
    quantize_tick,
    to_decimal,
)


@dataclass(frozen=True)
class PriceLevel:
    price: Decimal
    lots: int


@dataclass
class PromptOrderBook:
    """Mutable L2 order book for a single (symbol, prompt_date) snapshot."""

    symbol: str
    prompt_date: date
    mid_price: Decimal
    bids: List[PriceLevel]  # sorted descending by price
    asks: List[PriceLevel]  # sorted ascending by price

    @property
    def best_bid(self) -> Optional[Decimal]:
        for lvl in self.bids:
            if lvl.lots > 0:
                return lvl.price
        return None

    @property
    def best_ask(self) -> Optional[Decimal]:
        for lvl in self.asks:
            if lvl.lots > 0:
                return lvl.price
        return None

    def available_bid_lots(self, min_price: Optional[Decimal] = None) -> int:
        return sum(
            lvl.lots
            for lvl in self.bids
            if lvl.lots > 0 and (min_price is None or lvl.price >= min_price)
        )

    def available_ask_lots(self, max_price: Optional[Decimal] = None) -> int:
        return sum(
            lvl.lots
            for lvl in self.asks
            if lvl.lots > 0 and (max_price is None or lvl.price <= max_price)
        )

    def consume_asks(
        self,
        lots: int,
        limit_price: Optional[Decimal] = None,
    ) -> List[Tuple[Decimal, int]]:
        """Walk the ask ladder for a BUY order. Returns list of (fill_price, fill_lots)."""
        remaining = lots
        fills: List[Tuple[Decimal, int]] = []
        new_asks: List[PriceLevel] = []
        for lvl in self.asks:
            if remaining > 0 and lvl.lots > 0 and (limit_price is None or lvl.price <= limit_price):
                take = min(remaining, lvl.lots)
                fills.append((lvl.price, take))
                remaining -= take
                if lvl.lots - take > 0:
                    new_asks.append(PriceLevel(lvl.price, lvl.lots - take))
            else:
                new_asks.append(lvl)
        self.asks = new_asks
        return fills

    def consume_bids(
        self,
        lots: int,
        limit_price: Optional[Decimal] = None,
    ) -> List[Tuple[Decimal, int]]:
        """Walk the bid ladder for a SELL order. Returns list of (fill_price, fill_lots)."""
        remaining = lots
        fills: List[Tuple[Decimal, int]] = []
        new_bids: List[PriceLevel] = []
        for lvl in self.bids:
            if remaining > 0 and lvl.lots > 0 and (limit_price is None or lvl.price >= limit_price):
                take = min(remaining, lvl.lots)
                fills.append((lvl.price, take))
                remaining -= take
                if lvl.lots - take > 0:
                    new_bids.append(PriceLevel(lvl.price, lvl.lots - take))
            else:
                new_bids.append(lvl)
        self.bids = new_bids
        return fills


@dataclass
class ForwardCurve:
    """Deterministic forward curve for a single metal contract."""

    symbol: str
    valuation_date: date
    as_of_utc: datetime
    regime: str
    cash_prompt: date
    cash_price: Decimal
    slope_bps_per_month: Decimal
    tick_size: Decimal
    tenor_points: Dict[str, Tuple[date, Decimal]]

    def mid_price_for_prompt(self, prompt_date: date) -> Decimal:
        """Exact deterministic forward mid price for any valid prompt date.

        Computed via linear term-structure interpolation on calendar days from Cash:
            mid(d) = cash_price * (1 + (slope_bps_per_month / 10_000) * (days_from_cash / 30))
        quantized to contract tick_size.
        """
        d = parse_iso_date(prompt_date)
        days = Decimal((d - self.cash_prompt).days)
        months_equiv = days / Decimal("30")
        slope_fraction = self.slope_bps_per_month / Decimal("10000")
        raw_mid = self.cash_price * (Decimal("1") + slope_fraction * months_equiv)
        if raw_mid <= Decimal("0"):
            raw_mid = self.tick_size
        return quantize_tick(raw_mid, self.tick_size)

    def calendar_spread(self, near_prompt: date, far_prompt: date) -> Decimal:
        """Signed forward curve spread: mid(far_prompt) - mid(near_prompt).

        Positive in contango, negative in backwardation.
        """
        near = parse_iso_date(near_prompt)
        far = parse_iso_date(far_prompt)
        if far <= near:
            raise ValueError(
                f"far_prompt ({far.isoformat()}) must be strictly after near_prompt ({near.isoformat()})"
            )
        return self.mid_price_for_prompt(far) - self.mid_price_for_prompt(near)


@dataclass
class MarketSnapshot:
    """Point-in-time market data state across contracts with explicit provenance."""

    snapshot_id: str
    valuation_date: date
    as_of_utc: datetime
    regime: str
    seed: int
    curves: Dict[str, ForwardCurve]
    books: Dict[Tuple[str, date], PromptOrderBook] = field(default_factory=dict)
    depth_levels: int = 5
    depth_scale: Decimal = Decimal("1.00")
    source: str = "synthetic_deterministic_generator"
    revision: str = "rev-1"

    def age_seconds(self, current_utc: datetime) -> float:
        cur = parse_utc_timestamp(current_utc)
        return (cur - self.as_of_utc).total_seconds()

    def get_curve(self, symbol: str) -> ForwardCurve:
        if symbol not in self.curves:
            raise KeyError(f"No forward curve available for {symbol!r}")
        return self.curves[symbol]

    def get_or_build_book(
        self,
        contract: ContractSpec,
        prompt_date: date,
        depth_override: Optional[Dict[str, List[int]]] = None,
    ) -> PromptOrderBook:
        key = (contract.symbol, parse_iso_date(prompt_date))
        if key not in self.books:
            curve = self.get_curve(contract.symbol)
            self.books[key] = _build_deterministic_book(
                contract=contract,
                prompt_date=key[1],
                curve=curve,
                seed=self.seed,
                depth_levels=self.depth_levels,
                depth_scale=self.depth_scale,
                depth_override=depth_override,
            )
        return self.books[key]


def _deterministic_rng(seed: int, salt: str) -> random.Random:
    digest = hashlib.sha256(f"{seed}:{salt}".encode("utf-8")).hexdigest()
    return random.Random(int(digest[:16], 16))


def _build_deterministic_book(
    contract: ContractSpec,
    prompt_date: date,
    curve: ForwardCurve,
    seed: int,
    depth_levels: int = 5,
    depth_scale: Decimal = Decimal("1.00"),
    depth_override: Optional[Dict[str, List[int]]] = None,
) -> PromptOrderBook:
    mid = curve.mid_price_for_prompt(prompt_date)
    half_spread = quantize_tick(contract.default_half_spread, contract.tick_size)
    if half_spread < contract.tick_size:
        half_spread = contract.tick_size

    best_bid = max(contract.tick_size, mid - half_spread)
    best_ask = mid + half_spread

    rng = _deterministic_rng(seed, f"{contract.symbol}:{prompt_date.isoformat()}:{curve.regime}")
    days_out = max(0, (prompt_date - curve.cash_prompt).days)
    # Nearby & 3M liquid; outer prompts thinner
    liquidity_factor = Decimal("1.0") if days_out <= 95 else Decimal("0.6")

    if depth_override and "bid_lots_per_level" in depth_override:
        bid_qtys = [int(q) for q in depth_override["bid_lots_per_level"]]
    else:
        bid_qtys = []
        for lvl in range(depth_levels):
            base = rng.randint(10, 18) + lvl * 2
            scaled = max(1, int((Decimal(base) * liquidity_factor * depth_scale)))
            bid_qtys.append(scaled)

    if depth_override and "ask_lots_per_level" in depth_override:
        ask_qtys = [int(q) for q in depth_override["ask_lots_per_level"]]
    else:
        ask_qtys = []
        for lvl in range(depth_levels):
            base = rng.randint(10, 18) + lvl * 2
            scaled = max(1, int((Decimal(base) * liquidity_factor * depth_scale)))
            ask_qtys.append(scaled)

    bids = [
        PriceLevel(max(contract.tick_size, best_bid - contract.tick_size * i), q)
        for i, q in enumerate(bid_qtys)
        if q > 0
    ]
    asks = [
        PriceLevel(best_ask + contract.tick_size * i, q)
        for i, q in enumerate(ask_qtys)
        if q > 0
    ]
    return PromptOrderBook(
        symbol=contract.symbol,
        prompt_date=prompt_date,
        mid_price=mid,
        bids=bids,
        asks=asks,
    )


class SyntheticMarketGenerator:
    """Generates reproducible forward curves and multi-level order books."""

    def __init__(
        self,
        contracts: ContractRegistry,
        calendar: PromptCalendar,
        seed: int = 20260615,
        depth_levels: int = 5,
    ) -> None:
        self.contracts = contracts
        self.calendar = calendar
        self.seed = seed
        self.depth_levels = depth_levels

    def generate_snapshot(
        self,
        snapshot_id: str,
        valuation_date: date,
        as_of_utc: datetime,
        regime: str = "contango",
        spot_shock_pct: Decimal = Decimal("0.00"),
        curve_slope_bps_per_month: Optional[Decimal] = None,
        depth_scale: Decimal = Decimal("1.00"),
        depth_overrides: Optional[Dict[str, Dict[str, List[int]]]] = None,
    ) -> MarketSnapshot:
        val = parse_iso_date(valuation_date)
        as_of = parse_utc_timestamp(as_of_utc)
        shock = to_decimal(spot_shock_pct, "spot_shock_pct")
        scale = to_decimal(depth_scale, "depth_scale")

        if curve_slope_bps_per_month is None:
            if regime == "contango":
                slope = Decimal("45")
            elif regime == "backwardation":
                slope = Decimal("-90")
            elif regime == "flat":
                slope = Decimal("0")
            else:
                raise ValueError(f"Unsupported market regime: {regime!r}")
        else:
            slope = to_decimal(curve_slope_bps_per_month, "curve_slope_bps_per_month")

        tenors = self.calendar.standard_tenor_prompts(val)
        cash_prompt = tenors["CASH"]
        curves: Dict[str, ForwardCurve] = {}
        books: Dict[Tuple[str, date], PromptOrderBook] = {}
        overrides = depth_overrides or {}

        for spec in self.contracts.all():
            shocked_cash = quantize_tick(
                spec.reference_cash_price * (Decimal("1") + shock),
                spec.tick_size,
            )
            tenor_points: Dict[str, Tuple[date, Decimal]] = {}
            curve = ForwardCurve(
                symbol=spec.symbol,
                valuation_date=val,
                as_of_utc=as_of,
                regime=regime,
                cash_prompt=cash_prompt,
                cash_price=shocked_cash,
                slope_bps_per_month=slope,
                tick_size=spec.tick_size,
                tenor_points=tenor_points,
            )
            for tenor_label, p_date in tenors.items():
                mid = curve.mid_price_for_prompt(p_date)
                tenor_points[tenor_label] = (p_date, mid)
                override_key = f"{spec.symbol}:{p_date.isoformat()}"
                books[(spec.symbol, p_date)] = _build_deterministic_book(
                    contract=spec,
                    prompt_date=p_date,
                    curve=curve,
                    seed=self.seed,
                    depth_levels=self.depth_levels,
                    depth_scale=scale,
                    depth_override=overrides.get(override_key),
                )
            curves[spec.symbol] = curve

        # Also materialize any explicitly overridden prompt dates not in standard tenors
        for override_key, override_val in overrides.items():
            if ":" not in override_key:
                continue
            sym, date_str = override_key.split(":", 1)
            if self.contracts.contains(sym):
                p_date = parse_iso_date(date_str)
                spec = self.contracts.get(sym)
                books[(sym, p_date)] = _build_deterministic_book(
                    contract=spec,
                    prompt_date=p_date,
                    curve=curves[sym],
                    seed=self.seed,
                    depth_levels=self.depth_levels,
                    depth_scale=scale,
                    depth_override=override_val,
                )

        return MarketSnapshot(
            snapshot_id=snapshot_id,
            valuation_date=val,
            as_of_utc=as_of,
            regime=regime,
            seed=self.seed,
            curves=curves,
            books=books,
            depth_levels=self.depth_levels,
            depth_scale=scale,
            revision=f"snap-{format_utc_timestamp(as_of)}",
        )
