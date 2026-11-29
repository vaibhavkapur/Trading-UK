# Implementation Notes

## Phase 1: Foundation and Contracts
- Implemented strict SIM-only URL and environment validation (`src/saxo_engine/config.py`) rejecting live Saxo hosts and missing `/sim/openapi` path prefixes.
- Implemented OAuth2 token lifecycle management (`src/saxo_engine/auth.py`) with configurable refresh lead time, injectable UTC clock, deterministic `TokenExpiredError` / `TokenRefreshError` handling, and redacted string representations.
- Implemented exact `Decimal` and UTC helpers (`src/saxo_engine/domain/money.py`), composite `InstrumentKey(uic, asset_type)` validation (`src/saxo_engine/domain/models.py`), structured audit logging with secret scrubbing (`src/saxo_engine/audit.py`), and `ReferenceDataService` (`src/saxo_engine/application/reference_data.py`).
- Automated coverage: `tests/test_phase1_foundation.py`.

## Phase 2: Core Implementation (Snapshots, Streaming, and Fixture Fallback)
- Implemented `MockSaxoSimAdapter` and `MockSaxoStreamAdapter` (`src/saxo_engine/adapters/mock_sim.py`), optional `SaxoSimHttpAdapter` (`src/saxo_engine/adapters/sim_http.py`), and `StreamingSubscriptionManager` (`src/saxo_engine/application/streaming.py`).
- Built deterministic L2/top-of-book reconstruction (`OrderBook`) supporting snapshot initialization, ordered delta updates, level deletion on zero size, stale delta filtering, sequence-gap resync, `_resetsubscriptions` recovery, and `_disconnect` reconnect with exponential backoff and new `ContextId`.
- Added explicit, labelled synthetic fixture fallback (`source="FIXTURE_FALLBACK"`, `is_synthetic=True`, `fixture_label`) for instruments whose SIM market data entitlement is `UNAVAILABLE`.
- Automated coverage: `tests/test_phase2_streaming.py`.

## Phase 3: Reliability and Domain Controls
- Implemented `OrderValidator` (`src/saxo_engine/application/order_validation.py`) enforcing account active status, SIM asset-class capabilities, client/account asset entitlements, supported order types and durations, exact tick/lot increments, stale market-data checks (`StaleMarketDataError`), notional/position/margin limits, and Saxo `/trade/v2/orders` payload mapping + precheck.
- Implemented `OrderManagementSystem` (`src/saxo_engine/application/oms.py`) with idempotent `ExternalReference` handling and reconciliation-before-retry blocking on `AMBIGUOUS_PENDING_RECON` submissions.
- Implemented `PortfolioReconciler` (`src/saxo_engine/application/reconciliation.py`) reconciling local orders, fills, net positions, and broker balances, including resolving ambiguous timeouts and flagging position drift.
- Implemented `InMemoryStateStore`, `SQLiteStateStore`, and `PostgresStateStore` + `POSTGRES_SCHEMA_SQL` (`src/saxo_engine/adapters/storage.py`).
- Automated coverage: `tests/test_phase3_oms_and_reconciliation.py`.

## Phase 4: Integration, Reporting, and Demo
- Enabled `Etf` (`211:Etf` `ISF:xlon`) as a second SIM-supported asset class alongside `Stock` and `FxSpot`, while keeping `StockOption`, `Bond`, and `ContractFutures` explicitly disabled.
- Built `PortfolioReporter` (`src/saxo_engine/application/reporting.py`), end-to-end `run_portfolio_demo()` (`src/saxo_engine/engine.py`), optional FastAPI service (`src/saxo_engine/api.py`), CLI (`src/saxo_engine/cli.py`), Docker/Compose definitions, CI workflow (`.github/workflows/ci.yml`), and SIM vs Live documentation (`docs/sim_vs_live.md`).
- Automated coverage: `tests/test_phase4_integration_and_reporting.py`.
