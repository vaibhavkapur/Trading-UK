# Architecture — Institutional Market Surveillance Engine

## 1. Design Principles

1. **Indicator-only boundary:** The engine flags observable order-flow anomalies for human compliance review. It never classifies an alert or case as confirmed market abuse or proven misconduct (`indicator_only=True`, `confirmed_misconduct=False`).
2. **Offline-first & reproducible:** Runs from local synthetic fixtures using Python 3.9+ standard library (`decimal`, `sqlite3`, `unittest`, `json`). Optional extras support `polars`/`duckdb`, `fastapi`, and `streamlit` without coupling domain logic to external infrastructure.
3. **Hexagonal (Ports & Adapters) separation:** Pure domain logic lives in `src/surveillance_engine/domain/`; external IO (fixtures, SQLite WAL repository, JSONL audit sink, optional Project 25/27 event normalizers, FastAPI/Streamlit adapters) lives in `src/surveillance_engine/adapters/`.
4. **Deterministic arrival-order and duplicate invariance:** Events are validated, deduplicated (retaining earliest `ingest_ts_utc` deterministically), and sorted canonically by `(event_ts_utc, venue_seq, event_id)` before feature extraction and detection.

## 2. Dataflow Diagram

```mermaid
flowchart LR
    SRC["Event Sources<br/>(JSONL Fixtures / Optional P25 FIX & P27 FCA)"] --> ING["Normalization & Guards<br/>(UTC, Exact Decimal, GBP, PII Filter)"]
    MKT["Market Context<br/>(L1 Snapshots, Spread, Vol, State)"] --> CTX["Market Context Timeline<br/>(Staleness Check)"]
    ING --> TL["Immutable Event Timeline<br/>(Dedupe + Canonical Sort + Lifecycle)"]
    TL --> FEAT["Windowed Feature Extractor<br/>(Cancel/Order, Lifetimes, Imbalance)"]
    TL --> DET["Deterministic Rule Detectors<br/>(IND-UCR-01, IND-PST-02, IND-LAY-03)"]
    FEAT --> DET
    CTX --> DET
    DET --> SCR["Scoring & Deduplication<br/>(Severity, Confidence Penalties, Windows)"]
    CTX --> SCR
    SCR --> CASE["Case & Evidence Builder<br/>(Timeline, Market Context, SHA-256 Digest)"]
    TL --> CASE
    CASE --> DB["SQLite WAL Store &<br/>Append-Only JSONL Audit"]
    DB --> REV["Human Reviewer Queue & Dispositions<br/>(CLI / Service Facade / Optional FastAPI & UI)"]
```

## 3. Exact Arithmetic & Timestamp Semantics

| Dimension | Specification |
|---|---|
| Currency unit | Major currency units (`GBP`), never minor pence (`GBX`); `GBX` events are rejected at ingestion to prevent 100× notional errors. |
| Price & quantity precision | Exact `decimal.Decimal` quantized to `0.0001` (`ROUND_HALF_EVEN`). |
| Notional precision | Exact `decimal.Decimal` quantized to `0.01` (`ROUND_HALF_EVEN`). |
| Ratios & scores | Ratios quantized to `0.000001`; scores & confidence quantized to `0.01`. |
| Statistical tolerance | `1e-6` (`0.000001`) documented for precision, recall, F1, and FPR comparisons. |
| Timestamps | Timezone-aware UTC (`ISO-8601` microsecond `...Z`). Naive timestamps are rejected. |
| Deterministic sort key | `(event_ts_utc, venue_seq, event_id)`. |
| Stale context check | Snapshots older than `stale_market_context_seconds` (default `5.0s`) or missing reduce alert confidence and append explicit `data_quality_notes`. |
