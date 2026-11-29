# Architecture & Technical Specifications

## 1. System Architecture

`uk-equity-market-scanner` follows a **Ports and Adapters (Hexagonal)** architecture that strictly isolates pure UK equity screening domain logic from file loaders, databases, HTTP servers, and dashboards.

```mermaid
flowchart LR
    FIX["Local Synthetic LSE Fixtures<br/>(instruments.json, quotes.json,<br/>ohlcv_daily.csv, fundamentals.jsonl)"] --> LOADER["LocalFixtureRepository<br/>(Schema & UTC Validation)"]
    LOADER --> PIT["Point-in-Time Engine<br/>(Effective Dates, Quote Freshness,<br/>RNS Publication Gate, Restatements)"]
    PIT --> CCY["Exact Decimal Normalizer<br/>(GBX / 100 -> GBP; GBP -> GBP)"]
    CCY --> MET["Null-Safe Metrics & Ratios<br/>(ADV, Volatility, Momentum,<br/>Market Cap, P/E, P/B, EV/EBITDA)"]
    MET --> DSL["Safe Screening DSL & Ranker<br/>(Recursive-Descent AST, No eval)"]
    DSL --> SNAP["Snapshot & Lineage Builder<br/>(SHA-256 Digest, Correlation ID)"]
    MET --> ALERT["Alert Engine<br/>(Window Bucket + Dedupe Key)"]
    SNAP --> STORE["SQLite WAL Store &<br/>Append-Only JSONL Audit Trail<br/>(+ Optional DuckDB Mirror)"]
    ALERT --> STORE
    SNAP --> OUT["Outputs & Interfaces<br/>(CSV w/ Metadata, Offline HTML Dashboard,<br/>FastAPI / Stdlib HTTP, Optional Streamlit)"]
```

---

## 2. Domain Semantics & Numerical Precision

### GBX vs GBP Normalization
On the London Stock Exchange (`XLON` / `AIMX`), ordinary shares predominantly quote in **GBX (pence sterling)** while ETFs, investment trusts, and select securities quote in **GBP (pounds sterling)**. Treating GBX as GBP (or vice versa) causes a **100× valuation error** in market capitalization and average daily value traded.

- Every price and monetary calculation uses Python's exact `decimal.Decimal` (never binary floats for money).
- `GBX` prices are divided by `Decimal("100")`; `GBP` prices are preserved at face value.
- Unsupported currencies (e.g., `USD` without an approved FX rate) or non-positive prices are rejected before entering the eligible universe.
- **Rounding conventions** (configured in `configs/scanner_config_v1.json`):
  - Normalized GBP price: `0.0001` GBP (`0.01p`) using `ROUND_HALF_UP`.
  - Market cap and traded value: `0.01` GBP using `ROUND_HALF_UP`.

### Timestamps & Point-in-Time (PIT) Correctness
- **Time zone**: All timestamps are enforced as timezone-aware UTC (`ISO-8601` ending in `Z`). Naive timestamps raise `ValueError` at ingestion.
- **Instrument effective dates**: An instrument is eligible at `as_of` if and only if `effective_from <= as_of.date()` and (`effective_to is None` or `as_of.date() <= effective_to`). Delisted securities appear in historical screens prior to delisting and vanish afterward; newly IPO'd equities appear only from their listing date.
- **Quote freshness**: Quotes with `quote_timestamp > as_of` (future) or `(as_of - quote_timestamp) > max_quote_age_seconds` (default `900s` = 15 minutes), missing quotes, crossed markets (`bid > ask`), or non-positive prices never qualify as current data. Every exclusion is recorded with an explicit reason code.
- **Fundamental publication gate**: Financial statements are strictly filtered by `published_at <= as_of`. Unpublished/future filings are excluded and counted (`excluded_future_filings_count`) in each instrument's lineage. Restated filings resolve deterministically by `(period_end, revision, published_at)`.

### Null-Safe Statistical & Financial Metrics
- **Average Daily Volume (`adv_20d`) & Value (`adv_value_gbp_20d`)**: Trailing 20 trading days (minimum 5 bars required) using split-adjusted GBP closes (`split_adjusted_close_no_dividend_reinvestment`).
- **Annualized Volatility (`volatility_20d`)**: Sample standard deviation of trailing log returns scaled by $\sqrt{252}$, requiring at least `min_volatility_observations = 10` returns; documented float tolerance `1e-9`.
- **Momentum (`momentum_5d`, `momentum_20d`, `momentum_60d`)**: Simple return from the split-adjusted GBP close $N$ bars ago to current GBP price.
- **Financial Ratios**: `pe_ratio`, `pb_ratio`, `ev_ebitda`, `dividend_yield_pct`, `debt_to_equity`, and `roe_pct` return `None` whenever the denominator is missing or $\le 0$ (e.g., loss-making AIM biotech or ETFs with no operating earnings).

---

## 3. Screening DSL & Alert Deduplication

### Screening DSL
Implemented via a custom tokenizer and recursive-descent parser (`src/uk_equity_scanner/domain/dsl.py`) with **zero `eval()` usage** and strict field allowlisting (`ALLOWED_FIELDS`):
- Boolean operators: `AND`, `OR`, `NOT`, parentheses `(...)`.
- Comparisons: `==`, `!=`, `<`, `<=`, `>`, `>=`.
- Set & string predicates: `IN (...)`, `NOT IN (...)`, `CONTAINS '...'`.
- Explicit null handling: `IS NULL`, `IS NOT NULL` (numeric comparisons against `None` safely evaluate to `False`).
- Deterministic null-last sorting with `(ticker, isin)` tie-breaking.

### Duplicate-Resistant Alerts
- Each enabled rule maps `as_of` into a fixed tumbling UTC window bucket: `floor(epoch / window_seconds) * window_seconds`.
- Deterministic deduplication key: `{rule_id}::{isin}::{window_bucket}` enforced both in domain logic and via SQLite `UNIQUE(dedupe_key)` (`INSERT OR IGNORE`).
- Stale or invalid instruments are blocked upstream and re-checked inside `evaluate_alerts`, guaranteeing stale quotes never trigger alerts.

---

## 4. Data Governance, Lineage & Auditability
- Every `ScreeningResult` carries a `snapshot_id`, `correlation_id`, `config_version`, `as_of`, `data_licence`, and canonical SHA-256 `result_digest`.
- Every row carries a `DataLineage` object recording quote timestamp/age/source/revision/licence, OHLCV bar count/adjustment convention, and PIT fundamental filing ID/period end/publication timestamp/revision/blocked future filing count.
- All screen and alert executions append structured JSONL entries to `audit_trail.jsonl`.
