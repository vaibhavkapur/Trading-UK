# FTSE 100 Quantitative Trading Engine

Offline-first research and backtesting prototype for long-only systematic UK large-cap equity strategies, featuring point-in-time index membership, corporate-action-aware pricing, realistic UK transaction costs (spread, commission, SDRT, PTM levy), operational execution controls, walk-forward validation, and reproducible experiment manifests.

> **Simulation Disclaimer:** All included fixtures and reported backtest outputs are 100% synthetic (`licence: SYNTHETIC-CC0-1.0`) for engineering verification and methodology demonstration. They are **not** live returns, **not** investment advice, and make **no claim of future profitability**.

---

## Key Capabilities

- **Point-in-time universe & corporate-action store (`SQLite`):** Strict `as_of_date` SQL filtering across raw OHLCV bars, `[effective_from, effective_to)` index memberships (retaining delisted/demoted constituents historically to avoid survivorship bias), stock splits, reverse splits, cash dividends, and delistings.
- **Strictly causal signal pipeline:** Lagged cross-sectional momentum (`lookback=126`, `skip=10`), dual moving-average trend filter (`20/100`), combined `momentum_trend`, and point-in-time `equal_weight` benchmark computed solely from `trading_date <= signal_date`.
- **Event-based next-session fill simulator:** Signals evaluated at LSE close (`16:30 Europe/London`) execute at next-session LSE open (`08:00 Europe/London`). Uses exact `decimal.Decimal` (`ROUND_HALF_EVEN`) accounting for GBP cash, share holdings, cost basis, splits (with CREST-style cash-in-lieu for fractional consolidations), cash dividends, and delisting settlements.
- **Configurable UK equity cost model:** Asymmetric half-spread slippage, broker commission (bps + GBP minimum), UK Stamp Duty Reserve Tax (`0.50%` on qualifying UK equity buys only; exempt on sells and non-UK SDRT-exempt names), and Panel on Takeovers and Mergers (`PTM`) levy (`£1.00` on trades `> £10,000`).
- **Pre-trade controls & retry reconciliation:** Stale-data guard, no-shorting invariant, max single-order notional, single-position weight cap, daily turnover limit, secret redaction, and an `ExecutionReconciler` requiring venue fill reconciliation before any ambiguous order retry.
- **Validation & experiment registry:** Chronological train/validation/test split, expanding/rolling walk-forward analysis, multi-regime cost sensitivity sweep, and reproducible output bundles (`manifest.json`, `report.md`, `equity_curve.csv`, `trades.csv`, `registry_index.jsonl`).

---

## Architecture

```mermaid
flowchart LR
    FIX["Synthetic Fixtures\n(fixtures/synth_ftse100)"] --> VAL["Data Validator\n(OHLC, Actions, Provenance)"]
    VAL --> PIT["SQLite Point-in-Time Store\n(Strict as_of_date Queries)"]
    PIT --> SIG["Signal Pipeline\n(Lagged Momentum & Trend)"]
    SIG --> CON["Portfolio Constructor\n(Long-Only & Sector Caps)"]
    CON --> CTL["Risk Controls & Reconciler\n(Stale Guard, Limits, Idempotency)"]
    CTL --> SIM["Next-Session Fill Simulator\n(Decimal GBP, UK Costs, Splits/Divs)"]
    PIT --> SIM
    SIM --> ANA["Analytics & Walk-Forward\n(CAGR, Sharpe, DD, Cost Sensitivity)"]
    ANA --> REG["Experiment Registry\n(Manifest JSON, CSVs, Markdown Report)"]
```

See [docs/architecture.md](docs/architecture.md), [docs/assumptions.md](docs/assumptions.md), and [docs/runbook.md](docs/runbook.md) for detailed design, accounting identities, modeling assumptions, and operational procedures.

---

## Quick Start (Zero External Dependencies)

Requires **Python 3.9+** (standard library only; `pytest`, `numpy`, `pandas`, and `duckdb` are optional extras). Runs cleanly from a fresh checkout with no secrets, API keys, or brokerage accounts.

### One-command offline demo

```bash
./scripts/run_demo.sh
```

### One-command test suite

```bash
./scripts/run_tests.sh
```

Or invoke directly via Python:

```bash
# Run tests with stdlib unittest (or pytest if installed)
PYTHONPATH=src python3 -m unittest discover -s tests -v

# Run a single strategy backtest
PYTHONPATH=src python3 -m ftse_quant backtest --config configs/default_uk_base.json --strategy momentum_trend

# Run chronological walk-forward validation
PYTHONPATH=src python3 -m ftse_quant walk-forward --config configs/default_uk_base.json

# Run transaction cost sensitivity analysis
PYTHONPATH=src python3 -m ftse_quant sensitivity --config configs/default_uk_base.json

# Regenerate deterministic synthetic fixtures (seed=42)
python3 scripts/generate_fixtures.py
```

---

## Measured Example Output

Measured on **macOS-26.5.1-arm64 (Apple Silicon), Python 3.9.6**, executing `./scripts/run_demo.sh` against synthetic dataset hash `7ae4e5c0b79fa046` (24 synthetic UK large-cap names, 1,286 LSE sessions `2020-01-02` to `2024-12-31`, 225 corporate actions including 3 splits and 2 delistings, config hash `3ec8461fa938f9db`, total runtime `7.90s`):

```text
====================================================================================
FTSE 100 QUANTITATIVE TRADING ENGINE — OFFLINE SYNTHETIC DEMO
====================================================================================
Dataset Hash: 7ae4e5c0b79fa046 | Config Hash: 3ec8461fa938f9db
Period: 2020-01-02 -> 2024-12-31 (1286 LSE sessions)

1) Strategy Comparison (UK Base Cost Regime: 5 bps half-spread, 5 bps comm, 50 bps SDRT on buys, £1 PTM)
Strategy                    TotRet     CAGR      Vol   Sharpe     MaxDD   Turn/yr    AllInCost  Recon
--------------------------------------------------------------------------------------------------
momentum_trend              79.26%   12.12%   14.69%     0.85   -23.96%    710.3% £139,921.98     OK
momentum                    97.14%   14.23%   15.60%     0.93   -18.56%    583.2% £125,259.27     OK
trend                       44.93%    7.54%   14.96%     0.56   -26.86%    743.2% £130,413.89     OK
equal_weight_benchmark      26.44%    4.70%   15.91%     0.37   -32.17%     84.3% £ 21,084.51     OK

2) Cost Sensitivity (momentum_trend)
Regime                  TotRet     CAGR   Sharpe  ExplicitFee   SpreadCost   Discrep  Recon
------------------------------------------------------------------------------------------
zero_cost               92.62%   13.71%     0.96 £      0.00 £      0.00 £   0.00     OK
uk_institutional        80.62%   12.28%     0.87 £108,537.89 £ 10,051.31 £   0.00     OK
uk_base                 79.26%   12.12%     0.85 £119,831.38 £ 20,090.60 £   0.00     OK
high_cost               55.08%    8.98%     0.65 £171,684.49 £ 95,480.82 £   0.00     OK

3) Walk-Forward Out-of-Sample (7 chronological folds)
   Stitched OOS Strategy : Return=48.25%, CAGR=11.91%, Sharpe=0.78, MaxDD=-20.81%
   Stitched OOS Benchmark: Return=40.81%, CAGR=10.27%, Sharpe=0.68

4) Operational Controls & Failure/Recovery Scenario
   [BLOCKED] STALE_DATA_GUARD (SYN_CARL): Market data for SYN_CARL is stale by 442 calendar days (limit: 5).
   [TIMEOUT] Order recovery-f45e894d75ee-2024-01-03-SYN_ASTR-001: blind retry -> AMBIGUOUS_PENDING_RECON
   [RECONCILED] Reconciliation found existing fill VENUE-FILL-9001 for recovery-f45e894d75ee-2024-01-03-SYN_ASTR-001; duplicate retry blocked. (allow_retry=False)
```

---

## Project Layout

```text
ftse-100-quantitative-trading-engine/
├── plan.md                         # Implementation plan and milestone tracker
├── README.md                       # Overview, architecture, demo output & test guide
├── pyproject.toml                  # Package metadata & optional extras
├── configs/                        # Safe offline simulation JSON configs (zero/base/high cost)
├── fixtures/synth_ftse100/         # Deterministic synthetic FTSE-like CSV/JSON fixtures
├── docs/                           # Architecture, modeling assumptions & operational runbook
├── scripts/                        # One-command demo, test runner & fixture generator
├── src/ftse_quant/                 # Domain models, PIT store, signals, portfolio, simulator, analytics, CLI
└── tests/                          # 19 unit, anti-lookahead, accounting, control & integration tests
```

---

## Limitations

- **Synthetic data only:** Synthetic factor/regime series validate engineering correctness and cost sensitivity; they do not represent real historical FTSE 100 market returns.
- **No market-impact model or intraday liquidity slicing:** All fills settle at next-session open adjusted by configurable half-spread bps.
- **Long-only cash account:** No shorting, margin financing, or securities lending.
- **Ex-date dividend credit:** Cash dividends accrue on `ex_date` rather than `pay_date`.
- **Prototype scope:** Designed as a reproducible offline research engine, not a live production order-management service.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/ftse-100-quantitative-trading-engine.yml)
