# UK Equity Market Scanner — Implementation Plan

**Project:** 18/30 · **Repository:** `trading-uk/uk-equity-market-scanner`  
**Status:** Implemented (Offline Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build a searchable UK equity screening and alert platform with point-in-time fundamentals, price freshness and GBX/GBP normalization.

**Suggested stack:** Python, FastAPI, DuckDB/PostgreSQL, React or Streamlit, pytest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Instrument master: ISIN, MIC, ticker, exchange currency and effective dates
- OHLCV and financial-statement ingestion with publication times
- Screening DSL and alert deduplication
- Search dashboard and data lineage

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
uk-equity-market-scanner/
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
- [x] Implement synthetic LSE-listed instrument catalogue and quote/fundamental loaders; normalize GBX to GBP.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Compute volume, volatility, momentum and financial ratios with null-safe logic; avoid future filings.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Expose composable filters and ranking endpoints; implement scheduled snapshots and duplicate-resistant alerts.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Build dashboard, CSV export and reproducible historical screen with timestamp and data licence metadata.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Track data source, as-of timestamp, revision, licence and adjustment conventions; distribute synthetic fixtures only unless redistribution is explicitly permitted. Do not present backtests as expected returns.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] GBX versus GBP conversion yields correct market value.
- [x] Stale quotes or unpublished statements never qualify as current data.
- [x] Repeated scan emits one alert per rule/instrument/window.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Filter a synthetic UK equity universe by liquidity and momentum and inspect the source and freshness of each result.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.lseg.com/en/ftse-russell/index-resources/indices-subscribe-data
- https://www.londonstockexchange.com/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
