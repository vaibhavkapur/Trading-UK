# FTSE 250 Statistical Arbitrage Engine — Implementation Plan

**Project:** 17/30 · **Repository:** `trading-uk/ftse-250-statistical-arbitrage-engine`  
**Status:** Implemented (Offline Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Research market-neutral pairs strategies in UK mid-cap equities with liquidity, borrow availability and transaction cost constraints.

**Suggested stack:** Python, statsmodels, NumPy, pandas, DuckDB, pytest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Point-in-time universe and liquidity filters
- Training-window pair selection, cointegration and hedge-ratio estimation
- Spread z-score and entry/exit state machine
- Two-leg fill simulator, borrow and risk model

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
ftse-250-statistical-arbitrage-engine/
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
- [x] Generate correlated and uncorrelated synthetic equities; build aligned historical data with corporate actions.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Select pairs on training data only; estimate hedge ratio and z-score with rolling windows; enforce liquidity and borrow filters.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Backtest both legs with execution delay, partial fills, borrow cost and exposure caps; compare with a no-trade baseline.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Perform walk-forward tests, multiple-testing sensitivity and regime-break stress; publish failed as well as successful experiments.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Track data source, as-of timestamp, revision, licence and adjustment conventions; distribute synthetic fixtures only unless redistribution is explicitly permitted. Do not present backtests as expected returns.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] No future observations in pair selection or z-score.
- [x] A missing borrow locate or illiquid leg blocks opening a pair.
- [x] Partial fill creates leg-risk alert and deterministic recovery.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replay a synthetic cointegrated pair and a regime break; demonstrate how risk controls reduce exposure.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.lseg.com/en/ftse-russell/index-resources/indices-subscribe-data

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
