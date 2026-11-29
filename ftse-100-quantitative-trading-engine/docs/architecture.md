# Architecture — FTSE 100 Quantitative Trading Engine

## Design Principles

1. **Offline-first & reproducible:** Runs end-to-end from synthetic local CSV/JSON fixtures with zero paid market-data feeds, zero external accounts, and zero required third-party packages (Python 3.9+ standard library core).
2. **Strict temporal causality (zero lookahead):** Every point-in-time query filters SQL predicates on `trading_date <= as_of_date`, `effective_from <= as_of_date < effective_to`, and `ex_date <= as_of_date`. Signals computed at LSE close (`16:30 Europe/London`) on day `t` execute strictly at LSE open (`08:00 Europe/London`) on day `t+1`.
3. **Domain/transport separation:** Core domain models (`models.py`), signals (`signals/`), portfolio construction (`portfolio/`), cost calculation (`execution/costs.py`), and accounting (`execution/simulator.py`) are decoupled from storage (`data/store.py`), CLI (`cli.py`), and artifact publishing (`analytics/registry.py`).
4. **Exact monetary accounting:** All GBP cash, prices, cost components, cost basis, dividends, and NAV reconciliation use `decimal.Decimal` with explicit `ROUND_HALF_EVEN` quantization (`GBP 0.01` for cash/notional, `GBP 0.0001` for share prices).

## Component Architecture

```mermaid
flowchart LR
    subgraph Data["Data & Provenance Layer"]
        SYN["synthetic.py\nDeterministic FTSE-like\nGenerator & CSV/JSON I/O"]
        VAL["validation.py\nOHLC, Actions & Freshness\nValidator"]
        PIT["store.py\nSQLite Point-in-Time Store\n(Raw Bars, Memberships, Actions)"]
        SYN --> VAL --> PIT
    end

    subgraph Alpha["Signal & Portfolio Layer"]
        SIG["signals/pipeline.py\nCausal Lagged Momentum &\nDual-MA Trend Pipeline"]
        CON["portfolio/constructor.py\nLong-Only Sizing, Single-Name\n& Sector Caps"]
        CTL["portfolio/controls.py\nStale-Data Guard, Limits &\nAmbiguous-Retry Reconciler"]
        PIT --> SIG --> CON --> CTL
    end

    subgraph Exec["Execution & Accounting Layer"]
        COST["execution/costs.py\nUK Spread, Commission,\nSDRT (0.5%) & PTM Levy"]
        SIM["execution/simulator.py\nNext-Session Open Fill Simulator\nSplits, Dividends & Delistings"]
        CTL --> SIM
        COST --> SIM
        PIT --> SIM
    end

    subgraph Eval["Analytics & Experiment Registry"]
        MET["analytics/metrics.py\nCAGR, Sharpe, Drawdown,\nTurnover & Benchmark Stats"]
        WF["analytics/walk_forward.py\nChronological Split, Walk-Forward\n& Cost Sensitivity"]
        REG["analytics/registry.py\nManifest JSON, CSV Blotters\n& Markdown Reports"]
        SIM --> MET --> WF --> REG
    end
```

## Daily Event Sequence (`EventFillSimulator`)

For each LSE trading session `t`:

1. **Pre-open corporate actions (`ex_date == t`):**
   - **Stock splits / reverse splits:** Held share counts are multiplied by `ratio`; exact GBP cost basis is preserved; any fractional share remainder (e.g. 1-for-5 consolidation) is credited as CREST-style cash-in-lieu at session `t` open.
   - **Cash dividends:** Credited to GBP cash on `ex_date` (`held_qty * cash_amount_gbp`).
2. **Pre-trade controls & open fills (`08:00 Europe/London`):**
   - Orders generated at `t-1` close are checked against `RiskControlEngine` (stale-data guard, no-shorting limit, max single-order notional, max position weight, max daily turnover) and `ExecutionReconciler` (idempotency check).
   - `SELL` orders execute first to release GBP liquidity, followed by `BUY` orders with a hard cash non-negativity guard.
3. **Forced delisting settlement (`DELISTING` on `ex_date == t`):**
   - Any held delisting security is settled at its delisting cash payout and removed from holdings.
4. **End-of-day mark-to-market (`16:30 Europe/London`):**
   - Open positions are valued at raw close `bar.close`; daily return, drawdown, exposure, and turnover are recorded.
5. **Post-close signal evaluation (`t` close -> queued for `t+1` open):**
   - On causal rebalance triggers (first trading day of a new month/week/quarter) or index removal of a held name, `SignalPipeline` computes signals strictly as of `t` and queues orders for session `t+1`.

## Accounting Reconciliation Identity

At the end of every simulation run, `EventFillSimulator.reconcile_accounting()` verifies:

$$\text{NAV}_{\text{end}} - \text{Capital}_{\text{init}} = \text{Realized P\&L} + \text{Unrealized P\&L} + \text{Dividends} - \text{Explicit Costs}$$

where implicit half-spread slippage is embedded directly in `fill_price` (and separately tracked as `total_spread_costs`), and explicit cash fees equal `commission + sdrt_tax + ptm_levy`.
