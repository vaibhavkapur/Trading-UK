# Architecture — FCA-Oriented Algorithmic Trading Control Engine

## 1. Architectural Overview

The engine separates pure deterministic control logic (`domain/`) from infrastructure and transport concerns (`adapters/`) via explicit structural port interfaces (`ports/`). All execution runs offline against synthetic fixtures and a deterministic venue simulator.

```mermaid
flowchart LR
    CLI["CLI / Replay / HTTP JSON API"] --> ENG["ControlEngine Orchestrator"]
    ENG --> SM["Fail-Closed State Machine"]
    ENG --> GOV["Policy & Strategy Registries"]
    ENG --> CHK["Pure Pre-Trade Checks (Decimal)"]
    ENG --> MD["MarketDataProvider (Fixtures)"]
    ENG --> RS["SQLiteRiskStore (BEGIN IMMEDIATE)"]
    ENG --> SIM["OfflineExecutionSimulator"]
    ENG --> AUD["HashChainedAuditSink (SHA-256)"]
    ENG --> ALT["AlertDispatcher"]
    ENG --> TEL["OTelCompatibleTracer"]
    ENG --> EVP["Evidence Pack Exporter"]
```

## 2. Layer Responsibilities

| Layer | Modules | Responsibilities |
|---|---|---|
| Domain (`src/fca_control_engine/domain/`) | `models.py`, `governance.py`, `controls.py`, `state_machine.py` | Zero-I/O exact `Decimal` domain models, FCA control matrix & policy immutability validation, deterministic pre-trade checks, and dual-control fail-closed state machine. |
| Ports (`src/fca_control_engine/ports/`) | `interfaces.py` | `Protocol` contracts for `RiskStore`, `MarketDataProvider`, `AuditSink`, `AlertDispatcher`, `TelemetryTracer`, and `ExecutionSimulator`. |
| Adapters (`src/fca_control_engine/adapters/`) | `sqlite_risk_store.py`, `market_data.py`, `audit_sink.py`, `alerting.py`, `telemetry.py`, `execution_sim.py`, `http_api.py` | ACID SQLite risk ledger with exact integer-pence accounting, fixture quote provider with fault-injection hooks, SHA-256 hash-chained JSONL audit sink, structured alerting, OpenTelemetry-compatible spans, offline venue simulator, and transport-agnostic HTTP JSON router/server. |
| Application (`src/fca_control_engine/application/`) | `engine.py`, `replay.py`, `evidence.py` | End-to-end pre-trade evaluation workflow, synthetic workload replay, kill-switch incident drill runner, and tamper-evident evidence pack builder/verifier. |

## 3. Exact Arithmetic, Currency, and Timestamp Semantics

- **Exact monetary representation:** All quantities, limit prices, reference mid prices, and notionals are parsed into Python `Decimal` via `to_decimal()`. Raw IEEE-754 `float` inputs are rejected explicitly to avoid binary floating-point drift.
- **Currency & rounding:** Policy `base_currency` defaults to `GBP`. Order notionals are rounded to 2 decimal places (`0.01` GBP) using the policy-configured `rounding_mode` (`ROUND_HALF_EVEN` by default; `ROUND_HALF_UP` supported). Price collar deviations in basis points are rounded to 2 decimal places (`0.01` bps).
- **Exact SQL ledger aggregation:** `SQLiteRiskStore` persists notionals in exact integer minor units (`notional_pence`) so SQL `SUM(notional_pence)` aggregations inside `BEGIN IMMEDIATE` transactions are exact across concurrent threads.
- **Timestamp semantics:** All timestamps must be timezone-aware UTC (`Z` or `+00:00`); naive timestamps are rejected. Quote staleness is evaluated as `(evaluation_utc - quote.timestamp_utc).total_seconds()` against `max_quote_age_seconds`, with future clock skew exceeding 2 seconds also rejected fail-closed.

## 4. Concurrency and Exposure Reservation Lifecycle

```mermaid
stateDiagram-v2
    [*] --> RESERVED: atomic_check_and_reserve (BEGIN IMMEDIATE)
    RESERVED --> COMMITTED: FILLED or PARTIALLY_FILLED (releases unfilled remainder)
    RESERVED --> RELEASED: Venue REJECTED (full exposure release)
    RESERVED --> AMBIGUOUS_PENDING_RECONCILIATION: AMBIGUOUS_TIMEOUT (exposure held)
    AMBIGUOUS_PENDING_RECONCILIATION --> COMMITTED: Operator reconciliation (confirmed fill)
    AMBIGUOUS_PENDING_RECONCILIATION --> RELEASED: Operator reconciliation (confirmed not accepted)
```

1. `SQLiteRiskStore.atomic_check_and_reserve()` acquires a lock and opens an explicit `BEGIN IMMEDIATE` transaction.
2. Within the single transaction it counts sliding-window messages (per-strategy and global), records the message event, sums active exposure (`RESERVED`, `COMMITTED`, `AMBIGUOUS_PENDING_RECONCILIATION`), checks strategy and global gross notional caps, and inserts the `RESERVED` ledger row.
3. Because the cap check and reservation insert execute atomically, concurrent order threads can never bypass aggregate caps.
4. Any `AMBIGUOUS_TIMEOUT` holds exposure conservatively and blocks both idempotency-key retries (`RECONCILIATION_REQUIRED`) and kill-switch restarts until explicitly reconciled.

## 5. Fail-Closed Guarantees

- **Stale/missing market data or feed outage:** Immediately blocks risk-increasing intents (`BLOCKED_FAIL_CLOSED`) and emits `HIGH`/`CRITICAL` alerts.
- **Risk store outage:** Transitions the engine to `DEGRADED_FAIL_CLOSED`, emits a `CRITICAL` alert, records the event to the independent audit sink, and continues blocking orders even after store recovery until an authorised dual-control restart is completed.
- **Per-strategy and global kill switches:** Persisted in `operational_state` inside SQLite so active halts survive process restarts.
