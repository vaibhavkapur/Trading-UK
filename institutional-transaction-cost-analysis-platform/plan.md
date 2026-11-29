# Institutional Transaction Cost Analysis Platform — Implementation Plan

**Project:** 26/30 · **Repository:** `trading-uk/institutional-transaction-cost-analysis-platform`  
**Status:** Implemented · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Measure implementation shortfall, execution quality and venue/broker costs using synthetic or authorised parent/child orders and market data.

**Suggested stack:** Python, DuckDB, Polars, FastAPI, Streamlit, pytest.

**Dependencies:** Project 25 or 29 event output optional.

## 2. Scope and architecture

- Parent/child execution schema and as-of quote alignment
- Arrival price, VWAP, TWAP and close benchmarks
- Signed slippage, explicit fees, opportunity cost and FX conversion
- Interactive breakdowns and reproducible report exports

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
institutional-transaction-cost-analysis-platform/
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
- [x] Generate orders and fills with timestamps and a market tape; normalize side, instrument, quantity and currency.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Compute side-aware benchmark slippage and implementation shortfall, including unfilled quantity and explicit costs; define reference prices.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Aggregate by strategy, venue, order size and market conditions; identify insufficient data rather than inventing benchmarks.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Build dashboard and golden-case reports; document sample-selection and causal limitations.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Treat the system as an educational institutional prototype; real venue connectivity, production control validation and regulatory applicability require separate review.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Buy and sell sign conventions verified using hand-calculated examples.
- [x] Future quotes cannot be used as arrival benchmarks.
- [x] Parent-child fills and fees aggregate without double-counting.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Compare two simulated execution schedules and show cost decomposition in basis points.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.fixtrading.org/standards/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
