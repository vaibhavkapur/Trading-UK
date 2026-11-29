# Architecture — GBP Foreign Exchange Trading Engine

## 1. Design Principles

1. **Offline-First & Zero-Secret Default:** The core engine runs exclusively on Python 3.9+ standard library (`sqlite3`, `decimal`, `zoneinfo`, `http.server`, `unittest`) from deterministic local synthetic fixtures (`fixtures/synth_gbp_fx/`). No paid market-data feed, API key, or brokerage account is required.
2. **Domain / Transport Separation:** All FX pricing, cross-rate math, signal generation, rollover accrual, margin accounting, and risk controls live in pure domain modules (`src/gbp_fx/`). External transports (`OandaPracticeAdapter` and the read-only HTTP API in `src/gbp_fx/api/`) sit behind explicit boundary interfaces and never leak credentials into domain state or logs.
3. **Executable vs. Reference Rate Separation:** Indicative daily fixing rates (e.g., Bank of England IADB 16:00 London fixings) are stored in a separate SQLite table (`reference_rates`) and explicitly tagged `QuoteType.REFERENCE`. Execution paths enforce `quote_type == QuoteType.EXECUTABLE` and reject fills against reference rates.
4. **Exact Decimal Accounting:** All cash balances, realized P&L, unrealized MTM P&L, spread/slippage attributions, rollover swaps, margin requirements, and currency-level exposures use `decimal.Decimal` (`ROUND_HALF_EVEN` to `£0.01`), guaranteeing exact `£0.00` cash reconciliation.
5. **Strictly Causal Execution:** Signals evaluated at bar `t` close consume only non-missing executable candles with `timestamp_utc <= t` and execute at bar `t+1` open executable bid/ask quotes.

---

## 2. System Diagram

```mermaid
flowchart LR
    FIX["Synthetic / Permitted Fixtures\n(Executable 4H Bid/Ask + Reference Fixings)"] --> VAL["Data Validator\n(OHLC, Bid<=Ask, UTC Monotonicity)"]
    VAL --> STORE["SQLite FXQuoteStore\n(executable_candles | reference_rates | cross_quotes)"]
    STORE --> RATES["Cross-Rate & GBP Converter\n(Reciprocals, Triangulation, Exposure)"]
    STORE --> SIG["Causal Signal Pipeline\n(Trend, Mean Reversion, Hybrid + Vol Sizing)"]
    CAL["DST FX Calendar\n(London, New York, Tokyo, NY 17:00 Rollover)"] --> RISK
    CAL --> ROLL
    SIG --> RISK["FXRiskControlEngine\n(Stale, Ref-Rate, Session, Limits, DD Breaker)"]
    RISK --> RECON["ExecutionReconciler\n(Correlation IDs, Ambiguous Retry Guard)"]
    RECON --> BROKER["LocalPaperFXBroker (Default)\n[Optional: OandaPracticeAdapter]"]
    ROLL["RolloverModel\n(Policy Rate Diff + Markup + Wed 3x)"] --> BROKER
    RATES --> BROKER
    BROKER --> ANA["Analytics & Walk-Forward\n(OOS Folds, Cost Sensitivity, Attribution)"]
    ANA --> REG["ExperimentRegistry & Read-Only API\n(manifest.json, report.md, CSVs, /exposure)"]
```

---

## 3. Module Map

| Path | Responsibility |
|---|---|
| `src/gbp_fx/models.py` | Immutable domain types (`CurrencyPair`, `FXCandle`, `FXQuote`, `ReferenceRate`, `OrderIntent`, `FillRecord`, `RolloverEvent`, `PortfolioSnapshot`, `CurrencyExposure`, `RiskDecision`, `ReconciliationResult`) and UTC/Decimal helpers. |
| `src/gbp_fx/config.py` | Typed JSON config loader (`EngineConfig`, `CostAssumptions`, `RiskLimits`, `StrategyConfig`), deterministic config hashing, and recursive `redact_secrets`. |
| `src/gbp_fx/calendar.py` | `zoneinfo`-backed DST-aware FX session classifier (`TOKYO`, `LONDON`, `LONDON_NY_OVERLAP`, `NEW_YORK`, `SYDNEY`, `ROLLOVER_WINDOW`, `WEEKEND_CLOSED`) and NY 17:00 rollover day counter (with Wednesday 3x multiplier). |
| `src/gbp_fx/rates.py` | Exact `Decimal` bid/ask reciprocal inversion, 4-orientation cross-rate triangulation, tolerance validator, GBP conversion, and multi-pair currency exposure decomposition. |
| `src/gbp_fx/data/` | Deterministic synthetic FX fixture generator (`synthetic.py`), optional BoE reference CSV loader, SQLite `FXQuoteStore` (`store.py`), and structural validator (`validation.py`). |
| `src/gbp_fx/signals/pipeline.py` | Causal lagged `trend_following`, `mean_reversion`, and `hybrid_regime` baselines with inverse-volatility position sizing. |
| `src/gbp_fx/execution/` | `RolloverModel`, `LocalPaperFXBroker`, optional practice-only `OandaPracticeAdapter`, `ExecutionReconciler`, and `FXBacktestSimulator`. |
| `src/gbp_fx/risk/controls.py` | Pre-trade and portfolio risk gate (missing/stale/reference quote rejection, weekend & rollover blackout, drawdown circuit breaker, GBP exposure and margin limits). |
| `src/gbp_fx/analytics/` | Performance metrics (`metrics.py`), chronological walk-forward & cost sensitivity (`walk_forward.py`), and `ExperimentRegistry` (`registry.py`). |
| `src/gbp_fx/api/server.py` | Read-only local HTTP API (`/health`, `/summary`, `/exposure`) using Python stdlib `HTTPServer` plus an optional FastAPI app factory. |
| `src/gbp_fx/cli.py` | Unified CLI entry point (`demo`, `backtest`, `walk-forward`, `sensitivity`, `api`). |
