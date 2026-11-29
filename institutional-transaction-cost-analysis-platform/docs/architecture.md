# Architecture — Institutional Transaction Cost Analysis Platform

## Design Principles

1. **Domain-First Separation:** All TCA math, normalization, reconciliation, as-of quote alignment, FX conversion, and aggregation logic lives in pure Python under `src/tca_platform/domain/` with zero third-party runtime dependencies.
2. **Offline Reproducibility:** Runs from local deterministic JSON/FIX-JSONL fixtures with no paid market-data subscription, external brokerage account, or secrets.
3. **Exact Monetary Arithmetic:** Quantities, prices, fees, FX rates, and bps calculations use `decimal.Decimal` with explicit rounding (`ROUND_HALF_EVEN`) configured in `configs/default_config.json`.
4. **No Lookahead / No Invented Benchmarks:** As-of lookups enforce `quote.ts <= target_ts` and staleness bounds (`max_quote_age_seconds`). Missing or stale benchmarks emit `INSUFFICIENT_DATA` with machine-readable reason codes rather than zero-imputation.
5. **Auditability:** Every run records `run_id`, `correlation_id`, `config_version`, `config_fingerprint`, `input_fingerprint`, and structured audit events in SQLite (`tca_store.sqlite3`).

## System Architecture

```mermaid
flowchart LR
    subgraph Inputs["Local Fixtures / External Event Feeds"]
        JSON["JSON Order/Fill/Tape Bundle"]
        FIX["Optional Project 25 FIX 4.4\nExecutionReport JSONL"]
        CFG["configs/default_config.json"]
    end

    subgraph Domain["Pure Domain Layer (src/tca_platform/domain)"]
        NORM["Normalizer\nSide, UTC, GBX->GBP, Decimal"]
        RECON["Reconciliation Engine\nDedup, Overfill, Fee Guard"]
        TAPE["MarketTapeIndex\nStrict As-Of Quotes, VWAP/TWAP/Close"]
        FX["FxConverter\nStrict As-Of Direct/Inverse/Pivot"]
        CALC["TCACalculator\nPerold IS & Child Attribution"]
        AGG["Aggregator & Comparator\nStrategy, Venue, Size, Regime"]
    end

    subgraph App["Application Layer"]
        SVC["TCAPipelineService\nCorrelation IDs, Golden Check, Drill"]
    end

    subgraph Adapters["Storage, Reporting & Transport Adapters"]
        SQLITE["SQLiteTCAStore\n(Built-in Audit & SQL)"]
        OPT["Optional DuckDB / Polars"]
        REP["Reproducible Exporters\nJSON, CSV, Markdown, Offline HTML"]
        API["Optional FastAPI / Streamlit"]
    end

    JSON --> NORM
    FIX --> NORM
    CFG --> SVC
    NORM --> RECON
    RECON --> CALC
    TAPE --> CALC
    FX --> CALC
    CALC --> AGG
    SVC --> NORM
    SVC --> AGG
    SVC --> SQLITE
    SVC --> OPT
    SVC --> REP
    API --> SVC
```

## Module Layout

- `src/tca_platform/domain/config.py` — immutable `TCAConfig`, rounding, tolerances, SHA-256 config fingerprint.
- `src/tca_platform/domain/models.py` — immutable dataclasses for parent orders, child fills, quotes, trades, FX rates, benchmarks, Perold IS decomposition, and aggregated buckets.
- `src/tca_platform/domain/normalizer.py` — strict validation and normalization (side aliases, FIX tags, UTC timestamps, `GBX`/`GBp` -> `GBP` minor currency scaling, crossed-quote rejection).
- `src/tca_platform/domain/reconciliation.py` — parent-child linkage, idempotent duplicate-fill deduplication, conflicting duplicate quarantine, overfill guard, and parent/child fee double-count prevention.
- `src/tca_platform/domain/market_data.py` — binary-searched `MarketTapeIndex` enforcing `quote.ts <= target_ts`, stale quote rejection, interval VWAP, piecewise-constant interval TWAP, closing auction lookup, post-trade markouts, and market regime classification.
- `src/tca_platform/domain/fx.py` — as-of FX conversion supporting identity, direct, inverse, and single-hop triangulation with staleness checks.
- `src/tca_platform/domain/calculator.py` — exact Perold Implementation Shortfall decomposition, signed multi-benchmark slippage, and child-fill spread/markout attribution.
- `src/tca_platform/domain/aggregator.py` — notional-weighted multi-dimensional aggregation, venue execution quality attribution, low-sample warnings, and side-by-side schedule comparison.
- `src/tca_platform/domain/simulator.py` — deterministic synthetic UK/EU/US multi-currency market tape and two-schedule simulator plus failure/recovery drill generator.
- `src/tca_platform/application/service.py` — `TCAPipelineService` orchestration, golden-case verification, and incident drill runner.
- `src/tca_platform/adapters/` — SQLite audit store, optional DuckDB/Polars adapters, JSON/FIX-JSONL loaders, JSON/CSV/Markdown/HTML exporters, and optional FastAPI and Streamlit interfaces.
