# FTSE 250 Statistical Arbitrage Engine

> **Engineering Prototype Notice:** This repository is a reproducible offline research and simulation prototype for UK mid-cap (FTSE 250 style) market-neutral pairs trading. It runs exclusively on synthetic fixtures by default, has no live-broker connectivity, and **simulation results are engineering diagnostics — never expected returns**.

## Overview

The engine models the full lifecycle of a UK mid-cap statistical arbitrage workflow with strict temporal hygiene, exact monetary accounting, and explicit failure-mode controls:

- **Point-in-Time Universe & Corporate Actions:** Index constituency intervals (entries/exits with zero survivorship bias), backwards split-and-dividend total-return price adjustment for research, raw GBP price preservation for fill simulation, and a SQL catalog (`duckdb` when installed, automatic `sqlite3` fallback).
- **Training-Only Pair Selection & Causal Signals:** Engle-Granger two-step cointegration (`statsmodels` when installed, deterministic pure-Python OLS + ADF + MacKinnon 2010 response-surface fallback), Ornstein-Uhlenbeck half-life filtering, Bonferroni / Benjamini-Hochberg multiple-testing sensitivity, and strictly causal trailing `[t-W, t-1]` rolling hedge ratios and z-scores.
- **Pre-Trade & Execution Controls:** Stale-data checks, ADV and bid-ask spread filters, securities-lending locate & borrow-fee caps, execution delay (`>= 1` bar), participation-capped partial fills, UK Stamp Duty Reserve Tax (`0.50%`) + commission + slippage, daily short borrow accrual (`ACT/365`), exposure caps, z-score stop-loss with causal regime-break halting, and portfolio drawdown circuit breakers.
- **Deterministic Leg-Risk Recovery:** Reconciles actual filled shares across both legs before any recovery action; raises `LEG_RISK_ALERT` with correlation ID and deterministically unwinds excess (or bounded retry then unwind) so no unhedged directional leg remains open.
- **Transparent Experiment Publishing:** Walk-forward multi-fold evaluation, uncontrolled vs risk-controlled regime-break stress tests, comparison against a zero-position no-trade baseline, and publication of failed and rejected experiments alongside successful ones.

## Architecture

```mermaid
flowchart TD
    F["Synthetic FTSE 250 Fixtures<br/>(bars, borrow, memberships, corp actions)"] --> S["MarketDataStore<br/>(DuckDB / SQLite SQL Catalog)"]
    S --> U["Point-in-Time Universe &<br/>Corporate Action Adjuster"]
    U --> R["Training-Window Research<br/>(OLS, Engle-Granger ADF, BH/Bonferroni)"]
    R --> Z["Causal Rolling Estimator<br/>(Trailing [t-W, t-1] beta & z-score)"]
    Z --> G["Pre-Trade Control Gates<br/>(Liquidity, Stale, Borrow Locate, Caps)"]
    G -->|Blocked| A["Correlation-ID Audit Log"]
    G -->|Allowed| SM["Spread Entry/Exit State Machine<br/>(FLAT, PENDING, OPEN, HALTED)"]
    SM -->|"Signal t -> Exec t+delay"| SIM["Two-Leg Fill Simulator<br/>(ADV Cap, UK SDRT, Spread/Impact)"]
    SIM -->|"Partial Fill Imbalance"| REC["Leg-Risk Reconciliation &<br/>Deterministic Recovery"]
    REC --> A
    SIM --> ACC["Exact Decimal Portfolio Ledger<br/>(MTM, Borrow Accrual, Drawdown Halt)"]
    ACC --> EV["Walk-Forward, Stress &<br/>Experiment Publisher"]
```

## Quickstart

### Zero-Dependency Offline Run (Python 3.9+)

No paid data feeds, API keys, or brokerage accounts are required.

```bash
# 1. Run the offline portfolio demo (pair selection, replay, stress test, walk-forward)
python3 scripts/run_demo.py

# 2. Run the full unit, integration, and replay test suite
python3 scripts/run_tests.py
```

### Optional Analytics & Test Stack

To run with `statsmodels`, `duckdb`, `numpy`, `pandas`, and `pytest` enabled:

```bash
pip install -e ".[analytics,dev]"
pytest -v
ftse250-statarb --config configs/default.json demo
```

To run the stress configuration or regenerate fixtures deterministically:

```bash
python3 scripts/run_demo.py --config configs/stress_regime_break.json demo
python3 scripts/generate_fixtures.py
```

## Measured Example Output

Measured on **Python 3.9.6**, **macOS-26.5.1-arm64 (`arm64`)**, SQL backend `sqlite3`, dataset `ftse250_synthetic_v1` (12 synthetic equities, 420 UK trading days, 5,040 bars, 5 corporate actions), config `1.0.0` (fingerprint `88ec87ebaade5900`), wall time **`0.1289s`**:

### 1. Multiple-Testing Sensitivity (Initial 160-Day Training Window)

| Method | Tested | Selected | Selected Pairs |
|---|---:|---:|---|
| `none` | 13 | 5 | `CRFT/DRVN`, `FNHV/GRNT`, `ALBN/BRMR`, `ALBN/DRVN`, `ALBN/CRFT` |
| `benjamini_hochberg` | 13 | 5 | `CRFT/DRVN`, `FNHV/GRNT`, `ALBN/BRMR`, `ALBN/DRVN`, `ALBN/CRFT` |
| `bonferroni` | 13 | 1 | `CRFT/DRVN` |

> Note: `HLTN/IVRY` passed statistical cointegration (`ADF p = 0.0067`, `BH adj_p = 0.0273`), but was **rejected** by liquidity and borrow filters (`HLTN` locate availability `35% < 80%`, borrow fee `420 bps > 250 bps`; `IVRY` 20d ADV `£434,284.56 < £1,500,000.00`, spread `69.84 bps > 35 bps`).

### 2. Stable Cointegrated Pairs Replay vs No-Trade Baseline (`2024-08-19` to `2025-08-28`)

- **Pairs:** `ALBN/BRMR`, `FNHV/GRNT` | **Trades:** `21` | **Win rate:** `76.2%`
- **Gross PnL:** `£22,367.57` | **Tx Costs (incl. 0.50% UK SDRT):** `£11,236.62` | **Borrow Costs:** `£73.89`
- **Net PnL:** `£11,057.06` vs **No-Trade Baseline:** `£0.00` (**Excess:** `£11,057.06`)
- **Max Drawdown:** `0.33%` | **Peak Gross Exposure:** `£206,436.59` | **Leg-Risk Alerts / Recoveries:** `1 / 1`

### 3. Regime-Break Stress Test (`CRFT/DRVN`, Break Date `2024-11-19`)

| Metric | Uncontrolled | Risk-Controlled | Control Impact |
|---|---:|---:|---:|
| Net PnL (GBP) | `£-35,296.29` | `£-4,401.58` | **`£+30,894.71`** |
| Max Drawdown (%) | `3.63%` | `0.55%` | **`-3.09 pp`** |
| Peak Gross Exposure (GBP) | `£108,116.75` | `£103,693.70` | `£4,423.05` |
| Avg Post-Break Gross Exposure (GBP) | `£70,002.29` | `£7,065.74` | **`-89.91%`** |
| Stop-Loss Exits / Regime-Break Halts | `0 / 0` | `2 / 1` | — |

### 4. Walk-Forward Multi-Fold Evaluation (4 Rolling Folds)

| Fold | Train Window | Test Window | Selected Pairs | Trades | Gross PnL | Costs+Borrow | Net PnL | Max DD | Leg-Risk |
|---:|---|---|---|---:|---:|---:|---:|---:|---:|
| 1 | `2024-01-02..2024-08-16` | `2024-08-19..2024-11-11` | `CRFT/DRVN`, `FNHV/GRNT`, `ALBN/BRMR`, `ALBN/DRVN`, `ALBN/CRFT` | 9 | `£1,904.19` | `£4,881.08` | `£-2,976.89` | `0.72%` | 0 |
| 2 | `2024-03-26..2024-11-11` | `2024-11-12..2025-02-06` | `ALBN/BRMR`, `FNHV/GRNT` | 6 | `£8,984.57` | `£3,129.44` | `£5,855.13` | `0.08%` | 1 |
| 3 | `2024-06-24..2025-02-06` | `2025-02-07..2025-05-06` | `ALBN/BRMR`, `FNHV/GRNT` | 5 | `£4,727.55` | `£2,745.84` | `£1,981.71` | `0.17%` | 0 |
| 4 | `2024-09-17..2025-05-06` | `2025-05-07..2025-07-30` | `FNHV/GRNT` | 2 | `£2,590.88` | `£1,083.45` | `£1,507.43` | `0.19%` | 0 |

- **Walk-Forward Aggregate:** Net PnL `£6,367.38` (Gross `£18,207.19`, Tx `£11,773.77`, Borrow `£66.04`) across 22 trades vs `£0.00` no-trade baseline. Fold 1's negative result (`£-2,976.89`, driven by spurious in-sample pairs and UK SDRT drag) is published transparently.

## Documented Failure & Recovery Scenarios

1. **Partial-Fill Leg Risk & Deterministic Recovery (`2025-01-17`, `FNHV/GRNT`):**
   - Signal forms on `2025-01-16` close (`z <= -2.0`), scheduled for `2025-01-17` open (`execution_delay_bars = 1`).
   - On `2025-01-17`, `GRNT` suffers a liquidity drought (ADV participation cap limits short fill to ~40% of target while long `FNHV` fills 100%).
   - Fill reconciliation detects imbalance `> 10%`, emits `LEG_RISK_ALERT` with correlation ID, deterministically unwinds excess `FNHV` shares to match `GRNT`'s filled ratio, records recovery slippage/costs, emits `LEG_RISK_RECOVERED`, and starts a post-incident cooldown.
2. **Structural Regime Break (`2024-11-19`, `CRFT/DRVN`):**
   - Pair passes training cointegration (`ADF p = 0.0031`), then undergoes structural divergence post-`2024-11-19`.
   - Risk-controlled execution triggers `z_stop_loss`, runs a causal trailing 60-day stationarity check, detects breakdown (`p > 0.15`), emits `REGIME_BREAK_PAIR_HALTED`, and cuts post-break average gross exposure by **89.91%** (`£70,002.29 -> £7,065.74`).
3. **Missing Borrow Locate / Illiquid Leg (`HLTN`, `IVRY`):**
   - `HLTN` missing locate (`UNAVAILABLE`) or `IVRY` low ADV / wide spread immediately blocks pair opening with structured `PAIR_OPEN_BLOCKED` audit events.

## Limitations

- **Synthetic Data Only:** Fixtures are generated via geometric Brownian motion + Ornstein-Uhlenbeck processes and do not capture real LSE order-book microstructure, auction imbalances, earnings gaps, or corporate M&A events.
- **Daily Bar Granularity:** Signals use daily close prices and fill at next-day open; intraday spread dynamics, VWAP slicing, and limit-order queue priority are not modeled.
- **Tax & Financing Simplifications:** UK SDRT (`0.50%`) is applied on equity `BUY` fills when enabled (institutional pairs desks often trade via swap/CFD or intermediary relief with different financing/margin schedules). Cash earns 0% interest in the no-trade baseline.
- **No Production Broker Adapter:** Live order routing is explicitly blocked in `config.py`.

## Documentation

- [Architecture](docs/architecture.md)
- [Assumptions & Numerical Tolerances](docs/assumptions.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes (Phases 1–4)](docs/implementation-notes.md)
- [Project Plan](plan.md)
- [CI Workflow](../.github/workflows/ftse-250-statistical-arbitrage-engine.yml)
