# European Options Pricing Engine — Implementation Plan

**Project:** 22/30 · **Repository:** `trading-uk/european-options-pricing-engine`  
**Status:** Implemented (offline prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Implement pricing and Greeks for European-exercise options; start with synthetic UK/European equity or index option contracts, not all listed options.

**Suggested stack:** Python, NumPy, scipy, QuantLib, FastAPI, pytest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Contract metadata, expiry and exercise-style validation
- Black–Scholes–Merton and Black-76 for appropriate underlyings
- Implied-volatility solver, Greeks and volatility surface checks
- Scenario analysis and pricing API

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
european-options-pricing-engine/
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
- [x] Implement BSM with dividend yield, discounting and edge cases; separate futures options using Black-76.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Implemented `models.py`, `validation.py`, `pricing/bsm.py`, `pricing/black76.py`, and `pricing/dispatcher.py` with UTC expiry enforcement, explicit `EQUITY`/`EQUITY_INDEX` → BSM and `FUTURES` → Black-76 routing, `T=0` and `sigma=0` edge cases, and `Decimal` money rounding. Verified in `tests/test_contracts_and_validation.py` and `tests/test_pricing_bsm_black76.py`.

### Phase 2: Core implementation
- [x] Implement implied-volatility inversion with no-arbitrage bounds, Greeks and finite-difference verification.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Implemented `pricing/implied_vol.py` (exact BSM/Black-76 no-arbitrage bounds + Manaster–Koehler seeded safeguarded Newton-Raphson with Brent fallback) and `pricing/finite_diff.py` (central finite-difference Greek verification across delta, gamma, vega, theta, rho). Verified in `tests/test_implied_vol_and_greeks.py`.

### Phase 3: Reliability and domain controls
- [x] Build synthetic strike/expiry surface, interpolation and static-arbitrage diagnostics; reject unsupported exercise styles.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Implemented `surface/vol_surface.py` (total-variance interpolation across log-moneyness and expiry with extrapolation flags) and `surface/arbitrage.py` (put-call parity, strike monotonicity, butterfly convexity, and calendar total-variance checks), plus strict `EUROPEAN`-only exercise-style enforcement and stale-data guards. Verified in `tests/test_vol_surface_arbitrage.py` and `tests/test_contracts_and_validation.py`.

### Phase 4: Integration, reporting and demo
- [x] Add portfolio Greek aggregation and scenario dashboard; cross-check against QuantLib and publish benchmark fixtures.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Implemented `portfolio/aggregator.py` (multi-currency `Decimal` Greek aggregation and risk limit checks), `portfolio/scenarios.py` (2D spot × vol × horizon grid and ASCII dashboard), `benchmarks/quantlib_crosscheck.py` (live QuantLib adapter + `fixtures/quantlib_reference_benchmarks.json`), transport-agnostic `api/handlers.py` powering both stdlib HTTP and optional FastAPI apps, `cli.py`, and `scripts/demo.py`. Verified in `tests/test_portfolio_and_scenarios.py` and `tests/test_benchmarks_api_and_cli.py`.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Track data source, as-of timestamp, revision, licence and adjustment conventions; distribute synthetic fixtures only unless redistribution is explicitly permitted. Do not present backtests as expected returns.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Put-call parity and monotonicity hold for valid inputs.
- [x] IV round trip and analytic Greeks agree with numerical checks.
- [x] Expired and zero-volatility contracts have defined behaviour.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Price a synthetic option chain and display implied volatility and delta/vega sensitivity.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.quantlib.org/
- https://www.eurex.com/ex-en/markets

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
