# Architecture — London Metals Trading Simulator

## Design Principles

1. **Offline-first & standalone:** Runs from local synthetic fixtures (`fixtures/`) with zero paid data feeds, zero brokerage credentials, and zero required third-party packages.
2. **Domain / transport separation:** All contract math, prompt-date calendar logic, forward-curve generation, risk controls, ledger accounting, and scenario analytics live in pure Python domain modules under `src/lme_sim/`, decoupled from CLI (`cli.py`) and SQL persistence (`storage.py`).
3. **Exact financial arithmetic:** All monetary amounts, prices, spreads, tonnages, carry accruals, and margins use `decimal.Decimal` (raw `float` inputs are rejected at conversion boundaries). Money is quantized to `0.01` with `ROUND_HALF_EVEN`; prices align to each contract's `tick_size`.
4. **Deterministic discrete-event execution:** Events are processed from a priority queue ordered by `(timestamp_utc, sequence)`. Order-book depth is seeded deterministically via SHA-256 hashing of `(seed, symbol, prompt_date, regime)`.
5. **Auditability & safe retries:** Every event and alert records `run_id`, `config_version`, `correlation_id`, and UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`). Duplicate `client_order_id` submissions are reconciled against prior state before execution to prevent double-fills.

## Component Diagram

```mermaid
flowchart LR
    FIX["fixtures/*.json\n(contracts, holidays, replay)"] --> CAL["PromptCalendar\n& ContractRegistry"]
    CFG["configs/*.json\n(limits, carry, scenarios)"] --> SIM["DiscreteEventSimulator\n(Priority Queue)"]
    CAL --> MKT["SyntheticMarketGenerator\n(Forward Curves & L2 Depth)"]
    CAL --> CTL["PreTradeController\n(Stale, Prompt, Qty, Limits, Dedup)"]
    MKT --> SIM
    CTL --> SIM
    SIM --> LED["PortfolioLedger\n(Maturity Positions, Cash, Carry, IM)"]
    LED --> ANA["Analytics & Stress Engine\n(Curve Risk, Contango/Back, Margin Shock)"]
    SIM --> STORE["AnalyticsStore\n(DuckDB optional / SQLite fallback)"]
    ANA --> STORE
    ANA --> REP["Reporting & CLI\n(Terminal Summary & JSON Report)"]
```

## Module Responsibilities

| Module | Responsibility |
|---|---|
| `src/lme_sim/types.py` | Exact `Decimal` conversion, `ROUND_HALF_EVEN` money quantization, tick alignment, canonical UTC timestamps, enums. |
| `src/lme_sim/contracts.py` | Synthetic metal contract specs (`CU_SYN`, `AL_SYN`, `NI_SYN`), `lots_to_tonnes`, and explicit `tonnes_to_lots` rounding (`STRICT`, `ROUND_DOWN`, `ROUND_HALF_UP`). |
| `src/lme_sim/calendar.py` | Simplified London synthetic business-day & LME-inspired prompt-date calendar (Cash T+2, daily ≤3M, weekly Wed 3M–6M, 3rd Wed 6M–15M). |
| `src/lme_sim/market.py` | Deterministic forward-curve interpolation, signed calendar spreads (`far - near`), and seeded L2 bid/ask depth ladders. |
| `src/lme_sim/controls.py` | Stale-data checks, contract/quantity/tick validation, per-prompt net lot limits, gross metal limits, single-prompt concentration ratio, and `client_order_id` deduplication/reconciliation. |
| `src/lme_sim/ledger.py` | Per-`(symbol, prompt_date)` maturity positions, weighted-average cost, realized/unrealized PnL, financing & warehouse rent carry accrual, spread-offset initial margin, and ledger cash reconciliation. |
| `src/lme_sim/engine.py` | Discrete-event queue processing snapshots, outright orders, calendar spreads, partial-fill legging alerts (`PARTIAL_SPREAD_LEG_IMBALANCE`), margin breach alerts, and carry accrual. |
| `src/lme_sim/analytics.py` | Key-prompt exposure buckets, matched spread vs. outright residual decomposition, parallel delta, and contango/backwardation/margin-shock stress evaluation. |
| `src/lme_sim/storage.py` | Unified SQL schema supporting DuckDB when installed and SQLite (`sqlite3`) as zero-dependency fallback. |
| `src/lme_sim/reporting.py` & `cli.py` | Human-readable terminal reports, structured JSON reports, and CLI commands (`demo`, `validate-fixtures`). |
