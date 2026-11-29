# FTSE 100 Quantitative Trading Engine — Implementation Plan

**Project:** 16/30 · **Repository:** `trading-uk/ftse-100-quantitative-trading-engine`  
**Status:** Implemented (Offline Prototype Verified) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Research and backtest a long-only systematic UK large-cap strategy, with realistic costs and point-in-time index membership.

**Suggested stack:** Python, pandas/Polars, NumPy, DuckDB, vectorbt optional, pytest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Point-in-time universe and corporate-action-aware price store
- Momentum and trend signal pipeline with lagged features
- Portfolio construction and event-based fill simulator
- Performance analytics and walk-forward experiment registry

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
ftse-100-quantitative-trading-engine/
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
- [x] Create synthetic FTSE-like universe and import permitted data with membership effective dates, dividends and splits.
- [x] Add automated tests and update the implementation notes for this milestone.

> **Phase 1 notes:** Implemented deterministic synthetic FTSE-like generator (`src/ftse_quant/data/synthetic.py`, 24 UK large-cap names, 1,286 LSE sessions, 225 corporate actions including 3 splits, cash dividends, quarterly index changes, and 2 delistings), strict `as_of_date` SQLite `PointInTimeStore` (`src/ftse_quant/data/store.py`), and structural/freshness validator (`src/ftse_quant/data/validation.py`). Verified by `tests/test_data_and_pit.py`.

### Phase 2: Core implementation
- [x] Implement momentum/trend baselines and next-session execution; model spreads, fees and applicable transaction taxes as configurable assumptions.
- [x] Add automated tests and update the implementation notes for this milestone.

> **Phase 2 notes:** Implemented strictly causal lagged `SignalPipeline` (`momentum`, `trend`, `momentum_trend`, `equal_weight`), constrained long-only `PortfolioConstructor`, exact-`Decimal` UK cost model (`execution/costs.py`: asymmetric half-spread, commission + GBP min fee, 50 bps SDRT on qualifying UK buys, £1 PTM levy > £10k), and `EventFillSimulator` (`execution/simulator.py`) executing `t` close signals at `t+1` open with £0.00 accounting discrepancy. Verified by `tests/test_anti_lookahead.py` and `tests/test_execution_and_costs.py`.

### Phase 3: Reliability and domain controls
- [x] Run chronological train/validation/test and walk-forward analysis with benchmark and sensitivity to costs.
- [x] Add automated tests and update the implementation notes for this milestone.

> **Phase 3 notes:** Implemented `RiskControlEngine` (stale-data guard, no-shorting, max order notional, max position weight, max daily turnover), `ExecutionReconciler` (venue fill reconciliation required before ambiguous order retry), secret redaction, chronological train/val/test split, 7-fold walk-forward analysis, and 4-regime cost sensitivity (`analytics/walk_forward.py`). Verified by `tests/test_controls_and_reliability.py` and `tests/test_walk_forward_and_integration.py`.

### Phase 4: Integration, reporting and demo
- [x] Publish reproducible reports, experiment manifests, drawdown and turnover analysis; no claim of profitable performance.
- [x] Add automated tests and update the implementation notes for this milestone.

> **Phase 4 notes:** Implemented `ExperimentRegistry` (`analytics/registry.py`) publishing `manifest.json`, `report.md`, `equity_curve.csv`, `trades.csv`, and `registry_index.jsonl` with explicit synthetic research disclaimer, correlation IDs, config/dataset hashes, and environment metadata; added one-command demo (`scripts/run_demo.sh`), test runner (`scripts/run_tests.sh`), CI workflow (`.github/workflows/ci.yml`), and full documentation (`README.md`, `docs/`).

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Track data source, as-of timestamp, revision, licence and adjustment conventions; distribute synthetic fixtures only unless redistribution is explicitly permitted. Do not present backtests as expected returns.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Future price perturbation cannot change earlier signals.
- [x] Delisted names remain in historical universe; split adjustment preserves value.
- [x] Zero cost and high cost runs reconcile P&L and turnover.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Run a one-command synthetic backtest comparing momentum and equal-weight benchmarks.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.lseg.com/en/ftse-russell/index-resources/indices-subscribe-data

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
