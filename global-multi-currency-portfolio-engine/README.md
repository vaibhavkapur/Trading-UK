# Global Multi-Currency Portfolio Engine

**Project 24/30 (`Trading-UK`)** · **Status:** Implemented (Offline Prototype) · **Base Currency:** GBP

A deterministic, GBP-base multi-currency portfolio accounting engine featuring a per-currency balanced double-entry ledger, configurable FIFO / Average Cost lot accounting, T+N settlement tracking, corporate actions (splits and dividends with withholding tax), an as-of FX rate graph with multi-hop triangulation, exact local-vs-FX P&L attribution, daily reconciliation controls, SQLite/PostgreSQL persistence, and an offline HTML audit dashboard.

> **Scope disclaimer:** Reproducible engineering prototype running strictly on synthetic offline fixtures. Not a production brokerage, tax advisory, or live trading service.

---

## Architecture

```text
+-------------------------------------------------------------------------+
|                       Synthetic / Local Fixtures                        |
|   events.json | fx_rates.json | market_prices.json | custodian.json     |
+------------------------------------+------------------------------------+
                                     |
                                     v
+-------------------------------------------------------------------------+
|                    PortfolioEngine (Pure Domain Layer)                  |
|  - Exact Decimal arithmetic (ROUND_HALF_EVEN) & strict UTC timestamps   |
|  - Idempotent event replay with SHA-256 payload conflict detection      |
|  +---------------------------+   +-----------------------------------+  |
|  | DoubleEntryLedger         |   | LotAccountingBook                 |  |
|  | - Balanced per currency   |   | - Configurable FIFO / AVG COST    |  |
|  | - Settled vs Pending cash |   | - Stock splits (exact cost basis) |  |
|  +---------------------------+   +-----------------------------------+  |
|  +---------------------------+   +-----------------------------------+  |
|  | FxRateGraph & PriceStore  |   | Attribution & Reconciliation      |  |
|  | - Direct/Inverse/BFS hops |   | - Local Return vs FX Translation  |  |
|  | - Fail-closed stale check |   | - 5 EOD Controls + Custody Tie-Out|  |
|  +---------------------------+   +-----------------------------------+  |
+--------------------+------------------------------------+---------------+
                     |                                    |
                     v                                    v
     +-------------------------------+    +-------------------------------+
     | Storage Adapters              |    | Reporting & Transport         |
     | - SQLiteLedgerStore (stdlib)  |    | - Audit Pack (JSONL/JSON/CSV) |
     | - PostgreSQL DDL (schema.sql) |    | - Offline HTML Dashboard      |
     +-------------------------------+    | - Optional FastAPI REST API   |
                                          +-------------------------------+
```

See [docs/architecture.md](docs/architecture.md) for the Mermaid diagram, full chart of accounts, and mathematical proof of the P&L attribution bridge.

---

## Quick Start

No external dependencies, secrets, or network access are required. Requires **Python 3.9+**.

### 1. Run all unit, integration, failure-mode, and property-based tests
```bash
./scripts/run_tests.sh
```

### 2. Run the 5-day offline multi-currency demo and export the audit bundle
```bash
./scripts/run_demo.sh --output-dir artifacts/demo
```

To compare with Average Cost lot accounting:
```bash
./scripts/run_demo.sh --output-dir artifacts/demo-avg --cost-basis AVERAGE_COST
```

Optional extras (FastAPI, pytest, Hypothesis, psycopg):
```bash
pip install -e '.[api,dev]'
```

---

## Example Output (Measured Local Run)

**Workload:** 5-day multi-currency replay (`2026-01-05` to `2026-01-09`), 15 immutable events across GBP (`AZN.L`), USD (`AAPL` with 2-for-1 split & W-8BEN dividend), and EUR (`SAP.DE` with treaty WHT dividend), 22 double-entry journal entries (62 postings), 5 daily EOD NAV snapshots, FIFO vs Average Cost comparison, 5 reconciliation controls, missing-FX failure/recovery drill, SQLite export, and HTML dashboard generation.

**Measured environment:** Darwin 25.5.0 (`arm64`), Python 3.9.6, zero external packages (`unittest` + stdlib).
- **Test suite (`./scripts/run_tests.sh`):** 17 tests (including 60 randomized 3-day multi-currency property-based portfolios across GBP/USD/EUR/JPY) passed in **0.728 s**.
- **Offline demo (`./scripts/run_demo.sh`):** completed in **39.72 ms** with `Overall Reconciliation: PASSED`.

```text
==============================================================================
GLOBAL MULTI-CURRENCY PORTFOLIO ENGINE — OFFLINE DEMO (GBP BASE)
==============================================================================
Portfolio: UK-GLOBAL-DEMO-001 | Config: v1.0.0 | Method: FIFO | Events: 15 | Entries: 22
------------------------------------------------------------------------------
DAILY EOD NAV & ATTRIBUTION BRIDGE (GBP)
Date (UTC)      NAV (GBP)   Delta NAV       Flows   Local Ret   FX Effect    Resid
2026-01-05     100,937.30 +100,937.30 +100,000.00     +734.21     +203.09    +0.00
2026-01-06     102,127.88   +1,190.58       +0.00     +959.49     +231.09    +0.00
2026-01-07     103,118.34     +990.46       +0.00     +755.48     +234.99    +0.00
2026-01-08     104,185.03   +1,066.69       +0.00   +1,397.04     -330.36    +0.00
2026-01-09     110,030.59   +5,845.56   +5,000.00     +555.92     +289.64    +0.00
------------------------------------------------------------------------------
FINAL EOD CURRENCY BREAKDOWN (2026-01-09T17:00:00Z)
CCY     Settled Cash      Pending   Pos MV (Loc)     FX->GBP       Net GBP
EUR         8,143.00         0.00      22,560.00    0.854701     26,241.88
GBP        33,984.08     5,690.05      17,250.00    1.000000     56,924.13
USD        27,504.62         0.00       5,700.00    0.809061     26,864.58
------------------------------------------------------------------------------
OPEN POSITIONS (MARK-TO-MARKET)
Instrument CCY      Qty   Avg Cost     Price   Unreal (Loc)      MV (GBP)
AAPL       USD       50   105.0000    114.00        +450.00      4,611.65
AZN.L      GBP      150   110.0000    115.00        +750.00     17,250.00
SAP.DE     EUR      120   180.0000    188.00        +960.00     19,282.05
------------------------------------------------------------------------------
CUMULATIVE INCEPTION-TO-DATE P&L ATTRIBUTION (GBP)
  External Net Flows:              +105,000.00
  Local Realised Trading P&L:        +2,424.92
  Local Unrealised P&L:              +1,934.59
  Local Dividend Income (Gross):       +266.52
  Local Fees & Stamp Duty:             -170.01
  Local Withholding Tax:                -39.98
  FX Opening/Flow Translation:         +640.61
  FX Conversion Execution Spread:       -26.06
  FX x Local Return Interaction:         +0.00
  ---------------------------------------------
  Explained Closing NAV:            110,030.59
  Reported Closing NAV:             110,030.59
  Residual (within tol):                 +0.00 (True)
------------------------------------------------------------------------------
COST BASIS COMPARISON (FIFO vs AVERAGE_COST)
  FIFO         : USD Realised=+2,750.00 | USD Unrealised=+450.00 | Total NAV=110,030.59 GBP
  AVERAGE_COST : USD Realised=+2,583.33 | USD Unrealised=+616.67 | Total NAV=110,030.59 GBP
------------------------------------------------------------------------------
DAILY RECONCILIATION CONTROLS
  [PASS] double_entry_trial_balance: Balanced across 3 currencies (EUR, GBP, USD)
  [PASS] lot_to_ledger_cost_basis_tie_out: All 3 open instrument cost bases tie exactly between lots and ledger
  [PASS] nav_change_attribution_bridge: Delta NAV=5845.56 GBP, Explained=5845.56 GBP, Residual=0.00 (tol=0.02)
  [PASS] deterministic_idempotent_replay: Double-replayed 15 events -> identical digest b22aad03f4c837b9... and NAV 110030.59 GBP
  [PASS] external_custodian_tie_out: Matched custodian statement (SYNTHETIC_CUSTODIAN_EOD rev=stmt-20260109-final) for all cash currencies and 3 positions
------------------------------------------------------------------------------
FAILURE / RECOVERY DRILL (MISSING AS-OF FX RATE)
  1) Blocked:   No as-of FX rate path from JPY to GBP at 2026-01-09T17:00:00Z; NAV valuation blocked (silent zero conversion forbidden)
  2) Recovered: JPY 1,000,000 @ GBP/JPY 195.00 -> NAV = 5,128.21 GBP
```

---

## Failure & Recovery Scenarios Covered

1. **Missing as-of FX rate:** Valuation raises `MissingFxRateError` rather than silently converting to `0.00` GBP; recovers cleanly once an as-of direct or triangulated FX quote is ingested.
2. **Stale FX rate or stale market price:** Quotes older than `max_fx_staleness_hours` / `max_price_staleness_hours` raise `StaleFxRateError` / `StalePriceError`.
3. **Unbalanced journal entries:** Any manual posting where `sum(debits) != sum(credits)` in any currency raises `UnbalancedEntryError`.
4. **Mutated duplicate event replay:** Replaying an identical `event_id` is idempotent; replaying an `event_id` with an altered payload raises `DuplicateEventConflictError`.
5. **Overselling (long-only mode):** Selling more shares than held raises `InsufficientPositionError`.
6. **Custodian break detection:** Cash or position mismatches against external custodian statements fail `external_custodian_tie_out` with itemized breaks.

---

## Project Layout

```text
global-multi-currency-portfolio-engine/
├── configs/
│   ├── default.json           # Versioned accounting conventions and tolerances
│   └── postgres_schema.sql    # Production-oriented PostgreSQL DDL
├── docs/
│   ├── architecture.md        # Mermaid diagram, chart of accounts & attribution math
│   ├── implementation_notes.md# Phase 1–4 milestone log
│   └── runbook.md             # Operations & failure/recovery playbook
├── fixtures/                  # Synthetic CC0-1.0 instruments, FX, prices, events, custodian
├── scripts/
│   ├── run_demo.sh            # Single-command offline portfolio demo & audit pack export
│   └── run_tests.sh           # Single-command test runner (pytest or unittest)
├── src/portfolio_engine/      # Domain engine, ledger, lots, FX graph, attribution, recon, CLI, API
├── tests/                     # Phase 1–4 unit, integration, failure-mode & property-based tests
├── plan.md
├── pyproject.toml
└── README.md
```

---

## Known Limitations & Assumptions

- **Long-only lot book:** Short-position tax/accounting lot matching is intentionally disabled by default (`allow_short_positions: false`).
- **HMRC Section 104 / 30-day bed-and-breakfast tax rules:** The engine implements institutional `FIFO` and `AVERAGE_COST` cost basis; UK personal CGT matching rules (same-day + 30-day + Section 104 pool) are out of scope for this prototype.
- **Synthetic fixtures:** Market prices and FX rates are synthetic demonstration series modelled on Bank of England / exchange close structures (`CC0-1.0`); do not treat demo NAV changes as expected returns.
- **Single-process persistence default:** Offline demo persists to local SQLite; PostgreSQL DDL is provided in `configs/postgres_schema.sql` for server deployments.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/global-multi-currency-portfolio-engine.yml)
