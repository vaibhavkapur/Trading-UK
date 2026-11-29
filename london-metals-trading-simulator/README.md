# London Metals Trading Simulator

An offline-first, simplified LME-inspired metals forward market discrete-event simulator featuring prompt-date calendar validation, exact `Decimal` lot-to-tonne accounting, deterministic forward curves and L2 order-book depth, calendar-spread legging detection, pre-trade controls, and contango/backwardation/margin-shock stress analytics.

> **Disclaimer:** This project is an original, standalone engineering prototype using **synthetic data only**. It is **not exchange-certified**, does not connect to LME or any brokerage, and must not be treated as live trading software or expected returns.

## Architecture

```mermaid
flowchart LR
    FIX["fixtures/*.json\n(Contracts, Holidays, Replay)"] --> CAL["PromptCalendar &\nContractRegistry"]
    CFG["configs/*.json\n(Limits, Carry, Stress)"] --> SIM["DiscreteEventSimulator\n(Deterministic Event Queue)"]
    CAL --> MKT["SyntheticMarketGenerator\n(Forward Curves & L2 Depth)"]
    CAL --> CTL["PreTradeController\n(Stale, Prompt, Qty, Limits, Dedup)"]
    MKT --> SIM
    CTL --> SIM
    SIM --> LED["PortfolioLedger\n(Maturity Buckets, Cash, Carry, IM)"]
    LED --> ANA["Curve Risk & Stress\nAnalytics Engine"]
    SIM --> STORE["AnalyticsStore\n(DuckDB optional / SQLite fallback)"]
    ANA --> STORE
    ANA --> CLI["CLI & Reports\n(Terminal / JSON)"]
```

See [docs/architecture.md](docs/architecture.md), [docs/assumptions_and_data_rights.md](docs/assumptions_and_data_rights.md), and [docs/runbook.md](docs/runbook.md) for full details.

## Key Capabilities

- **Synthetic Metal Contracts & Lot Sizing:** `CU_SYN` (25 t/lot), `AL_SYN` (25 t/lot), and `NI_SYN` (6 t/lot) with exact `Decimal` arithmetic (`ROUND_HALF_EVEN` for USD) and explicit `STRICT`, `ROUND_DOWN`, and `ROUND_HALF_UP` tonnage-to-lot conversion.
- **LME-Inspired Prompt-Date Calendar:** Enforces London synthetic business days, Cash (T+2), daily prompts out to 3M, weekly Wednesdays (3M–6M), and 3rd Wednesdays (6M–15M); rejects weekends, holidays, and non-prompt dates.
- **Deterministic Forward Curves & Depth:** Seeded forward-curve and L2 order-book generator with reconciled signed spread convention (`spread = mid(far) - mid(near)`: positive in contango, negative in backwardation).
- **Outright & Calendar-Spread Simulation with Legging Controls:** Executes `BORROW` and `LEND` spreads leg-by-leg; partial fills create separate `(symbol, prompt_date)` maturity exposures and trigger `PARTIAL_SPREAD_LEG_IMBALANCE` alerts with correlation IDs.
- **Reliability & Domain Controls:** Stale market-data checks, per-prompt net lot caps, gross metal caps, single-prompt concentration ratio limits, tick-alignment checks, and `client_order_id` reconciliation before ambiguous retries.
- **Stress Analytics & Dual-Backend SQL Store:** Evaluates contango, steep contango, backwardation squeeze, and adverse 2.5x margin shock scenarios; persists audit/analytics tables to DuckDB (when installed) or SQLite (zero-dependency fallback).

## Setup

Zero third-party packages are required for offline execution on Python 3.9+:

```bash
cd london-metals-trading-simulator

# Optional: install editable package with pytest and duckdb extras
pip install -e ".[dev,analytics]"
```

## Run Offline Demo (Single Command)

```bash
bash scripts/run_demo.sh
```

Optional JSON export and persistent DB file:

```bash
bash scripts/run_demo.sh --output-json /tmp/lme_demo_report.json --db /tmp/lme_demo.db
```

## Run Tests (Single Command)

```bash
bash scripts/run_tests.sh
```

Runs with `pytest` when installed, or falls back automatically to `python3 -m unittest discover`.

## Example Measured Demo Output

Captured on a clean checkout (`Apple Silicon macOS`, `Python 3.9.6`, zero external dependencies, SQLite fallback, workload = 9 discrete replay events + 4 stress scenarios):

```text
==================================================================================
LONDON METALS TRADING SIMULATOR (SYNTHETIC LME-INSPIRED OFFLINE DEMO)
Disclaimer: Simplified synthetic model. NOT exchange-certified / NOT live trading.
==================================================================================
Run ID: copper_forward_spread_and_recovery_demo | Config: v1.0.0 | Valuation Date: 2026-06-15 | Store: sqlite (7 fills, 3 alerts stored)

--- ORDER EXECUTION LOG ---
Order ID   Client ID              Kind     Sym     Status               Filled     Note
ORD-00001  ord-cu-outright-1      OUTRIGHT CU_SYN  FILLED               8/8        Outright order filled
ORD-00002  ord-cu-spread-1        SPREAD   CU_SYN  PARTIALLY_FILLED     N:10 F:4/10 Calendar spread (BORROW) partially filled: near=10/10 lots (2026-06-17), far=4/10 lots (2026-09-15)
ORD-00003  ord-cu-spread-1        SPREAD   CU_SYN  DUPLICATE_RECONCILED N:0 F:0/10 Reconciled duplicate client_order_id against ORD-00002
ORD-00004  ord-cu-bad-prompt      OUTRIGHT CU_SYN  REJECTED             0/2        INVALID_PROMPT_DATE: Rejected prompt date for CU_SYN: 2026-08-31 is a LONDON_SYNTHETIC bank holiday
ORD-00005  ord-al-outright-1      OUTRIGHT AL_SYN  FILLED               6/6        Outright order filled
ORD-00006  ord-cu-recovery-hedge  OUTRIGHT CU_SYN  FILLED               6/6        Outright order filled

--- ALERTS & CONTROLS ---
  [WARNING] ALT-00001 (PARTIAL_SPREAD_LEG_IMBALANCE) corr=corr-demo-002 @ 2026-06-15T09:02:00Z: Partial spread fill created separate maturity exposures on CU_SYN: near 2026-06-17 filled 10 lots vs far 2026-09-15 filled 4 lots (6 unhedged NEAR lots = 150t)
  [WARNING] ALT-00002 (DUPLICATE_ORDER_RECONCILED) corr=corr-demo-002-retry @ 2026-06-15T09:02:30Z: Blocked ambiguous retry for spread client_order_id='ord-cu-spread-1'; reconciled against prior order ORD-00002 (PARTIALLY_FILLED)
  [WARNING] ALT-00003 (INVALID_PROMPT_DATE) corr=corr-demo-003 @ 2026-06-15T09:03:00Z: Rejected prompt date for CU_SYN: 2026-08-31 is a LONDON_SYNTHETIC bank holiday

--- MATURITY & CURVE RISK EXPOSURE ---
  AL_SYN: net=-6 lots (-150t), gross=6 lots (150t), matched_spread=0 lots, outright_residual=6 lots, Cash->3M spread=-70.50 USD/t, parallel_delta=-150.00 USD/($1/t)
    Prompt 2026-09-15 (Cash+ 90d):   -6 lots (  -150t) | avg= 2512.00 | mark= 2533.50 | uPnL=  -3225.00 USD
  CU_SYN: net=+8 lots (+200t), gross=12 lots (300t), matched_spread=2 lots, outright_residual=8 lots, Cash->3M spread=-266.50 USD/t, parallel_delta=+200.00 USD/($1/t)
    Prompt 2026-06-17 (Cash+  0d):  +10 lots (  +250t) | avg= 9402.00 | mark= 9870.00 | uPnL=+117000.00 USD
    Prompt 2026-09-15 (Cash+ 90d):   -2 lots (   -50t) | avg= 9601.50 | mark= 9603.50 | uPnL=   -100.00 USD

--- LEDGER & RECONCILIATION SUMMARY ---
  Initial Cash: $5,000,000.00 | Cash Balance: $5,006,406.32 | Net Equity: $5,120,081.32
  Realized PnL: $+6,775.00 | Unrealized PnL: $+113,675.00 | Carry Accrual: $-368.68
  Initial Margin: $246,796.15 | Utilization: 4.82% | Reconciled: True (diff=$0.00)

--- SCENARIO ANALYSIS (CONTANGO / BACKWARDATION / MARGIN SHOCK) ---
Scenario                 Regime           CU Cash     CU 3M   3M-Cash   dPnL (USD)  Carry (USD)     IM (USD)    Util Breach
contango_base            contango         9400.00   9527.00   +127.00   -110675.00    -10583.04    237902.29   4.76% no
steep_contango_carry     contango         9024.00   9281.00   +257.00   -182700.00    -11735.88    263815.99   5.36% no
backwardation_squeeze    backwardation   10152.00   9817.00   -335.00    +51350.00    -11623.01    380090.31   7.37% no
margin_shock_adverse     backwardation    8272.00   8061.00   -211.00   -261400.00     -3956.18    517344.27  10.66% no
==================================================================================
Elapsed wall time: 6.16 ms
```

## Limitations

- Simplified prompt-date rules (no US USD-settlement holiday cross-checks, no 27M–123M far-curve grid).
- Linear synthetic curve interpolation and simplified flat/spread-offset margin model (not LME Clear SPAN/VaR).
- No physical warrant matching, ring pricing discovery, or live FIX/exchange connectivity.
- See [docs/assumptions_and_data_rights.md](docs/assumptions_and_data_rights.md) for full assumptions and data rights.

## Project Layout

```text
london-metals-trading-simulator/
├── configs/                   # Safe offline simulation & stress scenario configs
├── docs/                      # Architecture, assumptions/data rights, runbook
├── fixtures/                  # Synthetic contracts, London holidays, copper spread replay, manifest
├── scripts/                   # run_demo.sh, run_tests.sh, generate_fixtures.py
├── src/lme_sim/               # Domain logic, discrete-event simulator, analytics, storage, CLI
├── tests/                     # Unit, failure-mode, integration, and replay tests
├── plan.md                    # Implementation plan & completed milestone notes
├── pyproject.toml             # Package metadata (stdlib core + optional duckdb/pytest)
└── README.md
```

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Data Rights](docs/assumptions_and_data_rights.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/london-metals-trading-simulator.yml)
