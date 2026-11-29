# Architecture — FTSE 250 Statistical Arbitrage Engine

## Design Principles

1. **Strict Domain / Transport Separation:** All statistical estimation, risk gates, state transitions, and portfolio accounting live under `src/ftse250_statarb/` with zero network calls and zero broker SDK imports. Data loading and SQL querying are isolated behind `MarketDataStore` (`duckdb` when installed, `sqlite3` fallback).
2. **Temporal Hygiene (Zero Lookahead):**
   - Pair selection strictly queries `[train_start, train_end]` and enforces index constituency as of `train_end`.
   - Rolling hedge ratios and z-scores at date `t` use strictly trailing `[t - W, t - 1]` observations.
   - Signals formed on bar `t` close execute on bar `t + execution_delay_bars` open (`execution_delay_bars >= 1` validated at config load).
3. **Exact Monetary Accounting vs Documented Statistical Tolerances:**
   - Cash, notional, fill prices, UK SDRT, commissions, slippage, and daily borrow accruals use `Decimal` with explicit `ROUND_HALF_EVEN` quantizers (`0.01` GBP cash, `0.0001` GBP price) and integer shares.
   - Cointegration, OLS, and z-score math use IEEE-754 `float64` with documented tolerances.
4. **Correlation-ID Traceability:** Every trade intent, pre-trade block, partial-fill alert, deterministic recovery, regime-break halt, and drawdown circuit breaker is linked via deterministic correlation IDs and stamped with `config_version`.

## Module Map

| Package | Responsibility |
|---|---|
| `ftse250_statarb.models` | Frozen dataclasses for provenance, bars, corporate actions, borrows, orders, fills, positions, audit events, and reports. |
| `ftse250_statarb.config` | Typed config validation, SHA-256 fingerprinting, live-mode guard, and secret-key rejection. |
| `ftse250_statarb.audit` | Deterministic correlation-ID generator, structured audit logger, and secret redaction filter. |
| `ftse250_statarb.data` | Synthetic FTSE 250 generator, backwards corporate-action adjuster (splits & cash dividends), and `MarketDataStore` (DuckDB / SQLite). |
| `ftse250_statarb.research` | OLS, Engle-Granger ADF with MacKinnon (2010) critical values, optional `statsmodels` backend, OU half-life, Bonferroni/BH adjustments, and causal rolling estimator. |
| `ftse250_statarb.controls` | Point-in-time index, liquidity (ADV/spread/price), stale-data, borrow locate/fee, and portfolio exposure/drawdown gates. |
| `ftse250_statarb.execution` | Two-leg LSE fill simulator with ADV participation caps, market impact, UK SDRT, fill reconciliation, and deterministic leg-risk recovery. |
| `ftse250_statarb.backtest` | Finite state machine (`FLAT`, `PENDING_OPEN`, `OPEN_LONG_SPREAD`, `OPEN_SHORT_SPREAD`, `PENDING_CLOSE`, `HALTED`), corporate-action position adjustment, daily borrow accrual, and causal regime-break halting. |
| `ftse250_statarb.evaluation` | Rolling walk-forward harness, multiple-testing sensitivity runner, uncontrolled vs risk-controlled regime-break stress harness, and Markdown/JSON experiment publisher. |

## Pair State Machine

```mermaid
stateDiagram-v2
    [*] --> FLAT
    FLAT --> PENDING_OPEN : |z| >= z_entry & pre-trade gates pass
    PENDING_OPEN --> OPEN_LONG_SPREAD : Two-leg fill reconciled (long spread)
    PENDING_OPEN --> OPEN_SHORT_SPREAD : Two-leg fill reconciled (short spread)
    PENDING_OPEN --> FLAT : Zero fill or unhedged leg flattened
    OPEN_LONG_SPREAD --> PENDING_CLOSE : Mean reversion / z_stop / max_hold / drawdown halt
    OPEN_SHORT_SPREAD --> PENDING_CLOSE : Mean reversion / z_stop / max_hold / drawdown halt
    PENDING_CLOSE --> FLAT : Clean close (normal or cooldown)
    PENDING_CLOSE --> HALTED : Post-z_stop causal cointegration breakdown or drawdown halt
    HALTED --> [*]
```
