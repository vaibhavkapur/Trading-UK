# OANDA Forex Trading Engine — Implementation Plan

**Project:** 05/30 · **Repository:** `trading-uk/oanda-forex-trading-engine`  
**Status:** Implemented · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Develop a practice-only FX order and portfolio engine with transaction-stream reconciliation, financing-aware exposure and explicit quote conventions.

**Suggested stack:** Python, httpx, FastAPI, PostgreSQL, asyncio.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- v20 REST and HTTP streaming clients (not WebSocket)
- Instrument pip location, precision and signed units
- Transaction stream cursor and account snapshot reconciliation
- FX conversion, exposure, margin and financing model

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
oanda-forex-trading-engine/
├── plan.md
├── README.md
├── src/             # domain logic and application entry point
├── tests/           # unit, integration and replay tests
├── fixtures/        # synthetic or explicitly redistributable data
├── configs/         # safe example configuration
├── docs/            # architecture, assumptions and runbook
└── scripts/         # setup, demo and evaluation
```

Use the idiomatic language-specific build layout if needed. Provide one documented command for a local demo and one for tests.

## 3. Implementation milestones

### Phase 1: Foundation and contracts
- [x] Implement practice token client and fixture transport; discover account instruments and precision.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Ingest pricing and transaction streams, heartbeat handling and lastTransactionID recovery.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Implement practice order intents and fills; model netting/hedging account behaviour, margin and configurable exposure limits.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Add P&L attribution, financing placeholders or documented rates, and a replay of disconnect and recovery.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Signed units distinguish buy and sell; pip conversion matches instrument metadata.
- [x] Duplicate transaction IDs do not change balances twice.
- [x] Stream disconnect prevents new orders until fresh snapshot and quote.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 8. Implementation notes

- **Phase 1:** Implemented exact `Decimal` primitives (`src/oanda_engine/types.py`), strict practice-only URL/environment validation (`src/oanda_engine/config.py`), `InstrumentCatalog` with pip-location & precision math (`src/oanda_engine/instruments.py`), explicit bid/ask/mid `FXConverter` with triangulation (`src/oanda_engine/conversion.py`), and separated `FixtureTransport` + `V20PracticeHttpTransport` (`src/oanda_engine/transport.py`). Verified by `tests/test_phase1_foundation.py`.
- **Phase 2:** Implemented `StreamCoordinator` (`src/oanda_engine/streams.py`) for pricing and transaction NDJSON stream ingestion, monotonic heartbeat tracking, timeout/gap detection, disconnect order gating, and `lastTransactionID` recovery + snapshot reconciliation in `OandaTradingEngine.reconcile_and_recover()`. Verified by `tests/test_phase2_streams_and_reconciliation.py`.
- **Phase 3:** Implemented `PortfolioLedger` (`src/oanda_engine/portfolio.py`) supporting both `AccountMode.NETTING` and `AccountMode.HEDGING`, `PreTradeRiskEngine` (`src/oanda_engine/risk.py`) enforcing staleness/tradability/exposure/margin limits, and ambiguous retry deduplication via `client_order_id`. Verified by `tests/test_phase3_orders_risk_and_modes.py`.
- **Phase 4:** Added `DAILY_FINANCING` calculation (1x weekday, 3x Wednesday rollover, 0x weekend), GBP P&L attribution, `AuditStore` (JSONL, SQLite, PostgreSQL DDL in `src/oanda_engine/audit.py`), optional FastAPI app (`src/oanda_engine/api.py`), CLI (`src/oanda_engine/cli.py`), and full disconnect/recovery replay (`src/oanda_engine/replay.py`, `scripts/run_demo.py`). Verified by `tests/test_phase4_pnl_financing_and_replay.py`.

## 6. Portfolio demonstration

Simulate a GBP/USD order, apply a transaction event and report GBP-base exposure and realised P&L.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://developer.oanda.com/rest-live-v20/development-guide/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
