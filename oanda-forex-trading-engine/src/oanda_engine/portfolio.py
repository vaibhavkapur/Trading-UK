"""Exact-decimal portfolio ledger, netting/hedging positions, exposure, margin, financing, and P&L."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from typing import Mapping, Optional

from oanda_engine.config import FinancingSettings, RiskLimits
from oanda_engine.conversion import FXConverter
from oanda_engine.instruments import InstrumentCatalog
from oanda_engine.models import (
    AccountSnapshot,
    ExposureReport,
    PnLAttribution,
    PositionSummary,
    PriceQuote,
    ReconciliationReport,
    Trade,
    TransactionEvent,
)
from oanda_engine.types import AccountMode, PCT_QUANT, round_money, to_decimal


class PortfolioLedger:
    """Maintains account balances, open trades/positions, margin, financing, and P&L attribution.

    Key correctness guarantees:
    - Exact Decimal arithmetic (`ROUND_HALF_EVEN` to 4 decimal places for home currency).
    - Strict transaction-ID deduplication (`seen_transaction_ids`): re-delivering an already
      processed transaction ID is a no-op and never double-applies balance/position/P&L changes.
    - Explicit support for both `AccountMode.NETTING` and `AccountMode.HEDGING`.
    """

    def __init__(
        self,
        *,
        account_id: str,
        home_currency: str,
        account_mode: AccountMode,
        catalog: InstrumentCatalog,
        risk_limits: RiskLimits,
        financing_settings: FinancingSettings,
        initial_balance: Decimal = Decimal("0.0000"),
        last_transaction_id: str = "0",
    ) -> None:
        self.account_id = account_id
        self.home_currency = home_currency.upper()
        self.account_mode = account_mode
        self.catalog = catalog
        self.risk_limits = risk_limits
        self.financing_settings = financing_settings

        self.balance: Decimal = round_money(initial_balance)
        self.last_transaction_id: str = str(last_transaction_id)
        self.realised_trade_pnl: Decimal = Decimal("0.0000")
        self.financing_pnl: Decimal = Decimal("0.0000")
        self.commission_total: Decimal = Decimal("0.0000")

        self._seen_transaction_ids: set[str] = set()
        self._transactions_by_id: dict[str, TransactionEvent] = {}
        self._fills_by_client_order_id: dict[str, TransactionEvent] = {}
        self._open_trades: dict[str, Trade] = {}
        self._realised_by_instrument: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        self._financing_by_instrument: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        self._commission_by_instrument: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))

    def load_snapshot(self, snapshot: AccountSnapshot) -> None:
        """Initialize ledger state from a bootstrap OANDA v20 account snapshot."""
        self.account_id = snapshot.account_id
        self.home_currency = snapshot.currency.upper()
        self.balance = round_money(snapshot.balance)
        self.realised_trade_pnl = round_money(snapshot.realised_pl)
        self.financing_pnl = round_money(snapshot.financing)
        self.commission_total = round_money(snapshot.commission)
        self.last_transaction_id = snapshot.last_transaction_id
        self._open_trades.clear()
        for raw_trade in snapshot.open_trades:
            tid = str(raw_trade["id"])
            self._open_trades[tid] = Trade(
                trade_id=tid,
                instrument=str(raw_trade["instrument"]).upper(),
                units=to_decimal(raw_trade["currentUnits"]),
                open_price=to_decimal(raw_trade["price"]),
                open_time=datetime.fromisoformat(
                    str(raw_trade.get("openTime", "2026-01-01T00:00:00+00:00")).replace("Z", "+00:00")
                ),
                financing=to_decimal(raw_trade.get("financing", "0")),
                realised_pl=to_decimal(raw_trade.get("realizedPL", "0")),
            )

    @property
    def seen_transaction_ids(self) -> frozenset[str]:
        return frozenset(self._seen_transaction_ids)

    @property
    def open_trades(self) -> list[Trade]:
        return list(self._open_trades.values())

    def get_fill_by_client_order_id(self, client_order_id: str) -> Optional[TransactionEvent]:
        return self._fills_by_client_order_id.get(client_order_id)

    def apply_transaction(
        self,
        tx: TransactionEvent,
        *,
        quotes: Mapping[str, PriceQuote],
    ) -> bool:
        """Apply a transaction idempotently. Returns True if applied, False if duplicate."""
        if tx.transaction_id in self._seen_transaction_ids:
            return False

        self._seen_transaction_ids.add(tx.transaction_id)
        self._transactions_by_id[tx.transaction_id] = tx
        if int(tx.transaction_id) > int(self.last_transaction_id):
            self.last_transaction_id = tx.transaction_id

        if tx.tx_type == "ORDER_FILL":
            self._apply_order_fill(tx, quotes=quotes)
        elif tx.tx_type == "DAILY_FINANCING":
            self._apply_daily_financing(tx)
        elif tx.tx_type == "TRANSFER_FUNDS":
            amount = to_decimal(tx.raw.get("amount", "0"))
            self.balance = round_money(self.balance + amount)
        # Other metadata transactions (MARKET_ORDER, LIMIT_ORDER, ORDER_CANCEL) advance the cursor only.
        return True

    def _apply_order_fill(
        self,
        tx: TransactionEvent,
        *,
        quotes: Mapping[str, PriceQuote],
    ) -> None:
        if not tx.instrument or tx.price is None or tx.units == 0:
            return
        inst = self.catalog.get(tx.instrument)
        if tx.client_order_id:
            self._fills_by_client_order_id[tx.client_order_id] = tx

        computed_pl_home = self._update_positions_for_fill(tx, quotes=quotes)

        # Use explicit broker-reported P&L when non-zero or closing, else our exact computed home P&L
        realised_pl = round_money(tx.pl) if "pl" in tx.raw else computed_pl_home
        financing = round_money(tx.financing)
        commission = round_money(tx.commission)

        self.realised_trade_pnl = round_money(self.realised_trade_pnl + realised_pl)
        self.financing_pnl = round_money(self.financing_pnl + financing)
        self.commission_total = round_money(self.commission_total + commission)

        self._realised_by_instrument[inst.name] = round_money(
            self._realised_by_instrument[inst.name] + realised_pl
        )
        self._financing_by_instrument[inst.name] = round_money(
            self._financing_by_instrument[inst.name] + financing
        )
        self._commission_by_instrument[inst.name] = round_money(
            self._commission_by_instrument[inst.name] + commission
        )

        # Balance reflects realised P&L + financing + commission (OANDA reports commission as <=0 or fee;
        # we normalize commission as positive cost subtracted if positive, or added if already negative).
        commission_delta = -abs(commission) if commission > 0 else commission
        self.balance = round_money(self.balance + realised_pl + financing + commission_delta)

    def _update_positions_for_fill(
        self,
        tx: TransactionEvent,
        *,
        quotes: Mapping[str, PriceQuote],
    ) -> Decimal:
        assert tx.instrument is not None and tx.price is not None
        inst = self.catalog.get(tx.instrument)
        converter = FXConverter(quotes)
        realised_quote = Decimal("0")

        if self.account_mode == AccountMode.HEDGING:
            closed_specs = tx.raw.get("tradesClosed") or tx.raw.get("tradeReduced")
            if isinstance(closed_specs, Mapping):
                closed_list = [closed_specs]
            else:
                closed_list = list(closed_specs or [])

            remaining = tx.units
            for spec in closed_list:
                tid = str(spec.get("tradeID", ""))
                if tid in self._open_trades:
                    trade = self._open_trades[tid]
                    close_units = to_decimal(spec.get("units", str(remaining)))
                    close_abs = min(abs(trade.units), abs(close_units))
                    if trade.units > 0:
                        realised_quote += close_abs * (tx.price - trade.open_price)
                        trade.units -= close_abs
                        remaining += close_abs
                    else:
                        realised_quote += close_abs * (trade.open_price - tx.price)
                        trade.units += close_abs
                        remaining -= close_abs
                    if trade.units == 0:
                        del self._open_trades[tid]

            if remaining != 0:
                trade_opened = tx.raw.get("tradeOpened") or {}
                trade_id = str(trade_opened.get("tradeID", tx.transaction_id))
                self._open_trades[trade_id] = Trade(
                    trade_id=trade_id,
                    instrument=inst.name,
                    units=remaining,
                    open_price=tx.price,
                    open_time=tx.time,
                    client_order_id=tx.client_order_id,
                )
        else:
            # NETTING mode: opposite fills reduce/close existing trades FIFO, excess flips side
            remaining = tx.units
            same_inst_trades = [
                t for t in self._open_trades.values() if t.instrument == inst.name
            ]
            for trade in same_inst_trades:
                if remaining == 0:
                    break
                if (trade.units > 0 and remaining < 0) or (trade.units < 0 and remaining > 0):
                    close_abs = min(abs(trade.units), abs(remaining))
                    if trade.units > 0:
                        realised_quote += close_abs * (tx.price - trade.open_price)
                        trade.units -= close_abs
                        remaining += close_abs
                    else:
                        realised_quote += close_abs * (trade.open_price - tx.price)
                        trade.units += close_abs
                        remaining -= close_abs
                    if trade.units == 0:
                        del self._open_trades[trade.trade_id]

            if remaining != 0:
                trade_opened = tx.raw.get("tradeOpened") or {}
                trade_id = str(trade_opened.get("tradeID", tx.transaction_id))
                self._open_trades[trade_id] = Trade(
                    trade_id=trade_id,
                    instrument=inst.name,
                    units=remaining,
                    open_price=tx.price,
                    open_time=tx.time,
                    client_order_id=tx.client_order_id,
                )

        if realised_quote == 0:
            return Decimal("0.0000")
        pnl_home, _ = converter.convert_pnl(
            realised_quote,
            inst.quote_currency,
            self.home_currency,
            override_pair_price=(inst.name, tx.price),
        )
        return pnl_home

    def _apply_daily_financing(self, tx: TransactionEvent) -> None:
        fin = round_money(tx.financing)
        self.financing_pnl = round_money(self.financing_pnl + fin)
        self.balance = round_money(self.balance + fin)
        for pos_fin in tx.raw.get("positionFinancings", []):
            inst_name = str(pos_fin.get("instrument", "")).upper()
            pos_amt = round_money(to_decimal(pos_fin.get("financing", "0")))
            if inst_name:
                self._financing_by_instrument[inst_name] = round_money(
                    self._financing_by_instrument[inst_name] + pos_amt
                )
            for trade_fin in pos_fin.get("openTradeFinancings", []):
                tid = str(trade_fin.get("tradeID", ""))
                if tid in self._open_trades:
                    self._open_trades[tid].financing = round_money(
                        self._open_trades[tid].financing + to_decimal(trade_fin.get("financing", "0"))
                    )

    def estimate_daily_financing(
        self,
        *,
        as_of: datetime,
        quotes: Mapping[str, PriceQuote],
    ) -> dict[str, Decimal]:
        """Compute daily rollover financing per instrument in home currency for current open trades.

        Formula (per open trade):
          notional_home = abs(units) * base_to_home_mid_rate
          annual_rate   = instrument.financing.long_rate (if units > 0) else short_rate
          days_charged  = instrument.financing.days_charged(as_of)  # 3x on Wednesday rollover
          financing     = notional_home * annual_rate * days_charged / day_count_basis
        """
        converter = FXConverter(quotes)
        day_count = Decimal(str(self.financing_settings.day_count_basis))
        by_inst: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))

        for trade in self._open_trades.values():
            inst = self.catalog.get(trade.instrument)
            if self.financing_settings.use_instrument_rates:
                annual_rate = inst.financing.long_rate if trade.units > 0 else inst.financing.short_rate
            else:
                annual_rate = (
                    self.financing_settings.fallback_long_rate
                    if trade.units > 0
                    else self.financing_settings.fallback_short_rate
                )
            days = Decimal(str(inst.financing.days_charged(as_of)))
            notional_home, _ = converter.convert(
                abs(trade.units),
                inst.base_currency,
                self.home_currency,
                mode="mid",
                quantize_result=False,
            )
            fin_home = round_money(notional_home * annual_rate * days / day_count)
            by_inst[inst.name] = round_money(by_inst[inst.name] + fin_home)
        return dict(by_inst)

    def reconcile_snapshot(
        self,
        snapshot: AccountSnapshot,
        *,
        correlation_id: str,
        reconciled_at: datetime,
        previous_transaction_id: str,
        fetched_count: int,
        applied_count: int,
        duplicate_count: int,
        tolerance: Decimal = Decimal("0.01"),
    ) -> ReconciliationReport:
        """Compare local ledger balances and cursor against an authoritative account snapshot."""
        diff = round_money(self.balance - snapshot.balance)
        discrepancies: list[str] = []
        if abs(diff) > tolerance:
            discrepancies.append(
                f"Balance mismatch: ledger={self.balance} vs snapshot={snapshot.balance} (diff={diff})"
            )
        if int(self.last_transaction_id) < int(snapshot.last_transaction_id):
            discrepancies.append(
                f"Transaction cursor behind snapshot: ledger={self.last_transaction_id} vs snapshot={snapshot.last_transaction_id}"
            )
        return ReconciliationReport(
            correlation_id=correlation_id,
            reconciled_at=reconciled_at,
            previous_transaction_id=previous_transaction_id,
            new_transaction_id=self.last_transaction_id,
            fetched_count=fetched_count,
            applied_count=applied_count,
            duplicate_count=duplicate_count,
            snapshot_balance=round_money(snapshot.balance),
            ledger_balance=self.balance,
            balance_diff=diff,
            in_sync=len(discrepancies) == 0,
            discrepancies=tuple(discrepancies),
        )

    def compute_exposure(
        self,
        *,
        as_of: datetime,
        quotes: Mapping[str, PriceQuote],
        hypothetical_order: Optional[tuple[str, Decimal]] = None,
    ) -> ExposureReport:
        """Compute per-instrument positions, net/gross currency exposure in home currency, and margin."""
        converter = FXConverter(quotes)
        trades = list(self._open_trades.values())

        if hypothetical_order is not None:
            h_inst, h_units = hypothetical_order
            q = quotes[h_inst.upper()]
            exec_px = q.ask if h_units > 0 else q.bid
            trades = self._simulate_hypothetical_trades(trades, h_inst.upper(), h_units, exec_px, as_of)

        grouped: dict[str, list[Trade]] = defaultdict(list)
        for t in trades:
            grouped[t.instrument].append(t)

        all_instruments = sorted(
            set(grouped.keys())
            | set(self._realised_by_instrument.keys())
            | set(self._financing_by_instrument.keys())
        )

        by_instrument: dict[str, PositionSummary] = {}
        currency_exposures: dict[str, Decimal] = defaultdict(lambda: Decimal("0.0000"))
        total_unrealised = Decimal("0.0000")
        total_margin_used = Decimal("0.0000")
        total_gross_home = Decimal("0.0000")
        total_net_home = Decimal("0.0000")

        for inst_name in all_instruments:
            inst = self.catalog.get(inst_name)
            inst_trades = grouped.get(inst_name, [])
            long_trades = [t for t in inst_trades if t.units > 0]
            short_trades = [t for t in inst_trades if t.units < 0]

            long_units = sum((t.units for t in long_trades), Decimal("0"))
            short_units = sum((t.units for t in short_trades), Decimal("0"))
            net_units = long_units + short_units

            long_avg = (
                sum((t.units * t.open_price for t in long_trades), Decimal("0")) / long_units
                if long_units > 0
                else None
            )
            short_avg = (
                sum((abs(t.units) * t.open_price for t in short_trades), Decimal("0")) / abs(short_units)
                if short_units < 0
                else None
            )

            unrealised_home = Decimal("0.0000")
            margin_used = Decimal("0.0000")
            gross_home = Decimal("0.0000")
            net_home = Decimal("0.0000")

            if inst_trades:
                quote = quotes[inst_name]
                for t in inst_trades:
                    # Mark long to bid (exit price), short to ask (exit price)
                    if t.units > 0:
                        quote_pnl = t.units * (quote.bid - t.open_price)
                    else:
                        quote_pnl = abs(t.units) * (t.open_price - quote.ask)
                    pnl_h, _ = converter.convert_pnl(
                        quote_pnl, inst.quote_currency, self.home_currency
                    )
                    unrealised_home = round_money(unrealised_home + pnl_h)

                    # Decompose currency legs: +units BASE, -units * mid QUOTE
                    currency_exposures[inst.base_currency] += t.units
                    currency_exposures[inst.quote_currency] -= t.units * quote.mid

                gross_units = long_units + abs(short_units)
                gross_home, _ = converter.convert(
                    gross_units, inst.base_currency, self.home_currency, mode="mid"
                )
                net_home, _ = converter.convert(
                    net_units, inst.base_currency, self.home_currency, mode="mid"
                )
                # In hedging mode margin uses max(long, short) or gross; conservative prototype uses gross
                margin_basis_units = (
                    gross_units if self.account_mode == AccountMode.HEDGING else abs(net_units)
                )
                margin_notional_home, _ = converter.convert(
                    margin_basis_units,
                    inst.base_currency,
                    self.home_currency,
                    mode="mid",
                    quantize_result=False,
                )
                margin_used = round_money(margin_notional_home * inst.margin_rate)

            total_unrealised = round_money(total_unrealised + unrealised_home)
            total_margin_used = round_money(total_margin_used + margin_used)
            total_gross_home = round_money(total_gross_home + gross_home)
            total_net_home = round_money(total_net_home + net_home)

            by_instrument[inst_name] = PositionSummary(
                instrument=inst_name,
                long_units=long_units,
                long_avg_price=long_avg.quantize(inst.tick_size) if long_avg is not None else None,
                short_units=short_units,
                short_avg_price=short_avg.quantize(inst.tick_size) if short_avg is not None else None,
                net_units=net_units,
                unrealised_pl_home=unrealised_home,
                realised_pl_home=self._realised_by_instrument[inst_name],
                financing_home=self._financing_by_instrument[inst_name],
                margin_used_home=margin_used,
                gross_notional_home=gross_home,
                net_notional_home=net_home,
            )

        currency_exposures_rounded = {
            ccy: round_money(amt) for ccy, amt in sorted(currency_exposures.items()) if amt != 0
        }
        currency_exposures_home: dict[str, Decimal] = {}
        for ccy, amt in currency_exposures_rounded.items():
            home_amt, _ = converter.convert(amt, ccy, self.home_currency, mode="mid")
            currency_exposures_home[ccy] = home_amt

        nav = round_money(self.balance + total_unrealised)
        margin_available = round_money(nav - total_margin_used)
        if nav > 0:
            margin_util_pct = ((total_margin_used / nav) * Decimal("100")).quantize(PCT_QUANT)
            # OANDA marginCloseoutPercent = (marginUsed / 2) / marginCloseoutNAV; we track
            # marginUsed / NAV as a clear percentage against the 50% FCA retail closeout rule.
            margin_closeout_pct = ((total_margin_used / nav) * Decimal("100")).quantize(PCT_QUANT)
        else:
            margin_util_pct = Decimal("100.00") if total_margin_used > 0 else Decimal("0.00")
            margin_closeout_pct = margin_util_pct

        margin_warning = margin_util_pct >= self.risk_limits.margin_closeout_warning_pct

        return ExposureReport(
            as_of=as_of,
            home_currency=self.home_currency,
            account_mode=self.account_mode,
            balance=self.balance,
            nav=nav,
            margin_used=total_margin_used,
            margin_available=margin_available,
            margin_utilization_pct=margin_util_pct,
            margin_closeout_pct=margin_closeout_pct,
            margin_warning_triggered=margin_warning,
            total_gross_exposure_home=total_gross_home,
            total_net_exposure_home=total_net_home,
            by_instrument=by_instrument,
            currency_exposures=currency_exposures_rounded,
            currency_exposures_home=currency_exposures_home,
        )

    def compute_pnl_attribution(
        self,
        *,
        as_of: datetime,
        quotes: Mapping[str, PriceQuote],
    ) -> PnLAttribution:
        exposure = self.compute_exposure(as_of=as_of, quotes=quotes)
        unrealised = round_money(
            sum((pos.unrealised_pl_home for pos in exposure.by_instrument.values()), Decimal("0"))
        )
        commission_cost = abs(self.commission_total)
        net_total = round_money(
            self.realised_trade_pnl + unrealised + self.financing_pnl - commission_cost
        )
        by_inst: dict[str, dict[str, Decimal]] = {}
        for inst_name, pos in exposure.by_instrument.items():
            comm = abs(self._commission_by_instrument[inst_name])
            by_inst[inst_name] = {
                "realised_trade_pnl": pos.realised_pl_home,
                "unrealised_pnl": pos.unrealised_pl_home,
                "financing_pnl": pos.financing_home,
                "commission": comm,
                "net_pnl": round_money(
                    pos.realised_pl_home + pos.unrealised_pl_home + pos.financing_home - comm
                ),
            }
        return PnLAttribution(
            as_of=as_of,
            home_currency=self.home_currency,
            realised_trade_pnl=self.realised_trade_pnl,
            unrealised_pnl=unrealised,
            financing_pnl=self.financing_pnl,
            commission=commission_cost,
            net_total_pnl=net_total,
            by_instrument=by_inst,
        )

    def _simulate_hypothetical_trades(
        self,
        existing: list[Trade],
        instrument: str,
        units: Decimal,
        exec_price: Decimal,
        as_of: datetime,
    ) -> list[Trade]:
        cloned = [
            Trade(
                trade_id=t.trade_id,
                instrument=t.instrument,
                units=t.units,
                open_price=t.open_price,
                open_time=t.open_time,
                financing=t.financing,
                realised_pl=t.realised_pl,
                client_order_id=t.client_order_id,
            )
            for t in existing
        ]
        if self.account_mode == AccountMode.HEDGING:
            cloned.append(
                Trade(
                    trade_id="hypothetical",
                    instrument=instrument,
                    units=units,
                    open_price=exec_price,
                    open_time=as_of,
                )
            )
            return cloned

        remaining = units
        result: list[Trade] = []
        for t in cloned:
            if t.instrument == instrument and remaining != 0 and (
                (t.units > 0 and remaining < 0) or (t.units < 0 and remaining > 0)
            ):
                close_abs = min(abs(t.units), abs(remaining))
                if t.units > 0:
                    t.units -= close_abs
                    remaining += close_abs
                else:
                    t.units += close_abs
                    remaining -= close_abs
            if t.units != 0:
                result.append(t)
        if remaining != 0:
            result.append(
                Trade(
                    trade_id="hypothetical",
                    instrument=instrument,
                    units=remaining,
                    open_price=exec_price,
                    open_time=as_of,
                )
            )
        return result
