"""Core GBP-base multi-currency portfolio accounting, valuation, and P&L attribution engine."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from portfolio_engine.config import EngineConfig
from portfolio_engine.errors import ValidationError
from portfolio_engine.fx import FxRateGraph, ResolvedFxRate
from portfolio_engine.ledger import DoubleEntryLedger
from portfolio_engine.lots import LotAccountingBook, PositionLot
from portfolio_engine.market_data import MarketPriceStore, PriceQuote
from portfolio_engine.models import (
    DepositEvent,
    DividendEvent,
    FeeEvent,
    FxConversionEvent,
    Instrument,
    JournalEntry,
    LedgerEvent,
    Posting,
    StockSplitEvent,
    TradeEvent,
    TradeSide,
    WithdrawalEvent,
    capital_account,
    cash_account,
    dividend_income_account,
    dividend_receivable_account,
    fee_expense_account,
    fx_bridge_account,
    position_cost_account,
    realised_pnl_account,
    trade_payable_account,
    trade_receivable_account,
    withholding_tax_account,
)
from portfolio_engine.money import (
    ZERO,
    canonical_sha256,
    format_utc,
    parse_utc_timestamp,
    quantize_money,
)


@dataclass(frozen=True)
class PositionValuation:
    """As-of mark-to-market valuation for one open position in local and base currency."""

    instrument_id: str
    currency: str
    quantity: Decimal
    average_unit_cost: Decimal
    cost_basis_local: Decimal
    market_price: Decimal
    price_as_of: datetime
    price_source: str
    market_value_local: Decimal
    unrealised_pnl_local: Decimal
    fx_rate_to_base: Decimal
    market_value_base: Decimal
    cost_basis_at_spot_base: Decimal
    unrealised_pnl_at_spot_base: Decimal
    open_lot_count: int

    def to_dict(self) -> Dict[str, Any]:
        return {
            "instrument_id": self.instrument_id,
            "currency": self.currency,
            "quantity": str(self.quantity),
            "average_unit_cost": str(self.average_unit_cost),
            "cost_basis_local": str(self.cost_basis_local),
            "market_price": str(self.market_price),
            "price_as_of": format_utc(self.price_as_of),
            "price_source": self.price_source,
            "market_value_local": str(self.market_value_local),
            "unrealised_pnl_local": str(self.unrealised_pnl_local),
            "fx_rate_to_base": str(self.fx_rate_to_base),
            "market_value_base": str(self.market_value_base),
            "cost_basis_at_spot_base": str(self.cost_basis_at_spot_base),
            "unrealised_pnl_at_spot_base": str(self.unrealised_pnl_at_spot_base),
            "open_lot_count": self.open_lot_count,
        }


@dataclass(frozen=True)
class CurrencyValuation:
    """As-of balance breakdown for a single currency bucket translated to base currency."""

    currency: str
    settled_cash_local: Decimal
    pending_settlement_local: Decimal
    trade_date_cash_local: Decimal
    positions_market_value_local: Decimal
    positions_cost_basis_local: Decimal
    unrealised_pnl_local: Decimal
    realised_pnl_local: Decimal
    dividend_income_local: Decimal
    fees_local: Decimal
    withholding_tax_local: Decimal
    net_assets_local: Decimal
    fx_rate_to_base: Decimal
    trade_date_cash_base: Decimal
    positions_market_value_base: Decimal
    net_assets_base: Decimal

    def to_dict(self) -> Dict[str, Any]:
        return {
            "currency": self.currency,
            "settled_cash_local": str(self.settled_cash_local),
            "pending_settlement_local": str(self.pending_settlement_local),
            "trade_date_cash_local": str(self.trade_date_cash_local),
            "positions_market_value_local": str(self.positions_market_value_local),
            "positions_cost_basis_local": str(self.positions_cost_basis_local),
            "unrealised_pnl_local": str(self.unrealised_pnl_local),
            "realised_pnl_local": str(self.realised_pnl_local),
            "dividend_income_local": str(self.dividend_income_local),
            "fees_local": str(self.fees_local),
            "withholding_tax_local": str(self.withholding_tax_local),
            "net_assets_local": str(self.net_assets_local),
            "fx_rate_to_base": str(self.fx_rate_to_base),
            "trade_date_cash_base": str(self.trade_date_cash_base),
            "positions_market_value_base": str(self.positions_market_value_base),
            "net_assets_base": str(self.net_assets_base),
        }


@dataclass(frozen=True)
class NavSnapshot:
    """Immutable GBP-base portfolio valuation snapshot with full FX and price provenance."""

    portfolio_id: str
    config_version: str
    cost_basis_method: str
    base_currency: str
    as_of: datetime
    correlation_id: str
    event_count: int
    total_cash_base: Decimal
    total_positions_base: Decimal
    nav_base: Decimal
    nav_base_exact: Decimal
    currencies: Mapping[str, CurrencyValuation]
    positions: Tuple[PositionValuation, ...]
    fx_rates: Mapping[str, ResolvedFxRate]
    state_digest: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "portfolio_id": self.portfolio_id,
            "config_version": self.config_version,
            "cost_basis_method": self.cost_basis_method,
            "base_currency": self.base_currency,
            "as_of": format_utc(self.as_of),
            "correlation_id": self.correlation_id,
            "event_count": self.event_count,
            "total_cash_base": str(self.total_cash_base),
            "total_positions_base": str(self.total_positions_base),
            "nav_base": str(self.nav_base),
            "currencies": {k: v.to_dict() for k, v in sorted(self.currencies.items())},
            "positions": [p.to_dict() for p in self.positions],
            "fx_rates": {k: v.to_dict() for k, v in sorted(self.fx_rates.items())},
            "state_digest": self.state_digest,
        }


@dataclass(frozen=True)
class CurrencyAttribution:
    """Per-currency decomposition of base-currency NAV change into local return vs FX effects."""

    currency: str
    opening_net_assets_base: Decimal
    closing_net_assets_base: Decimal
    nav_change_base: Decimal
    external_flows_base: Decimal
    local_realised_pnl_base: Decimal
    local_unrealised_pnl_base: Decimal
    local_dividend_income_base: Decimal
    local_fees_base: Decimal
    local_withholding_tax_base: Decimal
    total_local_return_base: Decimal
    fx_opening_position_translation_base: Decimal
    fx_opening_cash_translation_base: Decimal
    fx_flow_translation_base: Decimal
    fx_return_interaction_base: Decimal
    total_fx_translation_base: Decimal

    def to_dict(self) -> Dict[str, str]:
        return {
            "currency": self.currency,
            "opening_net_assets_base": str(self.opening_net_assets_base),
            "closing_net_assets_base": str(self.closing_net_assets_base),
            "nav_change_base": str(self.nav_change_base),
            "external_flows_base": str(self.external_flows_base),
            "local_realised_pnl_base": str(self.local_realised_pnl_base),
            "local_unrealised_pnl_base": str(self.local_unrealised_pnl_base),
            "local_dividend_income_base": str(self.local_dividend_income_base),
            "local_fees_base": str(self.local_fees_base),
            "local_withholding_tax_base": str(self.local_withholding_tax_base),
            "total_local_return_base": str(self.total_local_return_base),
            "fx_opening_position_translation_base": str(self.fx_opening_position_translation_base),
            "fx_opening_cash_translation_base": str(self.fx_opening_cash_translation_base),
            "fx_flow_translation_base": str(self.fx_flow_translation_base),
            "fx_return_interaction_base": str(self.fx_return_interaction_base),
            "total_fx_translation_base": str(self.total_fx_translation_base),
        }


@dataclass(frozen=True)
class AttributionReport:
    """Exact additive P&L attribution bridging opening NAV to closing NAV in base currency."""

    portfolio_id: str
    config_version: str
    base_currency: str
    start_as_of: Optional[datetime]
    end_as_of: datetime
    convention: str
    opening_nav_base: Decimal
    closing_nav_base: Decimal
    nav_change_base: Decimal
    external_flows_base: Decimal
    local_realised_pnl_base: Decimal
    local_unrealised_pnl_base: Decimal
    local_dividend_income_base: Decimal
    local_fees_base: Decimal
    local_withholding_tax_base: Decimal
    total_local_return_base: Decimal
    fx_opening_position_translation_base: Decimal
    fx_opening_cash_translation_base: Decimal
    fx_flow_translation_base: Decimal
    fx_conversion_spread_base: Decimal
    fx_return_interaction_base: Decimal
    total_fx_effect_base: Decimal
    explained_change_base: Decimal
    residual_base: Decimal
    within_tolerance: bool
    by_currency: Mapping[str, CurrencyAttribution]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "portfolio_id": self.portfolio_id,
            "config_version": self.config_version,
            "base_currency": self.base_currency,
            "start_as_of": format_utc(self.start_as_of) if self.start_as_of else None,
            "end_as_of": format_utc(self.end_as_of),
            "convention": self.convention,
            "opening_nav_base": str(self.opening_nav_base),
            "closing_nav_base": str(self.closing_nav_base),
            "nav_change_base": str(self.nav_change_base),
            "external_flows_base": str(self.external_flows_base),
            "local_realised_pnl_base": str(self.local_realised_pnl_base),
            "local_unrealised_pnl_base": str(self.local_unrealised_pnl_base),
            "local_dividend_income_base": str(self.local_dividend_income_base),
            "local_fees_base": str(self.local_fees_base),
            "local_withholding_tax_base": str(self.local_withholding_tax_base),
            "total_local_return_base": str(self.total_local_return_base),
            "fx_opening_position_translation_base": str(self.fx_opening_position_translation_base),
            "fx_opening_cash_translation_base": str(self.fx_opening_cash_translation_base),
            "fx_flow_translation_base": str(self.fx_flow_translation_base),
            "fx_conversion_spread_base": str(self.fx_conversion_spread_base),
            "fx_return_interaction_base": str(self.fx_return_interaction_base),
            "total_fx_effect_base": str(self.total_fx_effect_base),
            "explained_change_base": str(self.explained_change_base),
            "residual_base": str(self.residual_base),
            "within_tolerance": self.within_tolerance,
            "by_currency": {k: v.to_dict() for k, v in sorted(self.by_currency.items())},
        }


class PortfolioEngine:
    """Deterministic multi-currency portfolio engine separating domain logic from transport."""

    ATTRIBUTION_CONVENTION = (
        "Additive Opening-Rate Local Return + Event-Dated Flow/FX Translation + "
        "FX Conversion Execution Spread + FX-Return Interaction (exact base-currency bridge)"
    )

    def __init__(
        self,
        config: Optional[EngineConfig] = None,
        fx_graph: Optional[FxRateGraph] = None,
        price_store: Optional[MarketPriceStore] = None,
        instruments: Iterable[Instrument] = (),
    ) -> None:
        self.config = config or EngineConfig()
        self.fx_graph = fx_graph or FxRateGraph(
            max_staleness_hours=self.config.max_fx_staleness_hours,
            internal_scale=self.config.internal_scale,
        )
        self.price_store = price_store or MarketPriceStore(
            max_staleness_hours=self.config.max_price_staleness_hours
        )
        self.instruments: Dict[str, Instrument] = {}
        for inst in instruments:
            self.register_instrument(inst)

        self.ledger = DoubleEntryLedger()
        self.lots = LotAccountingBook(self.config)
        self._events: List[LedgerEvent] = []
        self._audit_records: List[Dict[str, Any]] = []

    def register_instrument(self, instrument: Instrument) -> None:
        self.instruments[instrument.instrument_id] = instrument

    @property
    def events(self) -> Tuple[LedgerEvent, ...]:
        return tuple(self._events)

    @property
    def audit_records(self) -> Tuple[Dict[str, Any], ...]:
        return tuple(self._audit_records)

    def apply_event(self, event: LedgerEvent) -> Tuple[JournalEntry, ...]:
        """Idempotently apply an immutable ledger event to the portfolio state."""
        fp = event.fingerprint()
        if self.ledger.check_idempotency(event.event_id, fp):
            existing_entries = self.ledger.record_event_entries(event.event_id, fp, ())
            self._audit_records.append(
                {
                    "record_type": "EVENT_REPLAY_IDEMPOTENT",
                    "event_id": event.event_id,
                    "correlation_id": event.correlation_id,
                    "timestamp": format_utc(event.timestamp),
                    "config_version": self.config.config_version,
                    "entry_ids": [e.entry_id for e in existing_entries],
                }
            )
            return existing_entries

        entries = self._process_event_into(event, self.ledger, self.lots)
        self._events.append(event)
        self._audit_records.append(
            {
                "record_type": "EVENT_APPLIED",
                "event_id": event.event_id,
                "event_type": event.to_dict()["event_type"],
                "correlation_id": event.correlation_id,
                "source": event.source,
                "revision": event.revision,
                "timestamp": format_utc(event.timestamp),
                "config_version": self.config.config_version,
                "fingerprint": fp,
                "entry_ids": [e.entry_id for e in entries],
            }
        )
        return entries

    def apply_events(self, events: Sequence[LedgerEvent]) -> List[JournalEntry]:
        """Apply events in deterministic chronological order (timestamp, original index)."""
        indexed = list(enumerate(events))
        indexed.sort(key=lambda pair: (pair[1].timestamp, pair[0]))
        all_entries: List[JournalEntry] = []
        for _, evt in indexed:
            all_entries.extend(self.apply_event(evt))
        return all_entries

    def _quantize(self, amount: Decimal, currency: str) -> Decimal:
        return quantize_money(
            amount, currency, self.config.currency_scales, self.config.decimal_rounding
        )

    def _process_event_into(
        self,
        event: LedgerEvent,
        ledger: DoubleEntryLedger,
        lots: LotAccountingBook,
    ) -> Tuple[JournalEntry, ...]:
        fp = event.fingerprint()
        entries: List[JournalEntry] = []

        if isinstance(event, DepositEvent):
            amt = self._quantize(event.amount, event.currency)
            entries.append(
                JournalEntry(
                    entry_id=f"JE-{event.event_id}-01",
                    event_id=event.event_id,
                    correlation_id=event.correlation_id,
                    timestamp=event.timestamp,
                    description=event.description or f"Deposit {amt} {event.currency}",
                    config_version=self.config.config_version,
                    postings=(
                        Posting(cash_account(event.currency), event.currency, debit=amt, memo="Cash deposit"),
                        Posting(capital_account(event.currency), event.currency, credit=amt, memo="Capital contribution"),
                    ),
                )
            )

        elif isinstance(event, WithdrawalEvent):
            amt = self._quantize(event.amount, event.currency)
            entries.append(
                JournalEntry(
                    entry_id=f"JE-{event.event_id}-01",
                    event_id=event.event_id,
                    correlation_id=event.correlation_id,
                    timestamp=event.timestamp,
                    description=event.description or f"Withdrawal {amt} {event.currency}",
                    config_version=self.config.config_version,
                    postings=(
                        Posting(capital_account(event.currency), event.currency, debit=amt, memo="Capital withdrawal"),
                        Posting(cash_account(event.currency), event.currency, credit=amt, memo="Cash withdrawal"),
                    ),
                )
            )

        elif isinstance(event, FeeEvent):
            amt = self._quantize(event.amount, event.currency)
            entries.append(
                JournalEntry(
                    entry_id=f"JE-{event.event_id}-01",
                    event_id=event.event_id,
                    correlation_id=event.correlation_id,
                    timestamp=event.timestamp,
                    description=event.description or f"Fee {amt} {event.currency}",
                    config_version=self.config.config_version,
                    postings=(
                        Posting(fee_expense_account(event.currency), event.currency, debit=amt, memo="Fee expense"),
                        Posting(cash_account(event.currency), event.currency, credit=amt, memo="Fee payment"),
                    ),
                )
            )

        elif isinstance(event, FxConversionEvent):
            sell_amt = self._quantize(event.sell_amount, event.sell_currency)
            buy_amt = self._quantize(event.buy_amount, event.buy_currency)
            postings: List[Posting] = [
                Posting(
                    fx_bridge_account(event.sell_currency),
                    event.sell_currency,
                    debit=sell_amt,
                    memo=f"FX sell {event.sell_currency}->{event.buy_currency}",
                ),
                Posting(
                    cash_account(event.sell_currency),
                    event.sell_currency,
                    credit=sell_amt,
                    memo=f"FX cash outflow {event.sell_currency}",
                ),
                Posting(
                    cash_account(event.buy_currency),
                    event.buy_currency,
                    debit=buy_amt,
                    memo=f"FX cash inflow {event.buy_currency}",
                ),
                Posting(
                    fx_bridge_account(event.buy_currency),
                    event.buy_currency,
                    credit=buy_amt,
                    memo=f"FX buy {event.sell_currency}->{event.buy_currency}",
                ),
            ]
            if event.fee_amount > ZERO:
                fee_ccy = event.fee_currency or event.sell_currency
                fee_amt = self._quantize(event.fee_amount, fee_ccy)
                if fee_amt > ZERO:
                    postings.append(
                        Posting(fee_expense_account(fee_ccy), fee_ccy, debit=fee_amt, memo="FX conversion fee")
                    )
                    postings.append(
                        Posting(cash_account(fee_ccy), fee_ccy, credit=fee_amt, memo="FX fee cash payment")
                    )
            entries.append(
                JournalEntry(
                    entry_id=f"JE-{event.event_id}-01",
                    event_id=event.event_id,
                    correlation_id=event.correlation_id,
                    timestamp=event.timestamp,
                    description=event.description
                    or f"FX {sell_amt} {event.sell_currency} -> {buy_amt} {event.buy_currency}",
                    config_version=self.config.config_version,
                    postings=tuple(postings),
                )
            )

        elif isinstance(event, DividendEvent):
            gross = self._quantize(event.gross_amount, event.currency)
            wht = self._quantize(event.withholding_tax, event.currency)
            net = gross - wht
            pay_dt = event.pay_date or event.timestamp
            immediate = pay_dt <= event.timestamp
            debit_acct = cash_account(event.currency) if immediate else dividend_receivable_account(event.currency)

            postings = []
            if net > ZERO:
                postings.append(
                    Posting(debit_acct, event.currency, debit=net, memo=f"Net dividend {event.instrument_id}")
                )
            if wht > ZERO:
                postings.append(
                    Posting(
                        withholding_tax_account(event.currency),
                        event.currency,
                        debit=wht,
                        memo=f"Dividend WHT {event.instrument_id}",
                    )
                )
            postings.append(
                Posting(
                    dividend_income_account(event.currency),
                    event.currency,
                    credit=gross,
                    memo=f"Gross dividend {event.instrument_id}",
                )
            )
            entries.append(
                JournalEntry(
                    entry_id=f"JE-{event.event_id}-01",
                    event_id=event.event_id,
                    correlation_id=event.correlation_id,
                    timestamp=event.timestamp,
                    description=event.description or f"Dividend {event.instrument_id}",
                    config_version=self.config.config_version,
                    postings=tuple(postings),
                )
            )
            if not immediate and net > ZERO:
                entries.append(
                    JournalEntry(
                        entry_id=f"JE-{event.event_id}-02-SETTLE",
                        event_id=event.event_id,
                        correlation_id=event.correlation_id,
                        timestamp=pay_dt,
                        description=f"Dividend cash settlement {event.instrument_id}",
                        config_version=self.config.config_version,
                        is_settlement_entry=True,
                        postings=(
                            Posting(cash_account(event.currency), event.currency, debit=net, memo="Dividend paid"),
                            Posting(
                                dividend_receivable_account(event.currency),
                                event.currency,
                                credit=net,
                                memo="Clear dividend receivable",
                            ),
                        ),
                    )
                )

        elif isinstance(event, TradeEvent):
            if event.instrument_id in self.instruments:
                inst = self.instruments[event.instrument_id]
                if inst.quote_currency != event.currency:
                    raise ValidationError(
                        f"Trade currency {event.currency} does not match {inst.instrument_id} "
                        f"quote currency {inst.quote_currency}"
                    )

            ccy = event.currency
            gross = self._quantize(event.quantity * event.price, ccy)
            fee = self._quantize(event.fee_amount, ccy)
            settle_dt = event.settlement_date or event.timestamp
            immediate = settle_dt <= event.timestamp

            if event.side == TradeSide.BUY:
                cost_basis = gross + fee if self.config.capitalize_trade_fees else gross
                total_outflow = gross + fee
                lots.buy(
                    event_id=event.event_id,
                    timestamp=event.timestamp,
                    instrument_id=event.instrument_id,
                    currency=ccy,
                    quantity=event.quantity,
                    total_cost=cost_basis,
                )
                credit_acct = cash_account(ccy) if immediate else trade_payable_account(ccy)
                postings = [
                    Posting(
                        position_cost_account(event.instrument_id, ccy),
                        ccy,
                        debit=cost_basis,
                        memo=f"Buy {event.quantity} {event.instrument_id} @ {event.price}",
                    )
                ]
                if fee > ZERO and not self.config.capitalize_trade_fees:
                    postings.append(
                        Posting(fee_expense_account(ccy), ccy, debit=fee, memo=f"Trade fee {event.instrument_id}")
                    )
                postings.append(
                    Posting(credit_acct, ccy, credit=total_outflow, memo=f"Buy cash/payable {event.instrument_id}")
                )
                entries.append(
                    JournalEntry(
                        entry_id=f"JE-{event.event_id}-01",
                        event_id=event.event_id,
                        correlation_id=event.correlation_id,
                        timestamp=event.timestamp,
                        description=event.description or f"BUY {event.quantity} {event.instrument_id}",
                        config_version=self.config.config_version,
                        postings=tuple(postings),
                    )
                )
                if not immediate:
                    entries.append(
                        JournalEntry(
                            entry_id=f"JE-{event.event_id}-02-SETTLE",
                            event_id=event.event_id,
                            correlation_id=event.correlation_id,
                            timestamp=settle_dt,
                            description=f"Trade settlement BUY {event.instrument_id}",
                            config_version=self.config.config_version,
                            is_settlement_entry=True,
                            postings=(
                                Posting(
                                    trade_payable_account(ccy),
                                    ccy,
                                    debit=total_outflow,
                                    memo="Clear trade payable",
                                ),
                                Posting(
                                    cash_account(ccy),
                                    ccy,
                                    credit=total_outflow,
                                    memo="Settle buy cash outflow",
                                ),
                            ),
                        )
                    )

            else:  # SELL
                cost_consumed, realised_pnl, _ = lots.sell(
                    event_id=event.event_id,
                    timestamp=event.timestamp,
                    instrument_id=event.instrument_id,
                    currency=ccy,
                    quantity=event.quantity,
                    gross_proceeds=gross,
                )
                net_proceeds = gross - fee
                debit_acct = cash_account(ccy) if immediate else trade_receivable_account(ccy)
                postings = []
                if net_proceeds > ZERO:
                    postings.append(
                        Posting(
                            debit_acct,
                            ccy,
                            debit=net_proceeds,
                            memo=f"Sell net proceeds {event.instrument_id}",
                        )
                    )
                elif net_proceeds < ZERO:
                    # Edge case where fee exceeds gross proceeds
                    postings.append(
                        Posting(
                            cash_account(ccy) if immediate else trade_payable_account(ccy),
                            ccy,
                            credit=abs(net_proceeds),
                            memo=f"Sell net fee outflow {event.instrument_id}",
                        )
                    )
                if fee > ZERO:
                    postings.append(
                        Posting(fee_expense_account(ccy), ccy, debit=fee, memo=f"Sell fee {event.instrument_id}")
                    )
                if cost_consumed > ZERO:
                    postings.append(
                        Posting(
                            position_cost_account(event.instrument_id, ccy),
                            ccy,
                            credit=cost_consumed,
                            memo=f"Dispose cost basis {event.instrument_id}",
                        )
                    )
                if realised_pnl > ZERO:
                    postings.append(
                        Posting(
                            realised_pnl_account(ccy),
                            ccy,
                            credit=realised_pnl,
                            memo=f"Realised gain {event.instrument_id}",
                        )
                    )
                elif realised_pnl < ZERO:
                    postings.append(
                        Posting(
                            realised_pnl_account(ccy),
                            ccy,
                            debit=abs(realised_pnl),
                            memo=f"Realised loss {event.instrument_id}",
                        )
                    )

                entries.append(
                    JournalEntry(
                        entry_id=f"JE-{event.event_id}-01",
                        event_id=event.event_id,
                        correlation_id=event.correlation_id,
                        timestamp=event.timestamp,
                        description=event.description or f"SELL {event.quantity} {event.instrument_id}",
                        config_version=self.config.config_version,
                        postings=tuple(postings),
                    )
                )
                if not immediate and net_proceeds > ZERO:
                    entries.append(
                        JournalEntry(
                            entry_id=f"JE-{event.event_id}-02-SETTLE",
                            event_id=event.event_id,
                            correlation_id=event.correlation_id,
                            timestamp=settle_dt,
                            description=f"Trade settlement SELL {event.instrument_id}",
                            config_version=self.config.config_version,
                            is_settlement_entry=True,
                            postings=(
                                Posting(
                                    cash_account(ccy),
                                    ccy,
                                    debit=net_proceeds,
                                    memo="Settle sell cash inflow",
                                ),
                                Posting(
                                    trade_receivable_account(ccy),
                                    ccy,
                                    credit=net_proceeds,
                                    memo="Clear trade receivable",
                                ),
                            ),
                        )
                    )

        elif isinstance(event, StockSplitEvent):
            inst_ccy, _, _ = lots.apply_stock_split(
                instrument_id=event.instrument_id,
                numerator=event.numerator,
                denominator=event.denominator,
            )
            if event.cash_in_lieu > ZERO:
                cil_ccy = event.currency or inst_ccy
                if not cil_ccy:
                    raise ValidationError("StockSplit cash_in_lieu requires a currency")
                cil_amt = self._quantize(event.cash_in_lieu, cil_ccy)
                entries.append(
                    JournalEntry(
                        entry_id=f"JE-{event.event_id}-01",
                        event_id=event.event_id,
                        correlation_id=event.correlation_id,
                        timestamp=event.timestamp,
                        description=event.description
                        or f"Stock split cash-in-lieu {event.instrument_id}",
                        config_version=self.config.config_version,
                        postings=(
                            Posting(cash_account(cil_ccy), cil_ccy, debit=cil_amt, memo="Split cash-in-lieu"),
                            Posting(realised_pnl_account(cil_ccy), cil_ccy, credit=cil_amt, memo="Split fractional gain"),
                        ),
                    )
                )

        else:
            raise ValidationError(f"Unsupported event instance: {type(event).__name__}")

        return ledger.record_event_entries(event.event_id, fp, entries)

    def project_as_of(self, as_of: datetime) -> Tuple[DoubleEntryLedger, LotAccountingBook, int]:
        """Deterministically reconstruct exact ledger and lot state as of any UTC timestamp."""
        cutoff = parse_utc_timestamp(as_of, "as_of")
        proj_ledger = DoubleEntryLedger()
        proj_lots = LotAccountingBook(self.config)
        eligible = [e for e in self._events if e.timestamp <= cutoff]
        for evt in eligible:
            self._process_event_into(evt, proj_ledger, proj_lots)
        return proj_ledger, proj_lots, len(eligible)

    def state_digest(self, as_of: Optional[datetime] = None) -> str:
        """Compute a deterministic SHA-256 hash of trial balance and open lots."""
        if as_of is None:
            ledger = self.ledger
            lots = self.lots
            tb = ledger.trial_balance()
        else:
            ledger, lots, _ = self.project_as_of(as_of)
            tb = ledger.trial_balance(as_of)
        payload = {
            "portfolio_id": self.config.portfolio_id,
            "config_version": self.config.config_version,
            "trial_balance": [
                {
                    "account": line.account,
                    "currency": line.currency,
                    "debits": str(line.total_debits),
                    "credits": str(line.total_credits),
                }
                for line in tb
            ],
            "open_lots": [lot.to_dict() for lot in lots.open_lots()],
        }
        return canonical_sha256(payload)

    def value_portfolio(
        self,
        as_of: datetime,
        correlation_id: str = "",
    ) -> NavSnapshot:
        """Compute a GBP-base NAV snapshot using strict as-of FX rates and market prices."""
        cutoff = parse_utc_timestamp(as_of, "as_of")
        base_ccy = self.config.base_currency
        corr = correlation_id or f"VAL-{format_utc(cutoff)}"

        proj_ledger, proj_lots, evt_count = self.project_as_of(cutoff)
        summary_by_ccy = proj_ledger.summary_accounts_by_currency(cutoff)
        open_positions = proj_lots.open_positions()

        active_currencies = set(summary_by_ccy.keys())
        for pos in open_positions.values():
            active_currencies.add(pos.currency)
        if not active_currencies:
            active_currencies.add(base_ccy)

        # Resolve as-of FX rates for every active currency (fail-closed: raises MissingFxRateError/StaleFxRateError)
        resolved_fx: Dict[str, ResolvedFxRate] = {}
        for ccy in sorted(active_currencies):
            resolved_fx[ccy] = self.fx_graph.get_rate(
                from_ccy=ccy,
                to_ccy=base_ccy,
                as_of=cutoff,
                max_staleness_hours=self.config.max_fx_staleness_hours,
            )

        # Value every open position using strict as-of market prices
        pos_valuations: List[PositionValuation] = []
        pos_mv_by_ccy: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        pos_cost_by_ccy: Dict[str, Decimal] = defaultdict(lambda: ZERO)

        for sym, pos in sorted(open_positions.items()):
            quote: PriceQuote = self.price_store.get_price(
                instrument_id=sym,
                expected_currency=pos.currency,
                as_of=cutoff,
                max_staleness_hours=self.config.max_price_staleness_hours,
            )
            mv_local = self._quantize(pos.quantity * quote.price, pos.currency)
            unreal_local = mv_local - pos.total_cost
            fx_rate = resolved_fx[pos.currency].rate
            mv_base = self._quantize(mv_local * fx_rate, base_ccy)
            cost_base = self._quantize(pos.total_cost * fx_rate, base_ccy)
            unreal_base = self._quantize(unreal_local * fx_rate, base_ccy)

            pos_mv_by_ccy[pos.currency] += mv_local
            pos_cost_by_ccy[pos.currency] += pos.total_cost

            pos_valuations.append(
                PositionValuation(
                    instrument_id=sym,
                    currency=pos.currency,
                    quantity=pos.quantity,
                    average_unit_cost=pos.average_unit_cost,
                    cost_basis_local=pos.total_cost,
                    market_price=quote.price,
                    price_as_of=quote.as_of,
                    price_source=quote.source,
                    market_value_local=mv_local,
                    unrealised_pnl_local=unreal_local,
                    fx_rate_to_base=fx_rate,
                    market_value_base=mv_base,
                    cost_basis_at_spot_base=cost_base,
                    unrealised_pnl_at_spot_base=unreal_base,
                    open_lot_count=pos.open_lot_count,
                )
            )

        # Aggregate per-currency buckets and total GBP NAV
        currency_vals: Dict[str, CurrencyValuation] = {}
        total_cash_base_exact = ZERO
        total_pos_base_exact = ZERO

        for ccy in sorted(active_currencies):
            acct = summary_by_ccy.get(
                ccy,
                {
                    "settled_cash": ZERO,
                    "pending_settlement": ZERO,
                    "trade_date_cash": ZERO,
                    "position_cost": ZERO,
                    "realised_pnl": ZERO,
                    "dividend_income": ZERO,
                    "fees": ZERO,
                    "withholding_tax": ZERO,
                },
            )
            fx_rate = resolved_fx[ccy].rate
            td_cash = acct["trade_date_cash"]
            mv_local = pos_mv_by_ccy[ccy]
            cost_local = pos_cost_by_ccy[ccy]
            unreal_local = mv_local - cost_local
            net_local = td_cash + mv_local

            cash_base_exact = td_cash * fx_rate
            pos_base_exact = mv_local * fx_rate
            total_cash_base_exact += cash_base_exact
            total_pos_base_exact += pos_base_exact

            currency_vals[ccy] = CurrencyValuation(
                currency=ccy,
                settled_cash_local=acct["settled_cash"],
                pending_settlement_local=acct["pending_settlement"],
                trade_date_cash_local=td_cash,
                positions_market_value_local=mv_local,
                positions_cost_basis_local=cost_local,
                unrealised_pnl_local=unreal_local,
                realised_pnl_local=acct["realised_pnl"],
                dividend_income_local=acct["dividend_income"],
                fees_local=acct["fees"],
                withholding_tax_local=acct["withholding_tax"],
                net_assets_local=net_local,
                fx_rate_to_base=fx_rate,
                trade_date_cash_base=self._quantize(cash_base_exact, base_ccy),
                positions_market_value_base=self._quantize(pos_base_exact, base_ccy),
                net_assets_base=self._quantize(net_local * fx_rate, base_ccy),
            )

        nav_exact = total_cash_base_exact + total_pos_base_exact
        snapshot = NavSnapshot(
            portfolio_id=self.config.portfolio_id,
            config_version=self.config.config_version,
            cost_basis_method=self.config.cost_basis_method,
            base_currency=base_ccy,
            as_of=cutoff,
            correlation_id=corr,
            event_count=evt_count,
            total_cash_base=self._quantize(total_cash_base_exact, base_ccy),
            total_positions_base=self._quantize(total_pos_base_exact, base_ccy),
            nav_base=self._quantize(nav_exact, base_ccy),
            nav_base_exact=nav_exact,
            currencies=currency_vals,
            positions=tuple(pos_valuations),
            fx_rates=resolved_fx,
            state_digest=self.state_digest(cutoff),
        )
        self._audit_records.append(
            {
                "record_type": "NAV_SNAPSHOT",
                "as_of": format_utc(cutoff),
                "correlation_id": corr,
                "config_version": self.config.config_version,
                "nav_base": str(snapshot.nav_base),
                "state_digest": snapshot.state_digest,
            }
        )
        return snapshot

    def attribute_pnl(
        self,
        start_as_of: Optional[datetime],
        end_as_of: datetime,
    ) -> AttributionReport:
        """Decompose NAV change between start_as_of and end_as_of into local return vs FX effects."""
        end_dt = parse_utc_timestamp(end_as_of, "end_as_of")
        start_dt = parse_utc_timestamp(start_as_of, "start_as_of") if start_as_of is not None else None
        if start_dt is not None and end_dt < start_dt:
            raise ValidationError("end_as_of cannot precede start_as_of")

        base_ccy = self.config.base_currency
        snap0 = self.value_portfolio(start_dt) if start_dt is not None else None
        snap1 = self.value_portfolio(end_dt)

        all_ccys = sorted(
            set(snap1.currencies.keys()) | (set(snap0.currencies.keys()) if snap0 else set())
        )

        # Ensure we have end-of-period FX rate for every currency in the bridge
        end_fx: Dict[str, Decimal] = {}
        for ccy in all_ccys:
            if ccy in snap1.fx_rates:
                end_fx[ccy] = snap1.fx_rates[ccy].rate
            else:
                end_fx[ccy] = self.fx_graph.get_rate(ccy, base_ccy, end_dt).rate

        # Accumulate intra-period external flows and FX conversion legs at event-date as-of FX
        period_events = [
            e
            for e in self._events
            if (start_dt is None or e.timestamp > start_dt) and e.timestamp <= end_dt
        ]

        ext_flows_base_by_ccy: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        fx_flow_trans_by_ccy: Dict[str, Decimal] = defaultdict(lambda: ZERO)
        fx_conversion_spread_exact = ZERO

        for evt in period_events:
            if isinstance(evt, DepositEvent):
                amt = self._quantize(evt.amount, evt.currency)
                fx_evt = self.fx_graph.get_rate(evt.currency, base_ccy, evt.timestamp).rate
                ext_flows_base_by_ccy[evt.currency] += amt * fx_evt
                fx_flow_trans_by_ccy[evt.currency] += amt * (end_fx[evt.currency] - fx_evt)
            elif isinstance(evt, WithdrawalEvent):
                amt = -self._quantize(evt.amount, evt.currency)
                fx_evt = self.fx_graph.get_rate(evt.currency, base_ccy, evt.timestamp).rate
                ext_flows_base_by_ccy[evt.currency] += amt * fx_evt
                fx_flow_trans_by_ccy[evt.currency] += amt * (end_fx[evt.currency] - fx_evt)
            elif isinstance(evt, FxConversionEvent):
                sell_amt = self._quantize(evt.sell_amount, evt.sell_currency)
                buy_amt = self._quantize(evt.buy_amount, evt.buy_currency)
                fx_s_evt = self.fx_graph.get_rate(evt.sell_currency, base_ccy, evt.timestamp).rate
                fx_b_evt = self.fx_graph.get_rate(evt.buy_currency, base_ccy, evt.timestamp).rate
                fx_conversion_spread_exact += (buy_amt * fx_b_evt) - (sell_amt * fx_s_evt)
                fx_flow_trans_by_ccy[evt.sell_currency] += (-sell_amt) * (
                    end_fx[evt.sell_currency] - fx_s_evt
                )
                fx_flow_trans_by_ccy[evt.buy_currency] += buy_amt * (
                    end_fx[evt.buy_currency] - fx_b_evt
                )

        # Compute exact attribution per currency
        by_ccy_reports: Dict[str, CurrencyAttribution] = {}
        tot_ext_flows = ZERO
        tot_local_real = ZERO
        tot_local_unreal = ZERO
        tot_local_div = ZERO
        tot_local_fees = ZERO
        tot_local_wht = ZERO
        tot_fx_open_pos = ZERO
        tot_fx_open_cash = ZERO
        tot_fx_flow = ZERO
        tot_fx_inter = ZERO

        for ccy in all_ccys:
            c0 = snap0.currencies.get(ccy) if snap0 else None
            c1 = snap1.currencies.get(ccy)

            fx0 = snap0.fx_rates[ccy].rate if (snap0 and ccy in snap0.fx_rates) else None
            fx1 = end_fx[ccy]
            fx_ref = fx0 if fx0 is not None else fx1

            open_pos = c0.positions_market_value_local if c0 else ZERO
            open_cash = c0.trade_date_cash_local if c0 else ZERO
            open_net_base_exact = (open_pos + open_cash) * (fx0 if fx0 is not None else ZERO)

            close_pos = c1.positions_market_value_local if c1 else ZERO
            close_cash = c1.trade_date_cash_local if c1 else ZERO
            close_net_base_exact = (close_pos + close_cash) * fx1

            d_realised = (c1.realised_pnl_local if c1 else ZERO) - (c0.realised_pnl_local if c0 else ZERO)
            d_unrealised = (c1.unrealised_pnl_local if c1 else ZERO) - (c0.unrealised_pnl_local if c0 else ZERO)
            d_div = (c1.dividend_income_local if c1 else ZERO) - (c0.dividend_income_local if c0 else ZERO)
            d_fees = (c1.fees_local if c1 else ZERO) - (c0.fees_local if c0 else ZERO)
            d_wht = (c1.withholding_tax_local if c1 else ZERO) - (c0.withholding_tax_local if c0 else ZERO)

            d_local_return = d_realised + d_unrealised + d_div - d_fees - d_wht

            loc_real_b = d_realised * fx_ref
            loc_unreal_b = d_unrealised * fx_ref
            loc_div_b = d_div * fx_ref
            loc_fees_b = -d_fees * fx_ref
            loc_wht_b = -d_wht * fx_ref
            loc_total_b = loc_real_b + loc_unreal_b + loc_div_b + loc_fees_b + loc_wht_b

            fx_open_pos_b = open_pos * (fx1 - fx0) if fx0 is not None else ZERO
            fx_open_cash_b = open_cash * (fx1 - fx0) if fx0 is not None else ZERO
            fx_flow_b = fx_flow_trans_by_ccy[ccy]
            fx_inter_b = d_local_return * (fx1 - fx_ref)
            fx_total_b = fx_open_pos_b + fx_open_cash_b + fx_flow_b + fx_inter_b

            ext_flow_b = ext_flows_base_by_ccy[ccy]

            tot_ext_flows += ext_flow_b
            tot_local_real += loc_real_b
            tot_local_unreal += loc_unreal_b
            tot_local_div += loc_div_b
            tot_local_fees += loc_fees_b
            tot_local_wht += loc_wht_b
            tot_fx_open_pos += fx_open_pos_b
            tot_fx_open_cash += fx_open_cash_b
            tot_fx_flow += fx_flow_b
            tot_fx_inter += fx_inter_b

            by_ccy_reports[ccy] = CurrencyAttribution(
                currency=ccy,
                opening_net_assets_base=self._quantize(open_net_base_exact, base_ccy),
                closing_net_assets_base=self._quantize(close_net_base_exact, base_ccy),
                nav_change_base=self._quantize(close_net_base_exact - open_net_base_exact, base_ccy),
                external_flows_base=self._quantize(ext_flow_b, base_ccy),
                local_realised_pnl_base=self._quantize(loc_real_b, base_ccy),
                local_unrealised_pnl_base=self._quantize(loc_unreal_b, base_ccy),
                local_dividend_income_base=self._quantize(loc_div_b, base_ccy),
                local_fees_base=self._quantize(loc_fees_b, base_ccy),
                local_withholding_tax_base=self._quantize(loc_wht_b, base_ccy),
                total_local_return_base=self._quantize(loc_total_b, base_ccy),
                fx_opening_position_translation_base=self._quantize(fx_open_pos_b, base_ccy),
                fx_opening_cash_translation_base=self._quantize(fx_open_cash_b, base_ccy),
                fx_flow_translation_base=self._quantize(fx_flow_b, base_ccy),
                fx_return_interaction_base=self._quantize(fx_inter_b, base_ccy),
                total_fx_translation_base=self._quantize(fx_total_b, base_ccy),
            )

        open_nav_exact = snap0.nav_base_exact if snap0 else ZERO
        close_nav_exact = snap1.nav_base_exact
        nav_change_exact = close_nav_exact - open_nav_exact

        tot_local_exact = (
            tot_local_real + tot_local_unreal + tot_local_div + tot_local_fees + tot_local_wht
        )
        tot_fx_exact = (
            tot_fx_open_pos
            + tot_fx_open_cash
            + tot_fx_flow
            + fx_conversion_spread_exact
            + tot_fx_inter
        )
        explained_exact = tot_ext_flows + tot_local_exact + tot_fx_exact

        open_nav_q = self._quantize(open_nav_exact, base_ccy)
        close_nav_q = self._quantize(close_nav_exact, base_ccy)
        nav_change_q = close_nav_q - open_nav_q
        explained_q = self._quantize(explained_exact, base_ccy)
        residual_q = nav_change_q - explained_q
        within_tol = abs(residual_q) <= self.config.reconciliation_tolerance_gbp

        return AttributionReport(
            portfolio_id=self.config.portfolio_id,
            config_version=self.config.config_version,
            base_currency=base_ccy,
            start_as_of=start_dt,
            end_as_of=end_dt,
            convention=self.ATTRIBUTION_CONVENTION,
            opening_nav_base=open_nav_q,
            closing_nav_base=close_nav_q,
            nav_change_base=nav_change_q,
            external_flows_base=self._quantize(tot_ext_flows, base_ccy),
            local_realised_pnl_base=self._quantize(tot_local_real, base_ccy),
            local_unrealised_pnl_base=self._quantize(tot_local_unreal, base_ccy),
            local_dividend_income_base=self._quantize(tot_local_div, base_ccy),
            local_fees_base=self._quantize(tot_local_fees, base_ccy),
            local_withholding_tax_base=self._quantize(tot_local_wht, base_ccy),
            total_local_return_base=self._quantize(tot_local_exact, base_ccy),
            fx_opening_position_translation_base=self._quantize(tot_fx_open_pos, base_ccy),
            fx_opening_cash_translation_base=self._quantize(tot_fx_open_cash, base_ccy),
            fx_flow_translation_base=self._quantize(tot_fx_flow, base_ccy),
            fx_conversion_spread_base=self._quantize(fx_conversion_spread_exact, base_ccy),
            fx_return_interaction_base=self._quantize(tot_fx_inter, base_ccy),
            total_fx_effect_base=self._quantize(tot_fx_exact, base_ccy),
            explained_change_base=explained_q,
            residual_base=residual_q,
            within_tolerance=within_tol,
            by_currency=by_ccy_reports,
        )
