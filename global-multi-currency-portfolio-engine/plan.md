# Global Multi-Currency Portfolio Engine — Implementation Plan

**Project:** 24/30 · **Repository:** `trading-uk/global-multi-currency-portfolio-engine`  
**Status:** Implemented (Offline Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build a GBP-base portfolio accounting engine with multi-currency cash, positions, FX translation, corporate actions and P&L attribution.

**Suggested stack:** Python, Decimal, PostgreSQL, FastAPI, pytest/Hypothesis.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Double-entry ledger and currency cash accounts
- Instrument/lot accounting with configurable FIFO or average cost
- FX rate graph, timestamps and GBP valuation snapshots
- Corporate actions, reconciliation and P&L attribution

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
global-multi-currency-portfolio-engine/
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
- [x] Define immutable ledger events for trades, fees, deposits, FX conversions and dividends; implement balanced postings per currency.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Implement position lots, realised/unrealised P&L and settlement assumptions; add split and dividend fixtures.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Convert NAV using as-of FX rates; separate local asset returns from translation effects with documented attribution convention.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Build daily reconciliation and dashboard, export audit records and property-based ledger tests.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Track data source, as-of timestamp, revision, licence and adjustment conventions; distribute synthetic fixtures only unless redistribution is explicitly permitted. Do not present backtests as expected returns.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Debits/credits balance per currency and event replay is idempotent.
- [x] Missing as-of FX rate blocks NAV; no silent zero conversion.
- [x] Realised plus unrealised P&L and flows reconcile to NAV change within rounding.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replay GBP, USD and EUR assets, dividend and FX conversion; reconcile end-of-day NAV.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.bankofengland.co.uk/boeapps/database/Help.asp

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
