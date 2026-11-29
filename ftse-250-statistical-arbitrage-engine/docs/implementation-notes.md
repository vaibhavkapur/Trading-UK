# Implementation Notes — Milestones 1–4

## Phase 1: Foundation and Contracts

- Implemented exact `Decimal` financial models (`GBP`, `GBX` minor-unit conversion, `ROUND_HALF_EVEN` quantizers) and dataset provenance contracts in `src/ftse250_statarb/models.py`.
- Built typed configuration loader with SHA-256 fingerprinting, live-mode blocking, and secret-key validation in `src/ftse250_statarb/config.py`.
- Implemented backwards split-and-dividend corporate-action adjustment (`src/ftse250_statarb/data/corporate_actions.py`) and deterministic synthetic FTSE 250 fixture generator (`src/ftse250_statarb/data/synthetic.py`) producing 12 UK mid-cap equities across 420 trading sessions with cointegrated pairs, uncorrelated random walks, a regime-break pair (`CRFT/DRVN`), an illiquid/no-locate pair (`HLTN/IVRY`), a 2-for-1 split (`ALBN`), cash dividends, index constituency changes (`KSTL` entry, `LNDR` exit), and a deterministic liquidity-drought session (`GRNT`, `2025-01-17`).
- Built `MarketDataStore` (`src/ftse250_statarb/data/store.py`) separating SQL persistence (`duckdb` when installed, `sqlite3` fallback) from domain logic.
- Verified with `tests/test_data_and_corporate_actions.py`.

## Phase 2: Core Implementation

- Implemented pure-Python OLS, Engle-Granger two-step ADF cointegration test with AIC lag selection and MacKinnon (2010) critical values/p-values, Ornstein-Uhlenbeck half-life estimation, Bonferroni and Benjamini-Hochberg multiple-testing adjustments, and optional `statsmodels` backend delegation in `src/ftse250_statarb/research/stats.py`.
- Implemented strictly training-window pair selection and causal trailing `[t-W, t-1]` rolling hedge-ratio and z-score estimation in `src/ftse250_statarb/research/selection.py`.
- Implemented point-in-time index constituency, ADV/spread liquidity, stale-data, borrow locate/fee, and exposure/drawdown gates in `src/ftse250_statarb/controls/filters.py`.
- Verified strict lookahead invariance (truncation + adversarial 10x future price mutation) and cointegration discrimination in `tests/test_no_lookahead_and_research.py`.

## Phase 3: Reliability and Domain Controls

- Implemented `TwoLegFillSimulator` (`src/ftse250_statarb/execution/simulator.py`) with ADV participation caps, half-spread + linear impact slippage, brokerage commission, UK `0.50%` SDRT on equity buys, explicit fill reconciliation prior to recovery, `LEG_RISK_ALERT` emission, and deterministic recovery policies (`unwind_excess` and `retry_then_unwind`).
- Implemented `PairsBacktestEngine` (`src/ftse250_statarb/backtest/engine.py`) with explicit pair state machine (`FLAT`, `PENDING_OPEN`, `OPEN_LONG_SPREAD`, `OPEN_SHORT_SPREAD`, `PENDING_CLOSE`, `HALTED`), `>= 1`-bar execution delay, corporate-action handling on live positions, daily short borrow accrual (`ACT/365`), causal post-stop regime-break pair halting, drawdown circuit breaker, correlation-ID audit trail, and no-trade baseline comparison.
- Verified borrow/liquidity/stale-data blocks, partial-fill leg-risk alerts, zero-fill short-leg flattening, and secret redaction in `tests/test_controls_and_leg_risk.py`.

## Phase 4: Integration, Reporting and Demo

- Implemented rolling out-of-sample walk-forward harness, multiple-testing sensitivity comparison (`none`, `benjamini_hochberg`, `bonferroni`), uncontrolled vs risk-controlled regime-break stress test, and transparent experiment registry publishing `PASSED`, `STRESS_CONTAINED`, `FAILED`, and `REJECTED` experiments in `src/ftse250_statarb/evaluation/experiments.py`.
- Added CLI (`src/ftse250_statarb/cli.py`), one-command offline demo (`scripts/run_demo.py`), one-command test runner (`scripts/run_tests.py`), GitHub Actions CI workflow (`.github/workflows/ci.yml`), and full documentation (`README.md`, `docs/`).
- Verified end-to-end integration, walk-forward isolation, regime-break risk reduction, and clean-checkout CLI execution in `tests/test_backtest_walkforward_and_stress.py`.
