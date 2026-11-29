# Trading 212 Trading Engine — Implementation Plan

**Project:** 02/30 · **Repository:** `trading-uk/trading-212-trading-engine`  
**Status:** Implemented · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build a retail equity/ETF order and portfolio service against the Trading 212 beta API, with demo as the only enabled external environment.

**Suggested stack:** Python, httpx, FastAPI, SQLite/PostgreSQL, pytest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- API key and secret authentication per current docs; demo host allowlist
- Instrument and exchange catalogue, account currency and quantity validation
- Rate-limit-aware client, polling scheduler and order state journal
- Portfolio, cash and history reconciliation; fixture quote provider

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
trading-212-trading-engine/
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
- [x] Implement typed client and instrument cache; record API capabilities and unsupported account/order types.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Add account/position/order polling with rate-limit headers and backoff; provide fake provider for quotes because a streaming quote feed is not assumed.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Implement demo order placement and cancellation for documented supported types; explicitly handle ambiguous HTTP outcomes without blind retries.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Build portfolio and trade history views, export audit records and pin contract tests against documented response fixtures.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] 429 respects reset/retry timing; no unbounded retries.
- [x] GBP/GBX and fractional quantity conversion use Decimal; reject unsupported quantities.
- [x] Timeout after submission triggers reconciliation, not an automatic duplicate order.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Show a demo equity order, position polling, cancellation and cash reconciliation.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://docs.trading212.com/api

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
