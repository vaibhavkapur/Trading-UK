"""Project 24 adapter: GBP-base double-entry portfolio accounting engine.

The flagship stores ``JournalEntry`` rows durably itself; this adapter is the
stateless accounting *engine* on top of the sibling
``global-multi-currency-portfolio-engine``:

* every journal entry is produced by applying sibling ledger events
  (``DepositEvent``, ``TradeEvent``, ``FeeEvent``, ``FxConversionEvent``) to a
  sibling ``PortfolioEngine`` and translating the postings it emits;
* the sibling events are carried on the entry (``valuation["sibling_events"]``)
  so a snapshot is a deterministic replay of the journal through the sibling
  ledger, FIFO lot book, price store and FX graph;
* on replay the postings the sibling re-derives are tied back to the persisted
  postings, so a tampered or out-of-sequence journal is rejected rather than
  valued.

Nothing here re-implements posting rules, lot matching or FX triangulation.
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional, Sequence

from portfolio_engine.config import EngineConfig
from portfolio_engine.engine import NavSnapshot, PortfolioEngine, PositionValuation
from portfolio_engine.errors import (
    DuplicateEventConflictError,
    InsufficientPositionError,
    MissingFxRateError,
    MissingPriceError,
    PortfolioEngineError,
    StaleFxRateError,
    StalePriceError,
    UnbalancedEntryError,
)
from portfolio_engine.errors import ValidationError as SiblingValidationError
from portfolio_engine.fixtures_loader import build_engine_from_fixtures
from portfolio_engine.fx import FxRateGraph, FxRateQuote, ResolvedFxRate
from portfolio_engine.ledger import DoubleEntryLedger
from portfolio_engine.lots import PositionSummary
from portfolio_engine.market_data import MarketPriceStore, PriceQuote
from portfolio_engine.models import (
    DepositEvent,
    FeeEvent,
    FxConversionEvent,
    LedgerEvent,
    TradeEvent,
    TradeSide,
    event_from_dict,
)
from portfolio_engine.models import JournalEntry as SiblingJournalEntry
from portfolio_engine.models import Posting as SiblingPosting
from portfolio_engine.money import canonical_sha256, quantize_money
from portfolio_engine.reconciliation import CustodianStatement, run_daily_reconciliation

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    Conflict,
    IntegrationFailure,
    MissingFX,
    MissingMarketData,
    PlatformError,
    ReconciliationRequired,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import (
    AdapterEvidence,
    AssetClass,
    CashBalance,
    DataQuality,
    Fill,
    FXRate,
    Instrument,
    JournalEntry,
    PortfolioSnapshot,
    Position,
    Posting,
    Provenance,
    Quote,
    Side,
)
from uk_trading.domain.money import major_currency, notional_in_settlement, to_decimal, to_major
from uk_trading.integrations.base import IntegrationAdapter

ZERO = Decimal("0")
ENGINE_NAME = "portfolio_engine"
EVENTS_KEY = "sibling_events"

# Cash securities: quantity x price, no accrued interest, no margin.
SECURITY_CLASSES = frozenset({AssetClass.EQUITY, AssetClass.ETF})
UNSUPPORTED_REASONS = {
    AssetClass.GILT: "gilt accrued interest / clean-dirty settlement amounts have no account in the sibling ledger",
    AssetClass.OPTION: "option premium, margin and expiry are not modelled by the sibling ledger",
    AssetClass.METAL_FORWARD: "forward variation/initial margin is not modelled by the sibling ledger",
    AssetClass.CFD: "CFD margin and financing are not modelled by the sibling ledger",
    AssetClass.SPREAD_BET: "spread-bet margin is not modelled by the sibling ledger",
    AssetClass.CASH: "cash movements are deposits, not fills",
}


class PortfolioLedgerAdapter(IntegrationAdapter):
    project_number = 24
    project_dir = "global-multi-currency-portfolio-engine"
    capability = "PortfolioLedgerAdapter"
    responsibility = "GBP-base portfolio and double-entry accounting"
    required_proof = "fills, cash, fees and FX valuation tie out"
    operations = [
        "opening_entries",
        "fill_to_journal",
        "build_snapshot",
        "convert",
        "trial_balance",
        "account_balances",
        "reconcile",
    ]
    limitations = [
        "cash equities and ETFs only (quantity x price); gilts, options, metal forwards, CFDs and spread bets "
        "are rejected with CAPABILITY_UNSUPPORTED because the sibling ledger has no accrued-interest or margin accounts",
        "FX fills are booked as sibling FX conversions through CLEARING:FX_BRIDGE:<CCY>; no FX position is carried",
        "long-only FIFO lot book: a sell larger than the holding (short sale) is rejected",
        "trade-date cash: fills settle to ASSET:CASH immediately because Fill carries no settlement date "
        "(the sibling's T+N payable/receivable accounts are not used)",
        "trade fees are expensed to EXPENSE:FEE:<CCY>, never capitalised into cost (sibling default)",
        "SELL fills need the prior journal (prior_entries) to derive FIFO cost consumed and realised P&L",
        "money is quantised to currency minor units (2dp; JPY 0dp) with ROUND_HALF_EVEN; sub-minor-unit amounts are rejected",
        "prices and FX older than 72h at the snapshot time are treated as missing (sibling staleness limit)",
        "realised P&L and fees are translated to GBP at the snapshot spot rate, not the historical rate",
        "nav_base is the sum of the snapshot's rounded GBP components, so it can differ by pennies from the sibling's "
        "own NAV (rounded once from unrounded translations); the difference is bounded and checked",
        "dividends, withholding tax and stock splits exist in the sibling but are not exposed (no flagship contract)",
        "instrument ids are upper-cased by the sibling and must not contain ':' (account-code delimiter)",
    ]

    # -- sibling wiring ----------------------------------------------------

    def _config(self, portfolio_id: Optional[str] = None) -> EngineConfig:
        try:
            cfg = EngineConfig.from_json_file(self.fixture_path("configs", "default.json"))
            return replace(
                cfg,
                base_currency=self.settings.base_currency,
                portfolio_id=portfolio_id or cfg.portfolio_id,
            )
        except SiblingValidationError as exc:
            raise IntegrationFailure(f"{self.capability}: sibling configuration rejected: {exc}") from exc

    def _engine(
        self,
        cfg: EngineConfig,
        fx_graph: Optional[FxRateGraph] = None,
        price_store: Optional[MarketPriceStore] = None,
    ) -> PortfolioEngine:
        return PortfolioEngine(config=cfg, fx_graph=fx_graph, price_store=price_store)

    def _fx_graph(self, cfg: EngineConfig, fx_rates: Sequence[FXRate]) -> FxRateGraph:
        try:
            quotes = [
                FxRateQuote(
                    base_ccy=rate.base,
                    quote_ccy=rate.quote,
                    rate=rate.mid,
                    as_of=rate.timestamp,
                    source=rate.source_id,
                )
                for rate in fx_rates
            ]
        except SiblingValidationError as exc:
            raise ValidationFailure(f"invalid FX rate: {exc}") from exc
        return FxRateGraph(
            quotes=quotes,
            max_staleness_hours=cfg.max_fx_staleness_hours,
            internal_scale=cfg.internal_scale,
        )

    # -- translation helpers ----------------------------------------------

    @staticmethod
    def _sibling_id(instrument_id: str) -> str:
        text = instrument_id.strip()
        if not text or ":" in text:
            raise ValidationFailure(
                f"instrument id {instrument_id!r} cannot be used as a ledger account segment (empty or contains ':')",
            )
        return text.upper()

    @staticmethod
    def _check_supported(instrument: Instrument) -> None:
        if instrument.asset_class in SECURITY_CLASSES or instrument.asset_class == AssetClass.FX:
            return
        reason = UNSUPPORTED_REASONS.get(instrument.asset_class, "asset class is not modelled by the sibling ledger")
        raise CapabilityUnsupported(
            f"{instrument.instrument_id}: {instrument.asset_class.value} cannot be booked - {reason}",
            details={"instrument_id": instrument.instrument_id, "asset_class": instrument.asset_class.value},
        )

    def _money(self, cfg: EngineConfig, value: Any, currency: str, field: str) -> Decimal:
        amount = to_decimal(value, field=field)
        try:
            quantised = quantize_money(amount, currency, cfg.currency_scales, cfg.decimal_rounding)
        except SiblingValidationError as exc:
            raise ValidationFailure(f"{field}: {exc}") from exc
        if quantised != amount:
            raise ValidationFailure(
                f"{field}: {amount} {currency} is finer than the currency minor unit the ledger books",
                details={"amount": str(amount), "currency": currency},
            )
        return amount

    def _apply(self, engine: PortfolioEngine, event: LedgerEvent) -> tuple[SiblingJournalEntry, ...]:
        try:
            return engine.apply_event(event)
        except InsufficientPositionError as exc:
            raise CapabilityUnsupported(
                f"short positions are not supported by the sibling lot book: {exc}",
                details={"event_id": event.event_id},
            ) from exc
        except DuplicateEventConflictError as exc:
            raise Conflict(str(exc), details={"event_id": event.event_id}) from exc
        except (SiblingValidationError, UnbalancedEntryError) as exc:
            raise ValidationFailure(str(exc), details={"event_id": event.event_id}) from exc
        except PortfolioEngineError as exc:
            raise IntegrationFailure(f"{self.capability}: sibling engine failed: {exc}") from exc

    @staticmethod
    def _postings(entries: Sequence[SiblingJournalEntry]) -> list[Posting]:
        return [
            Posting(account=p.account, currency=p.currency, amount=p.debit - p.credit)
            for entry in entries
            for p in entry.postings
        ]

    def _journal_entry(
        self,
        cfg: EngineConfig,
        *,
        entry_id: str,
        posting_id: str,
        effective_time: datetime,
        description: str,
        events: Sequence[LedgerEvent],
        produced: Sequence[SiblingJournalEntry],
        fill_ref: Optional[str] = None,
        extra: Optional[dict[str, str]] = None,
    ) -> JournalEntry:
        valuation = {
            "engine": ENGINE_NAME,
            "config_version": cfg.config_version,
            "cost_basis_method": cfg.cost_basis_method,
            "fee_treatment": "CAPITALISED" if cfg.capitalize_trade_fees else "EXPENSED",
            EVENTS_KEY: json.dumps([e.to_dict() for e in events], sort_keys=True, separators=(",", ":")),
        }
        valuation.update(extra or {})
        return JournalEntry(
            entry_id=entry_id,
            posting_id=posting_id,
            effective_time=effective_time,
            description=description,
            postings=self._postings(produced),
            fill_ref=fill_ref,
            valuation=valuation,
        )

    def _entry_events(self, entry: JournalEntry) -> list[LedgerEvent]:
        raw = entry.valuation.get(EVENTS_KEY)
        if entry.valuation.get("engine") != ENGINE_NAME or not raw:
            raise ValidationFailure(
                f"journal entry {entry.entry_id} was not produced by {self.capability} and cannot be replayed "
                "through the lot engine",
                details={"entry_id": entry.entry_id, "posting_id": entry.posting_id},
            )
        try:
            events = [event_from_dict(item) for item in json.loads(raw)]
        except (ValueError, KeyError, TypeError, SiblingValidationError) as exc:
            raise ValidationFailure(
                f"journal entry {entry.entry_id} carries unreadable sibling events: {exc}",
                details={"entry_id": entry.entry_id},
            ) from exc
        if not events:
            raise ValidationFailure(f"journal entry {entry.entry_id} carries no sibling events")
        for event in events:
            if event.timestamp != entry.effective_time:
                raise ReconciliationRequired(
                    f"journal entry {entry.entry_id}: effective_time does not match its ledger event",
                    details={"entry_id": entry.entry_id, "event_id": event.event_id},
                )
        return events

    @staticmethod
    def _posting_key(postings: Sequence[Posting]) -> list[tuple[str, str, Decimal]]:
        return sorted((p.account, p.currency, p.amount) for p in postings)

    def _replay(
        self, engine: PortfolioEngine, entries: Sequence[JournalEntry]
    ) -> list[tuple[JournalEntry, list[LedgerEvent]]]:
        """Apply journal entries to the sibling engine in effective-time order.

        A repeated ``posting_id`` with identical content is applied once
        (idempotent); with different content it is a conflict. The postings the
        sibling derives must equal the persisted postings.
        """
        ordered = sorted(enumerate(entries), key=lambda pair: (pair[1].effective_time, pair[0]))
        seen: dict[str, str] = {}
        applied: list[tuple[JournalEntry, list[LedgerEvent]]] = []
        for _, entry in ordered:
            fingerprint = canonical_hash(
                {
                    "postings": [[a, c, amt] for a, c, amt in self._posting_key(entry.postings)],
                    "events": entry.valuation.get(EVENTS_KEY, ""),
                    "effective_time": entry.effective_time,
                }
            )
            if entry.posting_id in seen:
                if seen[entry.posting_id] != fingerprint:
                    raise Conflict(
                        f"posting_id {entry.posting_id!r} appears twice with different content",
                        details={"posting_id": entry.posting_id, "entry_id": entry.entry_id},
                    )
                continue
            seen[entry.posting_id] = fingerprint
            events = self._entry_events(entry)
            produced: list[SiblingJournalEntry] = []
            for event in events:
                produced.extend(self._apply(engine, event))
            if self._posting_key(self._postings(produced)) != self._posting_key(entry.postings):
                raise ReconciliationRequired(
                    f"journal entry {entry.entry_id} does not tie to the postings the ledger engine derives on replay",
                    details={"entry_id": entry.entry_id, "posting_id": entry.posting_id},
                )
            applied.append((entry, events))
        return applied

    # -- events for flagship objects ----------------------------------------

    def _fill_events(self, cfg: EngineConfig, fill: Fill, instrument: Instrument) -> list[LedgerEvent]:
        if fill.instrument_id != instrument.instrument_id:
            raise ValidationFailure(
                "fill and instrument do not match",
                details={"fill": fill.instrument_id, "instrument": instrument.instrument_id},
            )
        self._check_supported(instrument)
        if fill.quote_unit != instrument.quote_unit or fill.settlement_currency != instrument.settlement_currency:
            raise ValidationFailure(
                f"fill {fill.fill_id}: quote unit / settlement currency differ from the instrument",
                details={
                    "fill": [fill.quote_unit, fill.settlement_currency],
                    "instrument": [instrument.quote_unit, instrument.settlement_currency],
                },
            )
        if fill.quantity <= 0 or fill.price <= 0 or fill.gross_amount <= 0 or fill.fee_amount < 0:
            raise ValidationFailure(f"fill {fill.fill_id}: quantity, price and gross must be positive, fee non-negative")

        settle = fill.settlement_currency
        gross = self._money(cfg, fill.gross_amount, settle, "gross_amount")
        fee = self._money(cfg, fill.fee_amount, fill.fee_currency, "fee_amount")
        posting_id = f"fill:{fill.fill_id}"
        source = f"{fill.broker_id}:{fill.venue_id}"
        text = f"{fill.side.value} {fill.quantity} {instrument.symbol} @ {fill.price} {fill.quote_unit}"

        try:
            if instrument.asset_class == AssetClass.FX:
                return self._fx_fill_events(cfg, fill, instrument, gross, fee, posting_id, source, text)

            if major_currency(fill.quote_unit) != settle:
                raise ValidationFailure(
                    f"fill {fill.fill_id}: quote unit {fill.quote_unit} does not settle in {settle}",
                )
            expected = notional_in_settlement(fill.quantity, fill.price, fill.quote_unit, instrument.multiplier)
            minor_unit = quantize_money(Decimal("1"), settle, cfg.currency_scales).as_tuple().exponent
            if abs(expected - gross) > Decimal(1).scaleb(minor_unit):
                raise ValidationFailure(
                    f"fill {fill.fill_id}: gross_amount {gross} {settle} is not quantity x price "
                    f"({expected} {settle})",
                    details={"gross_amount": str(gross), "expected": str(expected)},
                )
            fee_in_trade = fill.fee_currency == settle
            events: list[LedgerEvent] = [
                TradeEvent(
                    event_id=posting_id,
                    timestamp=fill.executed_at,
                    source=source,
                    description=text,
                    instrument_id=self._sibling_id(instrument.instrument_id),
                    side=TradeSide(fill.side.value),
                    quantity=fill.quantity,
                    # unit price in settlement currency; the sibling books quantity x price
                    price=gross / fill.quantity,
                    currency=settle,
                    fee_amount=fee if fee_in_trade else ZERO,
                )
            ]
            if fee > 0 and not fee_in_trade:
                events.append(
                    FeeEvent(
                        event_id=f"{posting_id}#fee",
                        timestamp=fill.executed_at,
                        source=source,
                        description=f"Fee for {text}",
                        currency=fill.fee_currency,
                        amount=fee,
                    )
                )
            return events
        except SiblingValidationError as exc:
            raise ValidationFailure(f"fill {fill.fill_id}: {exc}") from exc

    def _fx_fill_events(
        self,
        cfg: EngineConfig,
        fill: Fill,
        instrument: Instrument,
        gross: Decimal,
        fee: Decimal,
        posting_id: str,
        source: str,
        text: str,
    ) -> list[LedgerEvent]:
        label = instrument.quote_unit if "/" in instrument.quote_unit else instrument.symbol
        pair = label.split("/")
        if len(pair) != 2 or pair[1] != fill.settlement_currency or pair[0] == pair[1]:
            raise ValidationFailure(
                f"FX instrument {instrument.instrument_id}: the pair must be given as BASE/QUOTE (in quote_unit or "
                "symbol) and settle in QUOTE",
                details={
                    "quote_unit": instrument.quote_unit,
                    "symbol": instrument.symbol,
                    "settlement_currency": fill.settlement_currency,
                },
            )
        base_ccy, quote_ccy = pair
        base_amount = self._money(cfg, fill.quantity * instrument.multiplier, base_ccy, "quantity")
        expected = base_amount * fill.price
        minor_unit = quantize_money(Decimal("1"), quote_ccy, cfg.currency_scales).as_tuple().exponent
        if abs(expected - gross) > Decimal(1).scaleb(minor_unit):
            raise ValidationFailure(
                f"fill {fill.fill_id}: gross_amount {gross} {quote_ccy} is not quantity x rate ({expected})",
            )
        buying_base = fill.side == Side.BUY
        return [
            FxConversionEvent(
                event_id=posting_id,
                timestamp=fill.executed_at,
                source=source,
                description=text,
                sell_currency=quote_ccy if buying_base else base_ccy,
                sell_amount=gross if buying_base else base_amount,
                buy_currency=base_ccy if buying_base else quote_ccy,
                buy_amount=base_amount if buying_base else gross,
                fee_currency=fill.fee_currency,
                fee_amount=fee,
            )
        ]

    # -- operations ----------------------------------------------------------

    def opening_entries(
        self,
        portfolio: dict[str, Any],
        *,
        effective_time: datetime,
        instruments: Optional[dict[str, Instrument]] = None,
    ) -> list[JournalEntry]:
        """Balanced opening entries for a seed portfolio.

        Cash rows become sibling deposits (``ASSET:CASH`` vs ``EQUITY:CAPITAL``).
        A position at cost is a capital contribution used to buy the holding at
        its cost basis (deposit + zero-fee buy), because the sibling has no
        in-kind transfer event; cash nets to zero inside the entry.
        """
        cfg = self._config()
        engine = self._engine(cfg)
        entries: list[JournalEntry] = []
        seen_ccy: set = set()
        seen_ids: set = set()
        try:
            for row in portfolio.get("cash", []):
                currency = str(row["currency"]).strip().upper()
                if currency in seen_ccy:
                    raise ValidationFailure(f"duplicate opening cash row for {currency}")
                seen_ccy.add(currency)
                amount = self._money(cfg, row["amount"], currency, f"cash[{currency}].amount")
                if amount < 0:
                    raise ValidationFailure(f"opening cash for {currency} is negative; overdrafts are not supported")
                if amount == 0:
                    continue
                posting_id = f"opening:cash:{currency}"
                event = DepositEvent(
                    event_id=posting_id,
                    timestamp=effective_time,
                    source="OPENING_BALANCE",
                    description=f"Opening cash {amount} {currency}",
                    currency=currency,
                    amount=amount,
                )
                produced = self._apply(engine, event)
                entries.append(
                    self._journal_entry(
                        cfg,
                        entry_id=f"je:{posting_id}",
                        posting_id=posting_id,
                        effective_time=effective_time,
                        description=event.description,
                        events=[event],
                        produced=produced,
                    )
                )

            for row in portfolio.get("positions", []):
                instrument_id = str(row["instrument_id"])
                sibling_id = self._sibling_id(instrument_id)
                if sibling_id in seen_ids:
                    raise ValidationFailure(f"duplicate opening position for {instrument_id}")
                seen_ids.add(sibling_id)
                currency = str(row["settlement_currency"]).strip().upper()
                if instruments is not None:
                    instrument = instruments.get(instrument_id)
                    if instrument is None:
                        raise ValidationFailure(f"opening position {instrument_id} has no instrument reference data")
                    self._check_supported(instrument)
                    if instrument.asset_class == AssetClass.FX:
                        raise CapabilityUnsupported(f"{instrument_id}: FX is held as cash, not as an opening position")
                    if instrument.settlement_currency != currency:
                        raise ValidationFailure(
                            f"opening position {instrument_id}: settlement currency {currency} differs from the "
                            f"instrument ({instrument.settlement_currency})",
                        )
                quantity = to_decimal(row["quantity"], field=f"positions[{instrument_id}].quantity")
                cost = self._money(cfg, row["cost_basis"], currency, f"positions[{instrument_id}].cost_basis")
                if quantity <= 0 or cost <= 0:
                    raise ValidationFailure(f"opening position {instrument_id}: quantity and cost_basis must be positive")
                posting_id = f"opening:{instrument_id}"
                text = f"Opening position {quantity} {instrument_id} at cost {cost} {currency}"
                events: list[LedgerEvent] = [
                    DepositEvent(
                        event_id=f"{posting_id}#funding",
                        timestamp=effective_time,
                        source="OPENING_BALANCE",
                        description=f"Capital contributed for {instrument_id}",
                        currency=currency,
                        amount=cost,
                    ),
                    TradeEvent(
                        event_id=posting_id,
                        timestamp=effective_time,
                        source="OPENING_BALANCE",
                        description=text,
                        instrument_id=sibling_id,
                        side=TradeSide.BUY,
                        quantity=quantity,
                        price=cost / quantity,
                        currency=currency,
                    ),
                ]
                produced_all: list[SiblingJournalEntry] = []
                for event in events:
                    produced_all.extend(self._apply(engine, event))
                entry = self._journal_entry(
                    cfg,
                    entry_id=f"je:{posting_id}",
                    posting_id=posting_id,
                    effective_time=effective_time,
                    description=text,
                    events=events,
                    produced=produced_all,
                    extra={"instrument_id": instrument_id, "quantity": str(quantity), "cost_basis": str(cost)},
                )
                booked = sum(
                    (p.amount for p in entry.postings if p.account.startswith("ASSET:POSITION_COST:")), ZERO
                )
                if booked != cost:
                    raise IntegrationFailure(
                        f"{self.capability}: sibling booked {booked} {currency} for {instrument_id}, expected {cost}",
                    )
                entries.append(entry)
        except (KeyError, TypeError) as exc:
            raise ValidationFailure(f"malformed seed portfolio: {exc!r}") from exc
        except SiblingValidationError as exc:
            raise ValidationFailure(f"seed portfolio rejected: {exc}") from exc
        return entries

    def fill_to_journal(
        self,
        fill: Fill,
        instrument: Instrument,
        *,
        entry_id: str,
        prior_entries: Optional[Sequence[JournalEntry]] = None,
    ) -> JournalEntry:
        """Balanced per-currency postings for one paper fill, derived by the sibling engine.

        ``prior_entries`` (the journal up to this fill) is required for a
        security SELL, where FIFO cost consumed and realised P&L depend on the
        open lots; it is optional for buys and FX conversions.
        """
        cfg = self._config()
        events = self._fill_events(cfg, fill, instrument)
        is_security_sell = instrument.asset_class in SECURITY_CLASSES and fill.side == Side.SELL
        if is_security_sell and prior_entries is None:
            raise ValidationFailure(
                f"fill {fill.fill_id}: a SELL needs prior_entries so the FIFO lot book can derive cost and realised P&L",
                details={"fill_id": fill.fill_id},
            )
        engine = self._engine(cfg)
        if prior_entries:
            self._replay(engine, [e for e in prior_entries if e.effective_time <= fill.executed_at])
        produced: list[SiblingJournalEntry] = []
        for event in events:
            produced.extend(self._apply(engine, event))

        extra = {
            "instrument_id": instrument.instrument_id,
            "side": fill.side.value,
            "quantity": str(fill.quantity),
            "price": str(fill.price),
            "quote_unit": fill.quote_unit,
            "gross_amount": str(fill.gross_amount),
            "fee_amount": str(fill.fee_amount),
            "fee_currency": fill.fee_currency,
            "settlement_currency": fill.settlement_currency,
        }
        if is_security_sell:
            disposals = [d for d in engine.lots.disposals if d.event_id == events[0].event_id]
            extra["cost_consumed"] = str(sum((d.cost_basis_consumed for d in disposals), ZERO))
            extra["realised_pnl"] = str(sum((d.realised_pnl for d in disposals), ZERO))
        return self._journal_entry(
            cfg,
            entry_id=entry_id,
            posting_id=f"fill:{fill.fill_id}",
            effective_time=fill.executed_at,
            description=events[0].description,
            events=events,
            produced=produced,
            fill_ref=fill.fill_id,
            extra=extra,
        )

    def build_snapshot(
        self,
        entries: list[JournalEntry],
        instruments: dict[str, Instrument],
        quotes: dict[str, Quote],
        fx_rates: list[FXRate],
        *,
        portfolio_id: str,
        account_id: str,
        as_of: datetime,
        snapshot_id: str,
        market_snapshot_id: str,
        pending_exposure_base: Decimal = ZERO,
        reserved_cash: Optional[dict[str, Decimal]] = None,
    ) -> PortfolioSnapshot:
        """Replay the journal (entries effective at or before ``as_of``) and value it in the base currency.

        A missing or stale price / FX rate never becomes zero: the affected
        position (or cash balance) carries no base value, ``nav_base`` is
        ``None``, ``complete`` is ``False`` and ``missing_inputs`` names it.
        """
        cfg = self._config(portfolio_id)
        base = cfg.base_currency
        by_sibling_id = self._instrument_index(instruments)
        marks, price_store = self._price_store(cfg, instruments, quotes)
        engine = self._engine(cfg, self._fx_graph(cfg, fx_rates), price_store)
        applied = self._replay(engine, [e for e in entries if e.effective_time <= as_of])

        ledger, lots, _ = engine.project_as_of(as_of)
        accounts = ledger.summary_accounts_by_currency(as_of)
        open_positions = lots.open_positions()
        for sibling_id, pos in open_positions.items():
            instrument = by_sibling_id.get(sibling_id)
            if instrument is None:
                raise ValidationFailure(
                    f"journal holds {sibling_id} but no instrument reference data was supplied",
                    details={"instrument_id": sibling_id},
                )
            self._check_supported(instrument)
            if instrument.settlement_currency != pos.currency:
                raise ValidationFailure(
                    f"{instrument.instrument_id}: journal currency {pos.currency} differs from the instrument",
                )
        currencies = sorted(set(accounts) | {p.currency for p in open_positions.values()})

        reserved = {str(k).upper(): to_decimal(v, field=f"reserved_cash[{k}]") for k, v in (reserved_cash or {}).items()}
        unknown_reserved = sorted(set(reserved) - set(currencies))
        if unknown_reserved:
            raise ValidationFailure(
                "reserved cash refers to currencies with no ledger balance",
                details={"currencies": unknown_reserved},
            )

        missing: list[str] = []
        resolved: dict[str, ResolvedFxRate] = {}
        for ccy in currencies:
            try:
                resolved[ccy] = engine.fx_graph.get_rate(ccy, base, as_of, max_staleness_hours=cfg.max_fx_staleness_hours)
            except StaleFxRateError:
                missing.append(f"fx_stale:{ccy}/{base}")
            except MissingFxRateError:
                missing.append(f"fx:{ccy}/{base}")

        priced: list[str] = []
        for sibling_id, pos in sorted(open_positions.items()):
            flagship_id = by_sibling_id[sibling_id].instrument_id
            try:
                engine.price_store.get_price(sibling_id, pos.currency, as_of, max_staleness_hours=cfg.max_price_staleness_hours)
            except StalePriceError:
                missing.append(f"price_stale:{flagship_id}")
                continue
            except MissingPriceError:
                missing.append(f"price:{flagship_id}")
                continue
            if pos.currency in resolved:
                priced.append(sibling_id)

        complete = not missing
        nav: Optional[NavSnapshot] = None
        valuations: dict[str, PositionValuation] = {}
        try:
            if complete:
                nav = engine.value_portfolio(as_of, correlation_id=snapshot_id)
                valuations = {p.instrument_id: p for p in nav.positions}
            elif priced:
                # Value only the positions whose inputs are all present: replay their trades in a
                # separate sibling engine so every reported market value still comes from the sibling.
                partial = self._engine(cfg, engine.fx_graph, engine.price_store)
                for _, events in applied:
                    for event in events:
                        if getattr(event, "instrument_id", None) in priced:
                            self._apply(partial, event)
                valuations = {p.instrument_id: p for p in partial.value_portfolio(as_of).positions}
        except (MissingFxRateError, MissingPriceError) as exc:
            raise IntegrationFailure(f"{self.capability}: sibling valuation disagreed with input checks: {exc}") from exc

        positions: list[Position] = []
        for sibling_id, pos in sorted(open_positions.items()):
            instrument = by_sibling_id[sibling_id]
            mark = marks.get(sibling_id)
            positions.append(self._position(instrument, pos, valuations.get(sibling_id), mark))

        cash: list[CashBalance] = []
        realised = ZERO
        fees = ZERO
        for ccy in currencies:
            acct = accounts.get(ccy, {})
            amount = acct.get("trade_date_cash", ZERO)
            rate = resolved.get(ccy)
            if nav is not None:
                amount_base: Optional[Decimal] = nav.currencies[ccy].trade_date_cash_base
            elif rate is not None:
                amount_base = quantize_money(amount * rate.rate, base, cfg.currency_scales, cfg.decimal_rounding)
            else:
                amount_base = None
            cash.append(CashBalance(currency=ccy, amount=amount, reserved=reserved.get(ccy, ZERO), amount_base=amount_base))
            if rate is not None:
                realised += quantize_money(
                    acct.get("realised_pnl", ZERO) * rate.rate, base, cfg.currency_scales, cfg.decimal_rounding
                )
                fees += quantize_money(acct.get("fees", ZERO) * rate.rate, base, cfg.currency_scales, cfg.decimal_rounding)

        nav_base: Optional[Decimal] = None
        if nav is not None:
            # The snapshot must add up: NAV is the sum of the rounded components reported above. The
            # sibling rounds its own NAV once from unrounded translations, so the two may differ by
            # at most half a minor unit per component; anything more is an engine disagreement.
            nav_base = sum((c.amount_base or ZERO for c in cash), ZERO) + sum(
                (p.market_value_base or ZERO for p in positions), ZERO
            )
            half_unit = Decimal(5).scaleb(quantize_money(Decimal("1"), base, cfg.currency_scales).as_tuple().exponent - 1)
            if abs(nav_base - nav.nav_base) > half_unit * (len(cash) + len(positions) + 1):
                raise IntegrationFailure(
                    f"{self.capability}: component NAV {nav_base} does not agree with the sibling NAV {nav.nav_base}",
                )

        fx_refs = [
            f"{ccy}/{base}={rate.rate} path={'>'.join(rate.path)} sources={','.join(rate.sources)}"
            for ccy, rate in sorted(resolved.items())
            if ccy != base
        ]
        return PortfolioSnapshot(
            snapshot_id=snapshot_id,
            portfolio_id=portfolio_id,
            account_id=account_id,
            as_of=as_of,
            base_currency=base,
            positions=positions,
            cash=cash,
            pending_exposure_base=to_decimal(pending_exposure_base, field="pending_exposure_base"),
            nav_base=nav_base,
            realised_pnl_base=realised,
            fees_base=fees,
            valuation_policy=self._valuation_policy(cfg),
            market_snapshot_id=market_snapshot_id,
            fx_refs=fx_refs,
            complete=complete,
            missing_inputs=sorted(missing),
            journal_entries=len(applied),
        )

    def convert(
        self,
        amount: Decimal,
        from_ccy: str,
        to_ccy: str,
        fx_rates: list[FXRate],
        *,
        as_of: Optional[datetime] = None,
        exact: bool = False,
    ) -> Decimal:
        """Convert through the sibling FX graph (direct, inverse or triangulated).

        ``as_of`` defaults to the latest supplied rate timestamp. The result is
        rounded to the target currency's minor unit (ROUND_HALF_EVEN) unless
        ``exact`` is set. No path, or only stale quotes, raises ``MissingFX``.
        """
        cfg = self._config()
        value = to_decimal(amount, field="amount")
        when = as_of or max((r.timestamp for r in fx_rates), default=self.settings.scenario_clock)
        try:
            rate = self._fx_graph(cfg, fx_rates).get_rate(from_ccy, to_ccy, when)
            converted = value * rate.rate
            if exact:
                return converted
            return quantize_money(converted, to_ccy, cfg.currency_scales, cfg.decimal_rounding)
        except MissingFxRateError as exc:
            raise MissingFX(str(exc), details={"from": from_ccy, "to": to_ccy}) from exc
        except SiblingValidationError as exc:
            raise ValidationFailure(str(exc)) from exc

    def trial_balance(self, entries: list[JournalEntry]) -> dict[str, Decimal]:
        """Per-currency sum of signed postings from the sibling ledger (zero when balanced)."""
        ledger = self._post_to_sibling_ledger(entries)
        return {ccy: debits - credits for ccy, (debits, credits) in ledger.currency_totals().items()}

    def account_balances(self, entries: list[JournalEntry]) -> dict[str, dict[str, Decimal]]:
        """``{account: {currency: debits - credits}}`` from the sibling ledger's trial balance."""
        out: dict[str, dict[str, Decimal]] = {}
        for line in self._post_to_sibling_ledger(entries).trial_balance():
            out.setdefault(line.account, {})[line.currency] = line.total_debits - line.total_credits
        return out

    def reconcile(
        self,
        entries: list[JournalEntry],
        expected: dict[str, Any],
        *,
        instruments: Optional[dict[str, Instrument]] = None,
        quotes: Optional[dict[str, Quote]] = None,
        fx_rates: Optional[list[FXRate]] = None,
        as_of: Optional[datetime] = None,
    ) -> dict[str, Any]:
        """Tie ledger-derived cash and positions to an independent statement.

        ``expected`` is ``{"cash": {CCY: amount}, "positions": {instrument_id: quantity}}``
        (optional ``source`` / ``revision``). When market data is supplied the
        sibling's own ``run_daily_reconciliation`` (trial balance, lot-to-ledger
        cost tie-out, NAV bridge, idempotent replay, custodian tie-out) also
        runs and must agree with the listed breaks; its NAV bridge needs FX
        rates as of every non-base cash event, not only at ``as_of``.
        """
        if not entries and as_of is None:
            raise ValidationFailure("reconcile needs journal entries or an explicit as_of")
        cutoff = as_of or max(e.effective_time for e in entries)
        cfg = self._config()
        with_market = instruments is not None and quotes is not None and fx_rates is not None
        if with_market:
            _, price_store = self._price_store(cfg, instruments or {}, quotes or {})
            engine = self._engine(cfg, self._fx_graph(cfg, fx_rates or []), price_store)
        else:
            engine = self._engine(cfg)
        self._replay(engine, [e for e in entries if e.effective_time <= cutoff])
        ledger, lots, _ = engine.project_as_of(cutoff)

        try:
            expected_cash = {
                str(k).strip().upper(): to_decimal(v, field=f"expected.cash[{k}]")
                for k, v in dict(expected.get("cash", {})).items()
            }
            expected_positions = {
                self._sibling_id(str(k)): to_decimal(v, field=f"expected.positions[{k}]")
                for k, v in dict(expected.get("positions", {})).items()
            }
        except (TypeError, ValueError) as exc:
            raise ValidationFailure(f"malformed expected statement: {exc!r}") from exc
        display = {self._sibling_id(str(k)): str(k) for k in dict(expected.get("positions", {}))}
        for flagship_id in instruments or {}:
            display.setdefault(self._sibling_id(flagship_id), flagship_id)

        ledger_cash = ledger.trade_date_cash_by_currency(cutoff)
        ledger_positions = {sid: p.quantity for sid, p in lots.open_positions().items()}
        breaks: list[dict[str, Any]] = []
        for ccy in sorted(set(ledger_cash) | set(expected_cash)):
            have, want = ledger_cash.get(ccy, ZERO), expected_cash.get(ccy, ZERO)
            if have != want:
                breaks.append({"kind": "CASH", "key": ccy, "ledger": have, "expected": want, "difference": have - want})
        for sid in sorted(set(ledger_positions) | set(expected_positions)):
            have, want = ledger_positions.get(sid, ZERO), expected_positions.get(sid, ZERO)
            if have != want:
                breaks.append(
                    {"kind": "POSITION", "key": display.get(sid, sid), "ledger": have, "expected": want, "difference": have - want}
                )

        ledger_costs = {k: v for k, v in ledger.position_cost_by_instrument(cutoff).items() if v != ZERO}
        result: dict[str, Any] = {
            "as_of": cutoff,
            "statement_source": str(expected.get("source", "expected-statement")),
            "passed": not breaks,
            "breaks": breaks,
            "ledger_cash": {ccy: amt for ccy, amt in sorted(ledger_cash.items())},
            "ledger_positions": {display.get(sid, sid): qty for sid, qty in sorted(ledger_positions.items())},
            "trial_balance_balanced": ledger.is_balanced(cutoff),
            "lot_cost_ties_to_ledger": ledger_costs == lots.total_cost_by_instrument(),
            "sibling_controls": None,
        }
        if not (result["trial_balance_balanced"] and result["lot_cost_ties_to_ledger"]):
            result["passed"] = False

        if with_market:
            statement = CustodianStatement(
                as_of=cutoff,
                source=result["statement_source"],
                revision=str(expected.get("revision", "1")),
                settled_cash=expected_cash,
                pending_settlement_cash={},
                positions=expected_positions,
            )
            try:
                report, _, _ = run_daily_reconciliation(engine, cutoff, custodian=statement, correlation_id="RECON")
            except MissingFxRateError as exc:
                raise MissingFX(
                    f"sibling reconciliation needs FX history: {exc}",
                    details={
                        "hint": "the sibling NAV bridge translates each non-base cash event at its own timestamp; "
                        "supply fx_rates as of those event times, or omit market data for the ledger-only tie-out",
                    },
                ) from exc
            except MissingPriceError as exc:
                raise MissingMarketData(f"sibling reconciliation needs prices: {exc}") from exc
            controls = [c.to_dict() for c in report.checks]
            custodian_ok = all(c["passed"] for c in controls if c["check_name"] == "external_custodian_tie_out")
            if custodian_ok != (not breaks):
                raise IntegrationFailure(
                    f"{self.capability}: sibling custodian tie-out disagrees with the adapter's break list",
                    details={"breaks": len(breaks), "sibling_passed": custodian_ok},
                )
            result["sibling_controls"] = controls
            result["passed"] = result["passed"] and report.passed
        return result

    # -- internals ---------------------------------------------------------

    def _instrument_index(self, instruments: dict[str, Instrument]) -> dict[str, Instrument]:
        index: dict[str, Instrument] = {}
        for key, instrument in instruments.items():
            if key != instrument.instrument_id:
                raise ValidationFailure(f"instruments key {key!r} does not match {instrument.instrument_id!r}")
            if instrument.asset_class not in SECURITY_CLASSES:
                continue
            sibling_id = self._sibling_id(key)
            if sibling_id in index:
                raise ValidationFailure(f"instrument ids {key!r} and {index[sibling_id].instrument_id!r} collide in the ledger")
            index[sibling_id] = instrument
        return index

    def _price_store(
        self, cfg: EngineConfig, instruments: dict[str, Instrument], quotes: dict[str, Quote]
    ) -> tuple[dict[str, tuple[Decimal, DataQuality]], MarketPriceStore]:
        """Translate flagship quotes into sibling prices (settlement currency per unit)."""
        marks: dict[str, tuple[Decimal, DataQuality]] = {}
        sibling_quotes: list[PriceQuote] = []
        for key, quote in sorted(quotes.items()):
            instrument = instruments.get(key)
            if instrument is None or instrument.asset_class not in SECURITY_CLASSES:
                continue
            if quote.instrument_id != key:
                raise ValidationFailure(f"quotes key {key!r} does not match {quote.instrument_id!r}")
            if quote.quote_unit != instrument.quote_unit:
                raise ValidationFailure(
                    f"{key}: quote unit {quote.quote_unit} differs from the instrument ({instrument.quote_unit})",
                )
            if major_currency(quote.quote_unit) != instrument.settlement_currency:
                raise ValidationFailure(f"{key}: quote unit {quote.quote_unit} does not settle in {instrument.settlement_currency}")
            mark = quote.mid if quote.mid is not None else quote.last
            if mark is None or quote.quality == DataQuality.MISSING:
                continue
            if mark <= 0:
                raise ValidationFailure(f"{key}: non-positive valuation price {mark}")
            sibling_id = self._sibling_id(key)
            marks[sibling_id] = (mark, quote.quality)
            sibling_quotes.append(
                PriceQuote(
                    instrument_id=sibling_id,
                    currency=instrument.settlement_currency,
                    price=to_major(mark * instrument.multiplier, quote.quote_unit),
                    as_of=quote.as_of,
                    source=quote.source_id,
                )
            )
        return marks, MarketPriceStore(quotes=sibling_quotes, max_staleness_hours=cfg.max_price_staleness_hours)

    @staticmethod
    def _position(
        instrument: Instrument,
        pos: PositionSummary,
        valuation: Optional[PositionValuation],
        mark: Optional[tuple[Decimal, DataQuality]],
    ) -> Position:
        common = dict(
            instrument_id=instrument.instrument_id,
            asset_class=instrument.asset_class,
            quantity=pos.quantity,
            average_cost=pos.average_unit_cost,
            cost_basis=pos.total_cost,
            settlement_currency=pos.currency,
            quote_unit=instrument.quote_unit,
            market_price=mark[0] if mark is not None else None,
        )
        if valuation is None or mark is None:
            return Position(valuation_status=DataQuality.MISSING, **common)
        return Position(
            market_value_native=valuation.market_value_local,
            market_value_base=valuation.market_value_base,
            unrealised_pnl_base=valuation.unrealised_pnl_at_spot_base,
            exposure_base=valuation.market_value_base,
            valuation_status=mark[1],
            **common,
        )

    @staticmethod
    def _valuation_policy(cfg: EngineConfig) -> str:
        fees = "capitalised into cost" if cfg.capitalize_trade_fees else "expensed to EXPENSE:FEE"
        return (
            f"{ENGINE_NAME} config {cfg.config_version}: {cfg.cost_basis_method} lots; trade fees {fees}; "
            "trade-date cash; positions marked at quote mid (last when no two-sided quote), minor units converted "
            f"to settlement currency; {cfg.base_currency} translation via as-of FX graph (direct/inverse/triangulated, "
            f"{cfg.max_fx_staleness_hours}h staleness limit), {cfg.rounding_mode} to currency minor units; "
            "NAV is the sum of the rounded position and cash values (the sibling's single-rounded NAV is checked "
            "to agree within half a minor unit per component); realised P&L and fees translated at snapshot spot"
        )

    def _post_to_sibling_ledger(self, entries: Sequence[JournalEntry]) -> DoubleEntryLedger:
        ledger = DoubleEntryLedger()
        try:
            for entry in entries:
                postings = tuple(
                    SiblingPosting(
                        account=p.account,
                        currency=p.currency,
                        debit=p.amount if p.amount > 0 else ZERO,
                        credit=-p.amount if p.amount < 0 else ZERO,
                    )
                    for p in entry.postings
                )
                sibling_entry = SiblingJournalEntry(
                    entry_id=entry.entry_id,
                    event_id=entry.posting_id,
                    correlation_id=entry.entry_id,
                    timestamp=entry.effective_time,
                    description=entry.description,
                    postings=postings,
                )
                fingerprint = canonical_sha256([p.to_dict() for p in postings])
                ledger.record_event_entries(entry.posting_id, fingerprint, [sibling_entry])
        except DuplicateEventConflictError as exc:
            raise Conflict(str(exc)) from exc
        except (SiblingValidationError, UnbalancedEntryError) as exc:
            raise ValidationFailure(f"journal rejected by the sibling ledger: {exc}") from exc
        return ledger

    # -- evidence ----------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        """Known-answer fill, cash, fee and FX tie-out plus the sibling's own 5-day fixture replay."""
        clock = self.settings.scenario_clock
        prov = Provenance(source_id="ledger-self-check", synthetic=True)
        azn = Instrument(
            instrument_id="EQ-AZN-XLON", symbol="AZN", name="AstraZeneca (synthetic)", asset_class=AssetClass.EQUITY,
            quote_unit="GBX", settlement_currency="GBP", tick_size=Decimal("1"), lot_size=Decimal("1"), provenance=prov,
        )
        aapl = Instrument(
            instrument_id="EQ-AAPL-XNAS", symbol="AAPL", name="Apple (synthetic)", asset_class=AssetClass.EQUITY,
            quote_unit="USD", settlement_currency="USD", tick_size=Decimal("0.01"), lot_size=Decimal("1"), provenance=prov,
        )
        instruments = {azn.instrument_id: azn, aapl.instrument_id: aapl}
        try:
            entries = self.opening_entries(
                {
                    "cash": [{"currency": "GBP", "amount": "10000000.00"}],
                    "positions": [
                        {"instrument_id": aapl.instrument_id, "quantity": "500", "cost_basis": "100000.00", "settlement_currency": "USD"}
                    ],
                },
                effective_time=clock,
                instruments=instruments,
            )
            fill = Fill(
                fill_id="SELF-1", exec_id="X-1", order_id="O-1", instrument_id=azn.instrument_id, side=Side.BUY,
                quantity=Decimal("1000"), price=Decimal("10412"), quote_unit="GBX", gross_amount=Decimal("104120.00"),
                fee_amount=Decimal("12.50"), fee_currency="GBP", settlement_currency="GBP", executed_at=clock,
                venue_id="XLON", broker_id="SIM",
            )
            entries.append(self.fill_to_journal(fill, azn, entry_id="je-self-1", prior_entries=entries))
            quotes = {
                azn.instrument_id: Quote(
                    instrument_id=azn.instrument_id, bid=Decimal("10410"), ask=Decimal("10414"), quote_unit="GBX",
                    source_time=clock, received_time=clock, as_of=clock, source_id="self-check",
                ),
                aapl.instrument_id: Quote(
                    instrument_id=aapl.instrument_id, bid=Decimal("259.90"), ask=Decimal("260.10"), quote_unit="USD",
                    source_time=clock, received_time=clock, as_of=clock, source_id="self-check",
                ),
            }
            gbpusd = FXRate(base="GBP", quote="USD", mid=Decimal("1.2500"), timestamp=clock, source_id="self-check")
            kwargs = dict(portfolio_id="PF-SELF", account_id="ACC-SELF", as_of=clock, market_snapshot_id="MS-SELF")
            valued = self.build_snapshot(entries, instruments, quotes, [gbpusd], snapshot_id="SNAP-OK", **kwargs)
            blocked = self.build_snapshot(entries, instruments, quotes, [], snapshot_id="SNAP-NOFX", **kwargs)
            recon = self.reconcile(
                entries,
                {"cash": {"GBP": "9895867.50", "USD": "0.00"}, "positions": {azn.instrument_id: "1000", aapl.instrument_id: "500"}},
                instruments=instruments, quotes=quotes, fx_rates=[gbpusd], as_of=clock,
            )
            fixture_cfg = EngineConfig.from_json_file(self.fixture_path("configs", "default.json"))
            fixture_engine, loaded = build_engine_from_fixtures(self.fixture_path("fixtures"), config=fixture_cfg)
            fixture_report, fixture_nav, _ = run_daily_reconciliation(
                fixture_engine, loaded.custodian.as_of if loaded.custodian else clock, custodian=loaded.custodian,
                correlation_id="SELF-CHECK-FIXTURE",
            )
        except PlatformError:
            raise
        except PortfolioEngineError as exc:
            raise IntegrationFailure(f"{self.capability}: sibling self-check failed: {exc}") from exc

        gbp_cash = next(c for c in valued.cash if c.currency == "GBP")
        azn_pos = next(p for p in valued.positions if p.instrument_id == azn.instrument_id)
        aapl_pos = next(p for p in valued.positions if p.instrument_id == aapl.instrument_id)
        summary = {
            "fill": "BUY 1000 AZN @ 10412 GBX, fee GBP 12.50",
            "fill_postings": [[p.account, p.currency, str(p.amount)] for p in entries[-1].postings],
            "gbp_cash_after": str(gbp_cash.amount),
            "azn_cost_basis": str(azn_pos.cost_basis),
            "azn_market_value_base": str(azn_pos.market_value_base),
            "aapl_market_value_native_usd": str(aapl_pos.market_value_native),
            "aapl_market_value_base_gbp": str(aapl_pos.market_value_base),
            "fees_base": str(valued.fees_base),
            "nav_base": str(valued.nav_base),
            "trial_balance": {ccy: str(v) for ccy, v in self.trial_balance(entries).items()},
            "missing_fx_snapshot": {
                "complete": blocked.complete,
                "nav_base": blocked.nav_base,
                "missing_inputs": blocked.missing_inputs,
            },
            "reconciliation_passed": recon["passed"],
            "sibling_controls_passed": [c["check_name"] for c in recon["sibling_controls"] if c["passed"]],
            "lot_policy": self._config().cost_basis_method,
            "fee_treatment": entries[-1].valuation["fee_treatment"],
            "sibling_fixture_replay": {
                "events": len(fixture_engine.events),
                "as_of": fixture_nav.as_of.isoformat(),
                "nav_base": str(fixture_nav.nav_base),
                "reconciliation_passed": fixture_report.passed,
                "state_digest": fixture_nav.state_digest,
            },
        }
        ok = (
            gbp_cash.amount == Decimal("9895867.50")
            and azn_pos.cost_basis == Decimal("104120.00")
            and aapl_pos.market_value_base == Decimal("104000.00")
            and valued.complete
            and not blocked.complete
            and blocked.nav_base is None
            and recon["passed"]
            and fixture_report.passed
        )
        if not ok:
            raise IntegrationFailure(f"{self.capability}: self-check tie-out failed", details={"summary": summary})
        return self.evidence(
            invoked=[
                "portfolio_engine.config.EngineConfig.from_json_file(configs/default.json)",
                "portfolio_engine.engine.PortfolioEngine.apply_event(DepositEvent|TradeEvent|FeeEvent|FxConversionEvent)",
                "portfolio_engine.engine.PortfolioEngine.project_as_of",
                "portfolio_engine.engine.PortfolioEngine.value_portfolio",
                "portfolio_engine.lots.LotAccountingBook.open_positions",
                "portfolio_engine.ledger.DoubleEntryLedger.currency_totals",
                "portfolio_engine.fx.FxRateGraph.get_rate",
                "portfolio_engine.market_data.MarketPriceStore.get_price",
                "portfolio_engine.reconciliation.run_daily_reconciliation",
                "portfolio_engine.fixtures_loader.build_engine_from_fixtures(fixtures/)",
            ],
            summary=summary,
        )
