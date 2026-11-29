# Implementation Notes

Milestone log tracking all four phases from `plan.md`.

## Phase 1: Foundation and Contracts
- Implemented strict demo-only host allowlist (`src/t212_engine/security.py`) blocking `live.trading212.com`, HTTP, embedded credentials, and spoofed hostnames, plus HTTP Basic Auth (`API_KEY:API_SECRET`) and recursive secret redaction.
- Added explicit `CapabilityMatrix` (`src/t212_engine/capabilities.py`) documenting supported Invest/ISA demo equity order types (`MARKET`, `LIMIT`, `STOP`, `STOP_LIMIT`) and explicitly rejecting unsupported account/order surfaces (`CFD`, `LIVE`, `SHORT_SELL`, `TRAILING_STOP`, `OCO`, `BRACKET`, streaming quotes).
- Built typed domain models (`src/t212_engine/domain.py`), transport abstraction (`src/t212_engine/transport.py`), typed `Trading212Client` (`src/t212_engine/client.py`), and TTL-aware `InstrumentCache` (`src/t212_engine/instruments.py`).

## Phase 2: Core Implementation
- Built `RateLimitController` (`src/t212_engine/rate_limit.py`) parsing Trading 212 `x-ratelimit-*` and `Retry-After` headers with proactive reset waiting and bounded 429 retry caps.
- Implemented `PollingScheduler` (`src/t212_engine/poller.py`) for account cash, portfolio positions, and active orders with server reset alignment and exponential backoff on transient failures.
- Added `FixtureQuoteProvider` (`src/t212_engine/quotes.py`) with configurable quote freshness checks (`StaleDataError`) since Trading 212's beta API does not offer a streaming quote feed.
- Implemented `CurrencyConverter` and `validate_order` (`src/t212_engine/money.py`) using exact `Decimal` arithmetic for GBP/GBX/FX conversion, fractional & min/max quantity validation, long-only sell guards, and notional/cash-buffer risk limits.

## Phase 3: Reliability and Domain Controls
- Implemented durable SQLite `OrderStateJournal` (`src/t212_engine/journal.py`) tracking order intent states (`PENDING_SUBMIT`, `SUBMITTED`, `FILLED`, `CANCELLED`, `REJECTED`, `AMBIGUOUS_OUTCOME`, `RECONCILED_FOUND`, `RECONCILED_NOT_FOUND`) and redacted correlation-tagged audit events.
- Implemented `OrderExecutionEngine` (`src/t212_engine/execution.py`) supporting demo `MARKET`, `LIMIT`, `STOP`, and `STOP_LIMIT` placement plus cancellation. Ambiguous HTTP outcomes (timeout, reset, `502`/`503`/`504`) never trigger blind duplicate POST retries; they trigger reconciliation against broker active orders and order history.
- Added programmable fault injection (`http_429`, `timeout_after_accept`, `timeout_before_accept`, `http_status`) to `OfflineDemoBrokerTransport` (`src/t212_engine/demo_broker.py`) for deterministic failure/recovery testing.

## Phase 4: Integration, Reporting, and Demo
- Implemented `PortfolioReconciler` (`src/t212_engine/reconciliation.py`) providing native + account-currency portfolio valuation, trade/dividend/transaction history summaries, and 3-way cash reconciliation (balance identity, position sums, historical cash-flow ledger).
- Wired `Trading212EngineService` (`src/t212_engine/service.py`), framework-agnostic + optional FastAPI REST adapter (`src/t212_engine/api.py`), CLI (`src/t212_engine/cli.py`), JSONL audit exporter, offline demo script (`scripts/run_demo.py`), CI workflow (`.github/workflows/ci.yml`), and contract fixtures (`fixtures/contracts/trading212_v0_responses.json`).
