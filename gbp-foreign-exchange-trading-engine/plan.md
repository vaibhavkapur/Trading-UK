# GBP Foreign Exchange Trading Engine — Implementation Plan

**Project:** 21/30 · **Repository:** `trading-uk/gbp-foreign-exchange-trading-engine`  
**Status:** Implemented (Offline Prototype Verified) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Research GBP/USD, EUR/GBP and GBP/JPY strategies in a spread-aware backtester and local FX paper simulator.

**Suggested stack:** Python, NumPy, pandas, DuckDB, FastAPI, optional OANDA practice adapter.

**Dependencies:** Project 5 optional; no external FX account required.

## 2. Scope and architecture

- FX quote/candle store with base/quote conventions and UTC timestamps
- Signal pipeline: trend and mean reversion baselines
- Bid/ask fill, spread, rollover, margin and GBP exposure model
- Walk-forward analytics and drawdown circuit breaker

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
gbp-foreign-exchange-trading-engine/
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
- [x] Load synthetic bid/ask data and optional permitted historical rates; explicitly distinguish reference rates from executable prices.
- [x] Add automated tests and update the implementation notes for this milestone.

> **Phase 1 notes:** Implemented canonical FX pair conventions, UTC-enforced `Decimal` models (`src/gbp_fx/models.py`), deterministic synthetic 4H bid/ask + synthetic BoE-style reference fixing + cross-quote fixture generator (`src/gbp_fx/data/synthetic.py`, hash `3d88ed3333d66dd8`, 9,396 executable rows with 3 deliberate missing-price gaps, 1,566 reference fixings), optional BoE IADB CSV importer unconditionally tagged `QuoteType.REFERENCE`, SQLite `FXQuoteStore` (`src/gbp_fx/data/store.py`) enforcing table- and schema-level separation between `EXECUTABLE` and `REFERENCE` quotes with strict `as_of_utc` filtering, and structural validation (`src/gbp_fx/data/validation.py`). Verified by `tests/test_phase1_data_and_rates.py`.

### Phase 2: Core implementation
- [x] Implement lagged signals and event-based execution, cross-rate conversions and configurable financing assumptions.
- [x] Add automated tests and update the implementation notes for this milestone.

> **Phase 2 notes:** Implemented exact-`Decimal` reciprocal bid/ask inversion, 4-orientation cross-rate triangulation, GBP conversion, and multi-pair currency exposure decomposition (`src/gbp_fx/rates.py`); strictly causal lagged `SignalPipeline` (`trend_following`, `mean_reversion`, `hybrid_regime` with inverse-volatility sizing in `src/gbp_fx/signals/pipeline.py`); configurable tom-next `RolloverModel` (`src/gbp_fx/execution/rollover.py`) with policy-rate differentials, broker financing markup, and Wednesday `3x` settlement; and event-based `LocalPaperFXBroker` + `FXBacktestSimulator` (`src/gbp_fx/execution/brokers.py`, `simulator.py`) executing bar `t` close signals at bar `t+1` open bid/ask quotes with exact `£0.00` cash reconciliation. Verified by `tests/test_phase2_signals_and_execution.py`.

### Phase 3: Reliability and domain controls
- [x] Backtest with widening spreads, rollover and session boundaries; apply volatility sizing and GBP exposure limits.
- [x] Add automated tests and update the implementation notes for this milestone.

> **Phase 3 notes:** Implemented `zoneinfo`-backed DST-aware FX calendar (`src/gbp_fx/calendar.py`) handling `Europe/London`, `America/New_York`, and `Asia/Tokyo` sessions, Friday-Sunday NY 17:00 weekend closures across US/UK DST mismatch weeks, and daily NY 17:00 rollover blackouts; `FXRiskControlEngine` (`src/gbp_fx/risk/controls.py`) enforcing reference-rate rejection, missing-price and stale-quote guards, session/rollover blackouts, single-pair/gross/net-currency GBP exposure caps, free margin buffers, and peak-to-trough drawdown circuit breaker (halting risk-increasing entries while allowing risk-reducing exits); `ExecutionReconciler` (`src/gbp_fx/execution/reconciler.py`) preventing duplicate fills after ambiguous timeouts; and recursive secret redaction (`src/gbp_fx/config.py`). Verified by `tests/test_phase3_controls_calendar_and_rollover.py`.

### Phase 4: Integration, reporting and demo
- [x] Compare strategies out of sample, generate cost sensitivity and optionally connect to an eligible practice account only.
- [x] Add automated tests and update the implementation notes for this milestone.

> **Phase 4 notes:** Implemented quantitative performance & spread/rollover attribution (`src/gbp_fx/analytics/metrics.py`), 4-fold chronological expanding walk-forward OOS comparison and 4-regime cost sensitivity sweep (`src/gbp_fx/analytics/walk_forward.py`), `ExperimentRegistry` (`src/gbp_fx/analytics/registry.py`) publishing `manifest.json`, `report.md`, `equity_curve.csv`, `trades.csv`, `currency_exposure.csv`, and `registry_index.jsonl`, practice-only `OandaPracticeAdapter` (hard-blocking live `api-fxtrade.oanda.com` host), read-only local HTTP API (`src/gbp_fx/api/server.py`), CLI (`src/gbp_fx/cli.py`), one-command demo (`scripts/run_demo.sh`), test runner (`scripts/run_tests.sh`), CI workflow (`.github/workflows/ci.yml`), and full documentation (`README.md`, `docs/`). Verified by `tests/test_phase4_walk_forward_brokers_and_integration.py`.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Track data source, as-of timestamp, revision, licence and adjustment conventions; distribute synthetic fixtures only unless redistribution is explicitly permitted. Do not present backtests as expected returns.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Reciprocal and cross-rate conversions are consistent within tolerance.
- [x] Spread and rollover reduce net returns as expected.
- [x] DST/session boundaries and missing prices prevent invalid fills.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replay GBP/USD and EUR/GBP through a local simulator and report currency-level exposure.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.bankofengland.co.uk/boeapps/database/Help.asp
- https://developer.oanda.com/rest-live-v20/development-guide/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
