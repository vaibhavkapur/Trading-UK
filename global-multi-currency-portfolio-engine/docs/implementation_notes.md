# Implementation Notes

## Phase 1: Foundation and Contracts
- Implemented strict `Decimal` and UTC timestamp utilities in `src/portfolio_engine/money.py`, rejecting raw `float` values and timezone-naive `datetime` objects at contract boundaries.
- Defined frozen immutable event models (`DepositEvent`, `WithdrawalEvent`, `FeeEvent`, `TradeEvent`, `FxConversionEvent`, `DividendEvent`, `StockSplitEvent`), `Posting`, and `JournalEntry` in `src/portfolio_engine/models.py`.
- Implemented `DoubleEntryLedger` in `src/portfolio_engine/ledger.py` enforcing per-currency debit/credit equality (`UnbalancedEntryError`), canonical SHA-256 event payload fingerprinting for idempotent replay, and `DuplicateEventConflictError` on mutated duplicate IDs.
- Verified in `tests/test_ledger_phase1.py`.

## Phase 2: Core Implementation (Lots, Settlement, Corporate Actions)
- Implemented `LotAccountingBook` in `src/portfolio_engine/lots.py` supporting configurable `FIFO` and `AVERAGE_COST` disposal logic with zero cost-basis drift on partial lot sales.
- Added T+N trade settlement (`ASSET:TRADE_RECEIVABLE`, `LIABILITY:TRADE_PAYABLE`) and ex-date/pay-date dividend accrual (`ASSET:DIVIDEND_RECEIVABLE`) in `src/portfolio_engine/engine.py`.
- Added forward/reverse `STOCK_SPLIT` handling preserving exact total cost basis across open lots and supporting optional `cash_in_lieu` postings.
- Authored 5-day synthetic fixtures (`fixtures/instruments.json`, `fixtures/events.json`, `fixtures/market_prices.json`, `fixtures/fx_rates.json`, `fixtures/custodian_statement.json`) covering `AZN.L` (GBP, T+2, UK SDRT), `AAPL` (USD, T+1, 2-for-1 split, W-8BEN dividend), and `SAP.DE` (EUR, T+2, treaty WHT dividend).
- Verified in `tests/test_lots_and_corp_actions_phase2.py`.

## Phase 3: Reliability and Domain Controls (FX Graph & P&L Attribution)
- Implemented `FxRateGraph` (`src/portfolio_engine/fx.py`) with as-of timestamp filtering, staleness bounds, direct/inverse resolution, and deterministic BFS multi-hop triangulation (e.g., `CHF -> EUR -> GBP` and `JPY -> EUR -> GBP`).
- Enforced fail-closed valuation controls: missing FX raises `MissingFxRateError`, stale FX raises `StaleFxRateError`, missing/stale prices raise `MissingPriceError`/`StalePriceError`.
- Implemented exact additive P&L attribution (`PortfolioEngine.attribute_pnl`) separating local asset returns (realised, unrealised, dividends, fees, WHT) from FX translation effects (opening position, opening cash, intra-period flow translation, FX conversion execution spread, and FX-return interaction).
- Verified in `tests/test_fx_and_attribution_phase3.py`.

## Phase 4: Integration, Reporting, Storage, and Property-Based Testing
- Built `run_daily_reconciliation` (`src/portfolio_engine/reconciliation.py`) executing 5 controls: double-entry trial balance, lot-to-ledger cost basis tie-out, NAV change attribution bridge, double-replay idempotency check, and external custodian statement tie-out (with break detection).
- Built `SQLiteLedgerStore` (`src/portfolio_engine/storage.py`) and production-oriented PostgreSQL DDL (`configs/postgres_schema.sql`).
- Built audit pack exporter and zero-CDN offline HTML dashboard (`src/portfolio_engine/reporting.py`), optional FastAPI transport (`src/portfolio_engine/api.py`), and CLI demo runner (`src/portfolio_engine/cli.py`).
- Built property-based test suite (`tests/test_property_ledger.py`) exercising 60 randomized multi-currency, multi-day portfolios (GBP/USD/EUR/JPY) under both `FIFO` and `AVERAGE_COST`, plus native Hypothesis `@given` tests when Hypothesis is installed.
- Verified in `tests/test_reconciliation_and_integration_phase4.py` and `tests/test_property_ledger.py`.
