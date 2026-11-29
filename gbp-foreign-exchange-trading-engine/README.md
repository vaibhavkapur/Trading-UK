# GBP Foreign Exchange Trading Engine

Offline-first research backtester and local spot FX paper simulator for **GBP/USD**, **EUR/GBP**, and **GBP/JPY**, featuring explicit executable vs. reference quote separation, DST-aware session and NY 17:00 rollover handling, exact `Decimal` cross-rate conversion and currency-level exposure tracking, volatility-targeted signal baselines, drawdown circuit breaker controls, walk-forward validation, and reproducible experiment manifests.

> **Simulation Disclaimer:** All included fixtures (`fixtures/synth_gbp_fx/`) and reported backtest outputs are 100% synthetic (`licence: SYNTHETIC-CC0-1.0`) for offline engineering verification and methodology demonstration. They are **not** live returns, **not** investment advice, and make **no claim of future profitability**.

---

## Key Capabilities

- **SQLite FX Quote & Reference Store (`src/gbp_fx/data/store.py`):** Stores UTC-timestamped 4-hour executable bid/ask candles (`executable_candles`) completely separate from indicative/fixing reference rates (`reference_rates`, e.g., Bank of England 16:00 London fixing CSVs). Enforces strict `as_of_utc` causal querying, provenance metadata (`source`, `revision`, `licence`), and missing-price gap tracking.
- **Cross-Rate & Currency Exposure Engine (`src/gbp_fx/rates.py`):** Exact `decimal.Decimal` (`ROUND_HALF_EVEN`) reciprocal bid/ask inversion (`bid(B/A) = 1/ask(A/B)`), 4-orientation triangular cross-rate derivation (`EUR/USD`, `USD/JPY`, `EUR/JPY`), GBP notional/P&L conversion, and net multi-pair currency-level exposure decomposition (`GBP`, `USD`, `EUR`, `JPY`).
- **DST-Aware FX Calendar & Rollover (`src/gbp_fx/calendar.py`, `src/gbp_fx/execution/rollover.py`):** Uses stdlib `zoneinfo` (`Europe/London`, `America/New_York`, `Asia/Tokyo`) to track Friday 17:00 NY to Sunday 17:00 NY weekend closures across US/UK DST shifts (including March/October mismatch weeks), daily NY 17:00 rollover blackouts, session-dependent spread widening, and configurable policy-rate differentials + broker financing markup + Wednesday `3x` weekend settlement rollover.
- **Strictly Causal Signals & Volatility Sizing (`src/gbp_fx/signals/pipeline.py`):** Lagged `trend_following` (dual EMA separation), `mean_reversion` (rolling z-score with hysteresis), and `hybrid_regime` baselines with inverse realized-volatility sizing capped by leverage and micro-lot rounding; bar `t` close signals execute at bar `t+1` open.
- **Local Paper FX Simulator & Operational Controls (`src/gbp_fx/execution/`, `src/gbp_fx/risk/`):** Bid/ask fills with exact `£0.00` cash reconciliation, FCA-style margin utilization, pre-trade risk gate (rejecting reference rates, missing quotes, stale quotes, weekend/rollover windows, and GBP/currency exposure breaches), drawdown circuit breaker (halting risk-increasing entries while allowing risk-reducing exits), correlation-ID `ExecutionReconciler` blocking blind retries after ambiguous timeouts, and an optional practice-only `OandaPracticeAdapter` (hard-blocking `api-fxtrade.oanda.com`).
- **Walk-Forward Analytics, Sensitivity & Read-Only API (`src/gbp_fx/analytics/`, `src/gbp_fx/api/`):** Chronological expanding-window out-of-sample walk-forward evaluation, 4-regime spread/slippage/rollover sensitivity sweep, reproducible report bundles (`manifest.json`, `report.md`, `equity_curve.csv`, `trades.csv`, `currency_exposure.csv`, `registry_index.jsonl`), and a zero-dependency local HTTP API (`/health`, `/summary`, `/exposure`).

---

## Architecture

```mermaid
flowchart LR
    FIX["Synthetic / Permitted Fixtures\n(Executable Bid/Ask + Reference Fixings)"] --> VAL["Data Validator\n(OHLC, Bid<=Ask, UTC)"]
    VAL --> STORE["SQLite FXQuoteStore\n(Executable vs Reference Separation)"]
    STORE --> RATES["Cross-Rate & Exposure Engine\n(Decimal Reciprocals & GBP Conversion)"]
    STORE --> SIG["Causal Signal Pipeline\n(Trend, Mean Reversion, Hybrid + Vol Sizing)"]
    CAL["DST FX Session Calendar\n(London, NY, Tokyo, NY 17:00 Rollover)"] --> RISK["FXRiskControlEngine\n(Stale, Ref-Rate, Session, Limits, DD Breaker)"]
    SIG --> RISK
    RISK --> RECON["ExecutionReconciler\n(Correlation IDs & Retry Guard)"]
    RECON --> BROKER["LocalPaperFXBroker (Default)\n[Optional: OandaPracticeAdapter]"]
    ROLL["RolloverModel\n(Rate Diff + Markup + Wed 3x)"] --> BROKER
    RATES --> BROKER
    BROKER --> ANA["Walk-Forward & Cost Sensitivity\n(OOS Comparison & Attribution)"]
    ANA --> REG["ExperimentRegistry & Read-Only API\n(Manifest JSON, CSVs, Markdown Report)"]
```

See [docs/architecture.md](docs/architecture.md), [docs/assumptions.md](docs/assumptions.md), and [docs/runbook.md](docs/runbook.md) for detailed design, accounting identities, tolerances, and operational recovery procedures.

---

## Quick Start (Zero External Dependencies)

Requires **Python 3.9+** (standard library only; `numpy`, `pandas`, `duckdb`, `fastapi`, and `pytest` are optional extras in `pyproject.toml`). Runs cleanly from a fresh checkout with no secrets, API keys, or external FX accounts.

### One-command offline demo

```bash
./scripts/run_demo.sh
```

### One-command test suite

```bash
./scripts/run_tests.sh
```

### Direct CLI usage

```bash
# Run tests directly via stdlib unittest (or pytest if installed)
PYTHONPATH=src python3 -m unittest discover -s tests -v

# Run a single strategy backtest
PYTHONPATH=src python3 -m gbp_fx backtest --config configs/default_gbp_fx.json --strategy hybrid_regime

# Run 4-fold chronological walk-forward out-of-sample evaluation
PYTHONPATH=src python3 -m gbp_fx walk-forward --config configs/default_gbp_fx.json --strategy hybrid_regime --folds 4

# Run spread, slippage & rollover cost sensitivity sweep
PYTHONPATH=src python3 -m gbp_fx sensitivity --config configs/default_gbp_fx.json --strategy hybrid_regime

# Start read-only local HTTP API (/health, /summary, /exposure)
PYTHONPATH=src python3 -m gbp_fx api --config configs/default_gbp_fx.json --port 8088

# Regenerate deterministic synthetic fixtures (seed=42)
python3 scripts/generate_fixtures.py
```

---

## Measured Example Output

Measured on **macOS-26.5.1-arm64 (Apple Silicon), Python 3.9.6**, executing `./scripts/run_demo.sh` against synthetic dataset hash `3d88ed3333d66dd8` (`configs/default_gbp_fx.json`, config hash `a7dfc3b8b6e467a4`, 9,396 executable 4H UTC bars across `GBP/USD`, `EUR/GBP`, `GBP/JPY` from `2023-01-02T00:00:00Z` to `2024-12-31T20:00:00Z` including 3 missing-price gaps and 1,566 non-executable reference fixings; demo runtime `36.51s`, 19 automated tests passing in `12.60s`):

```text
==============================================================================================
GBP FOREIGN EXCHANGE TRADING ENGINE — OFFLINE SYNTHETIC DEMO
==============================================================================================
Dataset Hash: 3d88ed3333d66dd8 | Config Hash: a7dfc3b8b6e467a4 | Licence: SYNTHETIC-CC0-1.0
Period (UTC): 2023-01-02T00:00:00Z -> 2024-12-31T20:00:00Z | Executable Bars: 9396 (missing gaps: 3) | Reference Fixings: 1566
Cross-Rate Consistency (50 snapshots): max EUR/USD err = 0.0480 bps | max USD/JPY err = 0.0358 bps

1) Strategy Comparison (GBP/USD, EUR/GBP, GBP/JPY — Retail Base Spread & Rollover)
Strategy             TotRet     CAGR     Vol  Sharpe    MaxDD Trades   SpreadGBP  RolloverGBP  Recon
----------------------------------------------------------------------------------------------
trend_following     55.52%  24.73% 13.58%    1.69  -9.43%   5983 £  3,735.06 £  -2,104.96     OK
mean_reversion      -6.49%  -3.30%  3.82%   -0.86 -10.12%   1118 £  1,284.81 £    -236.98     OK
hybrid_regime       27.16%  12.78%  8.64%    1.43  -6.48%   7077 £  5,190.21 £  -1,145.56     OK

2) Local FX Paper Simulator Replay (GBP/USD & EUR/GBP Currency-Level Exposure)
   Replay Window : 2023-01-02T00:00:00Z -> 2024-12-31T20:00:00Z (pairs: GBP/USD, EUR/GBP)
   Snapshot UTC  : 2023-05-08T04:00:00Z | Equity: £91,749.56 | Used Margin: £3,669.58 | Free Margin: £88,079.98
   Gross FX Exp  : £110,197.62 | Net GBP Exposure: £110,197.62 | Cash Discrepancy: £0.00
   Currency-Level Exposure Decomposition:
   Currency        Native Amount     GBP Equivalent
   ------------------------------------------------
   EUR               -105,000.00 £       -90,197.62
   GBP                110,197.62 £       110,197.62
   USD                -24,619.50 £       -20,000.00

3) Walk-Forward Out-of-Sample Comparison (4 Chronological Expanding Folds)
   trend_following   : Stitched OOS Ret= 39.60% | OOS Sharpe=  1.87 | OOS MaxDD= -9.40% | OOS Trades=4297
   mean_reversion    : Stitched OOS Ret=-25.80% | OOS Sharpe= -2.95 | OOS MaxDD=-27.07% | OOS Trades=2782
   hybrid_regime     : Stitched OOS Ret= 20.23% | OOS Sharpe=  1.66 | OOS MaxDD= -5.61% | OOS Trades=4673

4) Cost & Financing Sensitivity (hybrid_regime)
Regime               SpMult  Slip  Markup   TotRet  Sharpe   SpreadGBP  RolloverGBP  Recon
----------------------------------------------------------------------------------------------
zero_cost               0.0   0.0    0bps  36.59%    1.84 £      0.00 £       0.00     OK
institutional_tight     0.5  0.05   15bps  32.72%    1.67 £  2,364.42 £    -374.77     OK
retail_base             1.0  0.20   50bps  27.16%    1.43 £  5,190.21 £  -1,145.56     OK
stressed_wide           2.5  0.80  150bps   5.87%    0.37 £ 18,524.33 £  -3,063.74     OK

5) Operational Controls, DST/Session Guards & Failure/Recovery Scenario
   [BLOCKED] REFERENCE_RATE_NON_EXECUTABLE: Quote for GBP/USD from synthetic_boe_fixing_v1 is tagged REFERENCE; fills against indicative/reference rates are forbidden.
   [BLOCKED] WEEKEND_MARKET_CLOSED: FX market closed for weekend at 2024-03-16T14:00:00+00:00 (America/New_York DST-aware).
   [HALTED]  CIRCUIT_BREAKER_ACTIVE: Drawdown circuit breaker active; risk-increasing order BUY 25000 GBP/USD rejected.
   [TIMEOUT] Order fx-ord-20240612-GBPUSD-001: status=AMBIGUOUS_PENDING_RECON, blind_retry_allowed=False
   [RECON]   Reconciliation found existing venue fill VENUE-FX-7741 for fx-ord-20240612-GBPUSD-001; duplicate retry blocked. (allow_retry=False)
   [GUARD]   OANDA_PRACTICE_ONLY: Refusing non-practice OANDA host 'api-fxtrade.oanda.com'; live trading endpoints are explicitly blocked in this prototype.
```

---

## Project Layout

```text
gbp-foreign-exchange-trading-engine/
├── plan.md                         # Implementation plan, milestones & verification notes
├── README.md                       # Overview, architecture, measured output & run guide
├── pyproject.toml                  # Package metadata & optional extras
├── configs/                        # Safe offline simulation JSON configs (4 cost regimes)
├── fixtures/synth_gbp_fx/          # Deterministic synthetic 4H bid/ask, reference & cross fixtures
├── docs/                           # Architecture, modeling assumptions & operational runbook
├── scripts/                        # One-command demo, test runner & fixture generator
├── src/gbp_fx/                     # Domain models, calendar, rates, store, signals, execution, risk, analytics, api, cli
└── tests/                          # 19 unit, anti-lookahead, DST/rollover, control & integration tests
```

---

## Limitations

- **Synthetic data only:** Included fixtures are deterministically synthesized to verify FX mechanics, DST boundaries, spread/rollover sensitivity, and risk controls; they do not represent real historical spot FX returns.
- **4-hour bar granularity & flat market impact:** Fills execute at bar-open bid/ask quotes adjusted by session spread multipliers and configurable slippage pips without L2 order-book depth or latency simulation.
- **Static policy-rate schedule per run:** Interest-rate differentials in `CostAssumptions.annual_policy_rates` are static across a backtest window rather than time-varying central-bank rate curves.
- **Prototype scope:** Designed as an offline engineering prototype and optional practice-account demonstration; live brokerage execution hosts are explicitly blocked.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/gbp-foreign-exchange-trading-engine.yml)
