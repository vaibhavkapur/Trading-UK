# UK Government Bond Analytics Engine — Implementation Plan

**Project:** 20/30 · **Repository:** `trading-uk/uk-government-bond-analytics-engine`  
**Status:** Implemented (offline prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Price conventional UK gilts, construct GBP yield curves and calculate interest-rate risk using official or permitted historical inputs.

**Suggested stack:** Python, QuantLib, scipy, pandas, FastAPI, Streamlit.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Gilt reference data and cash-flow schedule builder
- Clean/dirty price, accrued interest, yield-to-maturity solver
- Curve interpolation/bootstrap and duration, convexity, DV01
- Scenario engine and portfolio sensitivity dashboard

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
uk-government-bond-analytics-engine/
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
- [x] Import DMO gilt metadata and historical permitted data; implement date/day-count and settlement convention fixtures.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Created synthetic DMO-schema gilt metadata (`fixtures/dmo_gilts_synthetic.json`), England & Wales bank holiday schedule (`fixtures/uk_bank_holidays.json`), and typed engine configuration (`configs/default.json`, `config.py`). Implemented `UKLondonCalendar` (T+1 settlement, Following adjustment, 7-business-day ex-dividend dates), `conventions.py` (`ACT/ACT_ICMA`, `ACT/365F`, `ACT/ACT_ISDA`, exact `Decimal` rounding), frozen domain contracts (`models.py`), and fail-closed controls (`validation.py` rejecting stale snapshots and index-linked gilts). Verified in `tests/test_calendar_and_conventions.py`.

### Phase 2: Core implementation
- [x] Build conventional fixed-rate gilt cash flows, clean/dirty price and yield inversion; cross-check with QuantLib.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Implemented `pricing/schedule.py` (regular and irregular short/long first coupon DMO Act/Act ICMA schedules) and `pricing/bond_pricer.py` (cum-dividend and negative ex-dividend accrued interest, DMO price-from-yield, safeguarded Newton-Raphson YTM solver, Macaulay/Modified duration, convexity, and central finite-difference DV01 verification). Added `benchmarks/quantlib_crosscheck.py` with both offline QuantLib-aligned reference benchmarks (`fixtures/quantlib_reference_benchmarks.json`) and optional live `QuantLib.FixedRateBond` cross-check. Verified in `tests/test_gilt_pricing_and_risk.py` and `tests/test_portfolio_benchmarks_and_api.py`.

### Phase 3: Reliability and domain controls
- [x] Construct a curve using clearly defined instruments or BoE published curve series; stress parallel and key-rate shifts.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Implemented pure-Python `curve/interpolation.py` (`linear_zero`, `log_linear_df`, $C^2$ `cubic_spline_zero`), `curve/yield_curve.py` (BoE-format GBP nominal zero curve, discount factors, forwards, par yields, curve-based gilt valuation, Z-spread solver, parallel shifts, and Ho 1992 tent-weight key-rate shifts), and `curve/bootstrap.py` (sequential bootstrap from UK Treasury bills and conventional gilts). Verified partition-of-unity KRDV01 reconciliation, bootstrap repricing accuracy, and failure-path controls in `tests/test_curve_and_stressing.py`.

### Phase 4: Integration, reporting and demo
- [x] Publish scenario dashboard; document separate treatment needed for index-linked gilts and data reuse restrictions.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Implementation notes:* Implemented `portfolio/analytics.py` (`Decimal` multi-gilt valuation, weighted duration/convexity, KRDV01 ladder, and DV01/concentration/±25bp loss limit controls), `portfolio/scenarios.py` (±25bp parallel, ±100bp, Bear Steepener, Bull Flattener, 2s10s30s Butterfly, and localized 10Y/30Y key-rate stresses with 2nd-order Taylor decomposition), transport-agnostic `api/handlers.py` powering both stdlib HTTP and optional FastAPI, `dashboard/terminal.py` + optional `dashboard/streamlit_app.py`, `service.py` (correlation-ID audit envelopes), `cli.py`, `scripts/demo.py`, and full documentation (`README.md`, `docs/architecture.md`, `docs/assumptions.md`, `docs/runbook.md`) explicitly detailing index-linked gilt separate treatment and DMO/BoE licensing restrictions. Verified in `tests/test_portfolio_benchmarks_and_api.py`.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Track data source, as-of timestamp, revision, licence and adjustment conventions; distribute synthetic fixtures only unless redistribution is explicitly permitted. Do not present backtests as expected returns.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Price/yield round trip matches tolerance on reference fixtures.
- [x] Coupon date and accrued interest boundaries match independent calculations.
- [x] Positive yield shift lowers fixed-rate bond value; DV01 agrees with finite difference.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Price three synthetic gilts and show portfolio P&L under ±25bp curve shifts.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.dmo.gov.uk/data/
- https://www.dmo.gov.uk/data/gilt-market/historical-prices-and-yields/
- https://www.bankofengland.co.uk/statistics/yield-curves

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
