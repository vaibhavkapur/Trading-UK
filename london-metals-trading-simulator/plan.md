# London Metals Trading Simulator — Implementation Plan

**Project:** 23/30 · **Repository:** `trading-uk/london-metals-trading-simulator`  
**Status:** Implemented (Offline Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Model a simplified LME-inspired metals forward market with prompt dates, lot sizes and inventory risk; avoid claiming exchange-certified behaviour.

**Suggested stack:** Python or Rust, DuckDB, discrete-event simulator, pytest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Metal contract metadata, prompt dates, currency and tonnes per lot
- Synthetic bid/ask and forward-curve generator
- Order/fill simulator and inventory/carry exposure ledger
- Calendar spread and stress analytics

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
london-metals-trading-simulator/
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
- [x] Define synthetic copper/aluminium contracts and prompt-date calendar; verify actual contract specs before adding exchange-specific data.
  - *Implementation notes:* Added `src/lme_sim/types.py`, `src/lme_sim/contracts.py`, `src/lme_sim/calendar.py`, and synthetic fixtures (`fixtures/contracts.json`, `fixtures/holidays.json`, `fixtures/manifest.json`) for `CU_SYN` (25 t/lot), `AL_SYN` (25 t/lot), and `NI_SYN` (6 t/lot) with `exchange_certified=False` enforcement and Cash/daily/weekly/3rd-Wednesday prompt validation.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Covered in `tests/test_contracts_and_calendar.py`.

### Phase 2: Core implementation
- [x] Generate deterministic forward curves and depth; implement lot-size rounding and cash/position bookkeeping.
  - *Implementation notes:* Added `src/lme_sim/market.py` (seeded forward curve + L2 order book with signed `far - near` spread convention) and `src/lme_sim/ledger.py` (exact `Decimal` maturity buckets, realized/unrealized PnL, carry accrual, spread-offset initial margin, and reconciliation).
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Covered in `tests/test_market_and_ledger.py`.

### Phase 3: Reliability and domain controls
- [x] Simulate outright and calendar-spread trades, partial fills, carry assumptions and concentration limits.
  - *Implementation notes:* Added `src/lme_sim/controls.py` (stale-data checks, tick alignment, per-prompt net lot caps, gross metal caps, single-prompt concentration ratio, and `client_order_id` deduplication/reconciliation) and `src/lme_sim/engine.py` (discrete-event priority queue with leg-by-leg spread execution and `PARTIAL_SPREAD_LEG_IMBALANCE` alerts).
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Covered in `tests/test_engine_and_controls.py`.

### Phase 4: Integration, reporting and demo
- [x] Publish scenario analysis for contango/backwardation and margin shocks; document simplifications and data rights.
  - *Implementation notes:* Added `src/lme_sim/analytics.py`, `src/lme_sim/storage.py` (DuckDB optional / SQLite fallback), `src/lme_sim/reporting.py`, `src/lme_sim/cli.py`, `configs/stress_scenarios.json`, `scripts/run_demo.sh`, `scripts/run_tests.sh`, `.github/workflows/ci.yml`, `README.md`, and `docs/`.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Covered in `tests/test_analytics_and_storage.py` and `tests/test_integration_replay.py`.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Track data source, as-of timestamp, revision, licence and adjustment conventions; distribute synthetic fixtures only unless redistribution is explicitly permitted. Do not present backtests as expected returns.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Lot-to-tonne conversion and curve spread signs reconcile.
- [x] Invalid prompt date or contract quantity rejected.
- [x] Partial spread fill creates separate maturity exposures and alert.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replay a synthetic copper forward spread and show inventory and curve-risk impact.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.lme.com/en/Metals

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
