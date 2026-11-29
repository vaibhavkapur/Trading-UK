# Hedge Fund Portfolio Risk Management System

Offline-first daily portfolio risk platform for a hypothetical UK multi-asset long/short hedge fund (`GBP` base currency, `Europe/London` valuation close). Provides exact GBP valuation reconciliation, gross/net/factor/FX/concentration exposure, historical and parametric VaR/Expected Shortfall, multi-asset stress testing (equity, GBP, and sovereign rate shocks), ADV liquidity proxies, out-of-sample VaR backtesting (Kupiec POF & Basel traffic light), risk limit monitoring, and a separately audited breach acknowledgement workflow.

> **Prototype Disclaimer:** This repository is an educational institutional engineering prototype running on 100% synthetic local fixtures. It does not connect to live brokers or paid market-data feeds, and is not production trading software or regulatory advice.

## Architecture

```mermaid
flowchart LR
    subgraph Fixtures["Offline Fixtures & Config"]
        POS["positions.json"]
        MKT["market_snapshot.json"]
        RET["historical_returns.csv"]
        STR["stress_scenarios.json"]
        CFG["default_risk_config.json"]
    end

    subgraph Core["Core Domain Engine (Pure Python >=3.9)"]
        SNAP["snapshot.py\nGBP Decimal Valuation\n& Data Quality Gates"]
        EXP["exposure.py\nGross/Net, Factor,\nFX & Concentration"]
        VAR["var_es.py\nHistorical & Parametric\nVaR/ES + Component VaR"]
        STX["stress.py\nStress Shocks &\nLiquidity Proxies"]
        BKT["backtest.py\nRolling VaR Backtest\n& Kupiec POF"]
        LIM["limits.py\nLimits & Breach\nEscalation"]
        REP["report.py\nJSON / Markdown /\nReconciliation"]
    end

    subgraph Transports["Persistence & Transports"]
        CLI["cli.py (hf-risk)"]
        DB["storage.py (SQLite Audit DB)"]
        API["api.py (Optional FastAPI)"]
        UI["dashboard.py (Optional Streamlit)"]
    end

    POS & MKT & CFG --> SNAP
    SNAP -->|COMPLETE / INCOMPLETE| EXP
    SNAP -->|BLOCKED| REP
    EXP --> LIM
    SNAP & RET --> VAR --> LIM
    SNAP & RET --> BKT --> REP
    SNAP & STR --> STX --> LIM
    EXP & VAR & STX & LIM --> REP
    REP --> CLI & DB & API & UI
    CLI & API -->|Separate Ack| DB
```

See [docs/architecture.md](docs/architecture.md), [docs/methodology.md](docs/methodology.md), and [docs/runbook.md](docs/runbook.md) for full design, mathematical formulas, and operational runbooks.

## Project Layout

```text
hedge-fund-portfolio-risk-management-system/
├── configs/
│   └── default_risk_config.json    # Risk limits, VaR/ES settings, data-quality gates
├── docs/
│   ├── architecture.md             # Module boundaries and transport separation
│   ├── methodology.md              # Valuation, VaR/ES, stress, backtesting & limitations
│   └── runbook.md                  # Daily run, blocked-report recovery & breach workflow
├── fixtures/
│   ├── generate_fixtures.py        # Deterministic synthetic fixture generator (seed=20260615)
│   ├── positions.json              # 12 multi-asset positions + GBP/USD/EUR cash balances
│   ├── market_snapshot.json        # Prices, FX to GBP, ADV, spreads, betas, duration, Greeks
│   ├── historical_returns.csv      # 260 trading days of correlated synthetic GBP returns
│   └── stress_scenarios.json       # Synthetic & historical equity, GBP, and rate shocks
├── scripts/
│   ├── run_demo.sh                 # One-command offline portfolio & failure/recovery demo
│   └── run_tests.sh                # One-command unit, reconciliation & failure test runner
├── src/hedge_fund_risk/            # Domain modules + CLI, SQLite store, optional API/UI
├── tests/                          # 22 unit, hand-calc reconciliation, replay & failure tests
├── plan.md
└── pyproject.toml
```

## Quick Start (Zero Secrets / Zero External Dependencies)

Core analytics and tests require only **Python 3.9+** (standard library).

### 1. Run the Automated Test Suite

```bash
./scripts/run_tests.sh
```

### 2. Run the Offline Portfolio Risk Demo

```bash
./scripts/run_demo.sh --output-dir artifacts/demo_output
```

The demo runs four end-to-end stages:
1. **Baseline Daily Risk Report:** Values the synthetic £24.72M UK multi-asset long/short fund, reconciles GBP NAV to £0.00, computes Historical & Parametric 95%/99% VaR/ES, runs 6 equity/GBP/rate stress scenarios, runs rolling VaR backtesting, and evaluates 8 risk limits.
2. **Separate Breach Acknowledgement:** Persists `OPEN` limit breaches to SQLite and records a separate audited CRO acknowledgement with rationale and remediation plan.
3. **Failure Drill (Missing FX):** Injects a missing `USD/GBP` FX quote and verifies the engine fails closed with `ReportStatus.BLOCKED` and itemized `MISSING_FX_RATE` errors.
4. **Recovery Verification:** Restores the `USD/GBP` FX quote and verifies clean recovery (`status=COMPLETE`, `reconciled=True`) under a fresh correlation ID.

### 3. Optional Transports

Install optional dependencies if you want to run the FastAPI service or Streamlit viewer:

```bash
python3 -m pip install -e ".[api,dashboard,dev]"
```

## Example Output (Measured Local Run)

Measured on macOS (Python 3.9.6, 12 synthetic multi-asset positions + 3 cash balances, 260 daily return observations, 6 stress scenarios, 140-day rolling VaR backtest):
- **Test suite:** `22` tests passed in `0.085s` (`./scripts/run_tests.sh`)
- **Offline demo output excerpt:**

```text
>>> STEP 1: Daily Multi-Asset Portfolio Risk Report (Equity, GBP & Rate Shocks)
==============================================================================
DAILY RISK REPORT | Thames Multi-Asset L/S Master Fund (Synthetic) | As-Of 2026-06-15
Status: COMPLETE | Correlation ID: DEMO-20260615-DAILY | Config: 1.0.0 (2431a4378aa03c34)
==============================================================================
NAV: £24,717,621.50 | Cash: £7,806,100.00 | Gross: £37,251,981.50 (1.51x) | Net: £16,911,521.50 (68.42%)
Non-GBP Net FX: £3,811,621.50 (15.42%) | Max Single Equity: 20.14% | Recon NAV Diff: £0.00
------------------------------------------------------------------------------
VaR / Expected Shortfall (1-Day, positive = loss):
  historical         95% -> VaR:    £396,029.47 ( 1.60%) | ES:    £532,186.17 ( 2.15%)
  parametric_normal  95% -> VaR:    £378,165.52 ( 1.53%) | ES:    £474,234.81 ( 1.92%)
  historical         99% -> VaR:    £565,493.78 ( 2.29%) | ES:    £751,793.96 ( 3.04%)
  parametric_normal  99% -> VaR:    £534,846.71 ( 2.16%) | ES:    £612,754.90 ( 2.48%)
------------------------------------------------------------------------------
Stress Scenarios (Market P&L + Stressed Liquidity Cost):
  STRESS_EQ_CRASH_15           -> Stressed P&L: -£3,894,048.21 (-15.75% NAV)
  STRESS_GBP_DEPRECIATION_10   -> Stressed P&L:    -£36,793.85 ( -0.15% NAV)
  STRESS_GBP_SURGE_10          -> Stressed P&L:   -£616,175.00 ( -2.49% NAV)
  STRESS_RATES_SHOCK_150BP     -> Stressed P&L: -£2,460,459.58 ( -9.95% NAV)
  STRESS_HIST_UK_GILT_2022     -> Stressed P&L: -£1,667,239.56 ( -6.75% NAV)
  STRESS_HIST_COVID_2020       -> Stressed P&L: -£4,458,494.47 (-18.04% NAV)
------------------------------------------------------------------------------
Backtest (99%, 140d): Exceptions=3 (exp 1.40) | Kupiec p=0.2382 | Basel Zone=AMBER
------------------------------------------------------------------------------
Risk Limits:
  [OK     ] LIM_GROSS_LEV           1.51x / hard   2.00x ( 75.4%) -> Head of Risk
  [WARNING] LIM_NET_EXP            68.42% / hard  80.00% ( 85.5%) -> Chief Investment Officer
  [WARNING] LIM_SINGLE_NAME_EQ     20.14% / hard  22.00% ( 91.5%) -> Portfolio Manager
  [OK     ] LIM_VAR_99_1D           2.29% / hard   3.50% ( 65.4%) -> Chief Risk Officer
  [OK     ] LIM_ES_99_1D            3.04% / hard   5.00% ( 60.8%) -> Chief Risk Officer
  [BREACH ] LIM_STRESS_WORST       18.04% / hard  12.00% (150.3%) -> Risk Committee
  [OK     ] LIM_FX_NON_GBP         15.42% / hard  45.00% ( 34.3%) -> Head of Treasury & FX
  [OK     ] LIM_ILLIQUID_5D         0.39% / hard  25.00% (  1.6%) -> Head of Trading
==============================================================================

>>> STEP 2: Breach Escalation & Separate Acknowledgement Workflow
Open escalation detected: BR-20260615-LIM_STRESS_WORST-26DDDF (Worst Stress Scenario Loss (% NAV), severity=BREACH, owner=Risk Committee)
Separately acknowledged: BR-20260615-LIM_STRESS_WORST-26DDDF -> status=ACKNOWLEDGED by J. Patel (Chief Risk Officer)

>>> STEP 3: Failure & Recovery Drill (Missing USD/GBP FX Rate Blocks Report)
Status: BLOCKED | Correlation ID: DEMO-20260615-FAULT-FX | Config: 1.0.0 (2431a4378aa03c34)
BLOCKED REASON: Blocked due to incomplete market data: missing_fx=['USD']
  [ERROR] MISSING_FX_RATE (CASH:USD): Missing FX rate to convert cash balance in USD to GBP.
  [ERROR] MISSING_FX_RATE (MSFT.US): Missing FX rate USD/GBP for position MSFT.US.
  [ERROR] MISSING_FX_RATE (NVDA.US): Missing FX rate USD/GBP for position NVDA.US.
  [ERROR] MISSING_FX_RATE (TSLA.US): Missing FX rate USD/GBP for position TSLA.US.
  [ERROR] MISSING_FX_RATE (UST_450_2034): Missing FX rate USD/GBP for position UST_450_2034.

>>> STEP 4: Recovery Verification (Restored USD/GBP FX Rate -> COMPLETE)
Recovery run DEMO-20260615-RECOVERY: status=COMPLETE | NAV=£24,717,621.50 | reconciled=True
```

## Key Limitations

- **Nonlinear Derivatives:** Linear variance-covariance VaR/ES does not capture option gamma, vega, or theta; stress scenarios use a second-order delta-gamma approximation for `UKX_DEC26_P8000`, which omits volatility-surface shifts. Nonlinear positions are explicitly flagged in `VarEsSummary.nonlinear_warnings` and `assumption_metadata`.
- **Distributional & Liquidity Assumptions:** Parametric Normal VaR/ES understates fat tails and correlation breakdown; ADV days-to-liquidate proxies assume fixed participation rates that deteriorate during market stress.
- **Offline Synthetic Data:** All prices, FX quotes, and return histories in `fixtures/` are synthetically generated (`fixtures/generate_fixtures.py`).

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Methodology](docs/methodology.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/hedge-fund-portfolio-risk-management-system.yml)
