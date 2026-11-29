"""Exact Decimal inventory, cash, carry accrual, margin, and PnL ledger."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional, Tuple

from .contracts import ContractRegistry
from .market import MarketSnapshot
from .types import OrderSide, parse_iso_date, quantize_money, to_decimal


@dataclass(frozen=True)
class FillRecord:
    fill_id: str
    order_id: str
    correlation_id: str
    timestamp_utc: datetime
    symbol: str
    prompt_date: date
    side: OrderSide
    lots: int
    tonnes: Decimal
    price: Decimal
    notional_usd: Decimal
    leg_role: str = "OUTRIGHT"  # OUTRIGHT, SPREAD_NEAR, SPREAD_FAR


@dataclass
class MaturityPosition:
    """Position bucket for a single (symbol, prompt_date) maturity."""

    symbol: str
    prompt_date: date
    tonnes_per_lot: int
    net_lots: int = 0
    avg_entry_price: Decimal = Decimal("0.00")
    realized_pnl_usd: Decimal = Decimal("0.00")

    @property
    def net_tonnes(self) -> Decimal:
        return Decimal(self.net_lots) * Decimal(self.tonnes_per_lot)

    def apply_fill(self, side: OrderSide, lots: int, price: Decimal) -> Decimal:
        """Update weighted average cost and return realized PnL in USD."""
        if lots <= 0:
            raise ValueError("Fill lots must be strictly positive")
        signed_qty = lots * side.sign
        old_lots = self.net_lots
        realized = Decimal("0.00")

        if old_lots == 0 or (old_lots > 0 and signed_qty > 0) or (old_lots < 0 and signed_qty < 0):
            # Opening or increasing position in same direction
            total_abs_lots = abs(old_lots) + lots
            weighted = (
                Decimal(abs(old_lots)) * self.avg_entry_price + Decimal(lots) * price
            ) / Decimal(total_abs_lots)
            self.net_lots = old_lots + signed_qty
            self.avg_entry_price = weighted
        else:
            # Closing or reversing position
            closed_lots = min(abs(old_lots), lots)
            closed_tonnes = Decimal(closed_lots) * Decimal(self.tonnes_per_lot)
            if old_lots > 0:
                # Closing long with a sell
                realized = quantize_money((price - self.avg_entry_price) * closed_tonnes)
            else:
                # Closing short with a buy
                realized = quantize_money((self.avg_entry_price - price) * closed_tonnes)
            self.realized_pnl_usd = quantize_money(self.realized_pnl_usd + realized)

            remaining = old_lots + signed_qty
            self.net_lots = remaining
            if remaining == 0:
                self.avg_entry_price = Decimal("0.00")
            elif (old_lots > 0 and remaining < 0) or (old_lots < 0 and remaining > 0):
                # Reversed through zero; residual takes fill price
                self.avg_entry_price = price

        return realized

    def unrealized_pnl(self, mark_price: Decimal) -> Decimal:
        if self.net_lots == 0:
            return Decimal("0.00")
        return quantize_money((mark_price - self.avg_entry_price) * self.net_tonnes)


@dataclass(frozen=True)
class CarryAccrualRecord:
    timestamp_utc: datetime
    days: int
    financing_cost_usd: Decimal
    warehouse_rent_usd: Decimal
    total_carry_usd: Decimal


@dataclass(frozen=True)
class LedgerSummary:
    initial_cash_usd: Decimal
    cash_balance_usd: Decimal
    realized_pnl_usd: Decimal
    unrealized_pnl_usd: Decimal
    cumulative_carry_usd: Decimal
    net_equity_usd: Decimal
    initial_margin_usd: Decimal
    margin_utilization_ratio: Decimal
    reconciliation_diff_usd: Decimal
    reconciled: bool
    open_maturities: int


class PortfolioLedger:
    """Tracks per-maturity positions, cash, realized/unrealized PnL, carry, and margin."""

    def __init__(
        self,
        contracts: ContractRegistry,
        initial_cash_usd: Decimal = Decimal("5000000.00"),
        annual_financing_rate: Decimal = Decimal("0.0525"),
        day_count_basis: int = 365,
        outright_im_rate: Decimal = Decimal("0.10"),
        spread_margin_credit: Decimal = Decimal("0.75"),
    ) -> None:
        self.contracts = contracts
        self.initial_cash_usd = quantize_money(to_decimal(initial_cash_usd, "initial_cash_usd"))
        self.cash_balance_usd = self.initial_cash_usd
        self.annual_financing_rate = to_decimal(annual_financing_rate, "annual_financing_rate")
        self.day_count_basis = int(day_count_basis)
        self.outright_im_rate = to_decimal(outright_im_rate, "outright_im_rate")
        self.spread_margin_credit = to_decimal(spread_margin_credit, "spread_margin_credit")

        self.positions: Dict[Tuple[str, date], MaturityPosition] = {}
        self.fills: List[FillRecord] = []
        self.carry_history: List[CarryAccrualRecord] = []
        self.cumulative_realized_pnl_usd = Decimal("0.00")
        self.cumulative_carry_usd = Decimal("0.00")

    def get_position(self, symbol: str, prompt_date: date) -> MaturityPosition:
        key = (symbol, parse_iso_date(prompt_date))
        if key not in self.positions:
            spec = self.contracts.get(symbol)
            self.positions[key] = MaturityPosition(
                symbol=symbol,
                prompt_date=key[1],
                tonnes_per_lot=spec.tonnes_per_lot,
            )
        return self.positions[key]

    def record_fill(self, fill: FillRecord) -> Decimal:
        """Apply a fill to the maturity position and update realized PnL / cash."""
        pos = self.get_position(fill.symbol, fill.prompt_date)
        realized = pos.apply_fill(fill.side, fill.lots, fill.price)
        self.cumulative_realized_pnl_usd = quantize_money(
            self.cumulative_realized_pnl_usd + realized
        )
        # Variation-margin / forward-settlement convention: cash reflects realized PnL & carry
        self.cash_balance_usd = quantize_money(self.cash_balance_usd + realized)
        self.fills.append(fill)
        return realized

    def accrue_carry(
        self,
        timestamp_utc: datetime,
        snapshot: MarketSnapshot,
        days: int = 1,
        annual_financing_rate: Optional[Decimal] = None,
    ) -> CarryAccrualRecord:
        """Accrue financing and synthetic warehouse rent on net inventory exposures.

        Convention:
        - Long forward exposure (net_lots > 0) pays financing + synthetic warehouse rent
          (negative cash carry).
        - Short forward exposure (net_lots < 0) earns financing rebate offset (positive carry)
          on financing leg without receiving physical warehouse rent.
        """
        if days <= 0:
            raise ValueError("Carry accrual days must be strictly positive")
        rate = (
            self.annual_financing_rate
            if annual_financing_rate is None
            else to_decimal(annual_financing_rate, "annual_financing_rate")
        )
        day_frac = Decimal(days) / Decimal(self.day_count_basis)
        financing_total = Decimal("0.00")
        rent_total = Decimal("0.00")

        for (symbol, prompt_date), pos in sorted(self.positions.items()):
            if pos.net_lots == 0:
                continue
            spec = self.contracts.get(symbol)
            mark = snapshot.get_curve(symbol).mid_price_for_prompt(prompt_date)
            signed_notional = pos.net_tonnes * mark
            # Long pays financing (-); short receives financing (+)
            fin = quantize_money(-signed_notional * rate * day_frac)
            financing_total = quantize_money(financing_total + fin)
            if pos.net_lots > 0:
                rent = quantize_money(
                    -pos.net_tonnes * spec.warehouse_rent_per_tonne_day * Decimal(days)
                )
                rent_total = quantize_money(rent_total + rent)

        total_carry = quantize_money(financing_total + rent_total)
        self.cumulative_carry_usd = quantize_money(self.cumulative_carry_usd + total_carry)
        self.cash_balance_usd = quantize_money(self.cash_balance_usd + total_carry)

        rec = CarryAccrualRecord(
            timestamp_utc=timestamp_utc,
            days=days,
            financing_cost_usd=financing_total,
            warehouse_rent_usd=rent_total,
            total_carry_usd=total_carry,
        )
        self.carry_history.append(rec)
        return rec

    def gross_lots_for_symbol(self, symbol: str) -> int:
        return sum(
            abs(pos.net_lots)
            for (sym, _), pos in self.positions.items()
            if sym == symbol and pos.net_lots != 0
        )

    def net_lots_for_symbol(self, symbol: str) -> int:
        return sum(
            pos.net_lots
            for (sym, _), pos in self.positions.items()
            if sym == symbol and pos.net_lots != 0
        )

    def open_positions(self) -> List[MaturityPosition]:
        return [
            pos
            for _, pos in sorted(self.positions.items(), key=lambda kv: (kv[0][0], kv[0][1]))
            if pos.net_lots != 0
        ]

    def calculate_initial_margin(
        self,
        snapshot: MarketSnapshot,
        margin_multiplier: Decimal = Decimal("1.00"),
    ) -> Decimal:
        """Compute initial margin with calendar-spread offset credit per metal.

        For each metal:
        - Matched calendar-spread lots = min(total_long_lots, total_short_lots)
        - Net outright lots = abs(total_long_lots - total_short_lots)
        - Outright IM = net_outright_tonnes * avg_mark * outright_im_rate
        - Spread IM   = matched_spread_tonnes * avg_mark * outright_im_rate * (1 - spread_margin_credit)
        """
        mult = to_decimal(margin_multiplier, "margin_multiplier")
        total_im = Decimal("0.00")
        symbols = sorted({sym for sym, _ in self.positions.keys()})

        for sym in symbols:
            spec = self.contracts.get(sym)
            curve = snapshot.get_curve(sym)
            long_lots = 0
            short_lots = 0
            weighted_mark_sum = Decimal("0.00")
            gross_lots = 0

            for (pos_sym, p_date), pos in self.positions.items():
                if pos_sym != sym or pos.net_lots == 0:
                    continue
                mark = curve.mid_price_for_prompt(p_date)
                abs_l = abs(pos.net_lots)
                gross_lots += abs_l
                weighted_mark_sum += Decimal(abs_l) * mark
                if pos.net_lots > 0:
                    long_lots += abs_l
                else:
                    short_lots += abs_l

            if gross_lots == 0:
                continue

            avg_mark = weighted_mark_sum / Decimal(gross_lots)
            spread_lots = min(long_lots, short_lots)
            outright_lots = abs(long_lots - short_lots)

            outright_notional = spec.lots_to_tonnes(outright_lots) * avg_mark
            spread_notional = spec.lots_to_tonnes(spread_lots) * avg_mark

            outright_im = outright_notional * self.outright_im_rate
            spread_im = (
                spread_notional
                * self.outright_im_rate
                * (Decimal("1") - self.spread_margin_credit)
            )
            total_im = quantize_money(total_im + (outright_im + spread_im) * mult)

        return total_im

    def summary(
        self,
        snapshot: MarketSnapshot,
        margin_multiplier: Decimal = Decimal("1.00"),
    ) -> LedgerSummary:
        unrealized = Decimal("0.00")
        open_count = 0
        for (sym, p_date), pos in self.positions.items():
            if pos.net_lots == 0:
                continue
            open_count += 1
            mark = snapshot.get_curve(sym).mid_price_for_prompt(p_date)
            unrealized = quantize_money(unrealized + pos.unrealized_pnl(mark))

        expected_cash = quantize_money(
            self.initial_cash_usd + self.cumulative_realized_pnl_usd + self.cumulative_carry_usd
        )
        recon_diff = quantize_money(self.cash_balance_usd - expected_cash)
        net_equity = quantize_money(self.cash_balance_usd + unrealized)
        initial_margin = self.calculate_initial_margin(snapshot, margin_multiplier=margin_multiplier)
        if net_equity <= Decimal("0"):
            util = Decimal("9.9999")
        else:
            util = (initial_margin / net_equity).quantize(Decimal("0.0001"))

        return LedgerSummary(
            initial_cash_usd=self.initial_cash_usd,
            cash_balance_usd=self.cash_balance_usd,
            realized_pnl_usd=self.cumulative_realized_pnl_usd,
            unrealized_pnl_usd=unrealized,
            cumulative_carry_usd=self.cumulative_carry_usd,
            net_equity_usd=net_equity,
            initial_margin_usd=initial_margin,
            margin_utilization_ratio=util,
            reconciliation_diff_usd=recon_diff,
            reconciled=(abs(recon_diff) <= Decimal("0.01")),
            open_maturities=open_count,
        )
