# Architecture — Trading 212 Trading Engine

## Overview

The Trading 212 Trading Engine separates domain logic (currency conversion, instrument/quantity validation, pre-trade risk controls, order state journaling, and portfolio/cash reconciliation) from external HTTP transports. By default, it runs completely offline against local JSON fixtures (`OfflineDemoBrokerTransport`) with zero credentials or network dependencies. When external demo mode is explicitly configured, outbound HTTP calls are restricted by a strict allowlist to `https://demo.trading212.com` only.

## Component Diagram

```mermaid
flowchart LR
    CLI["CLI / FastAPI Adapter"] --> SVC["Trading212EngineService"]

    subgraph Domain["Domain & Reliability Layer"]
        CAP["CapabilityMatrix"]
        VAL["Decimal Money & Order Validator"]
        QP["FixtureQuoteProvider (Staleness Check)"]
        CACHE["InstrumentCache (TTL)"]
        EXEC["OrderExecutionEngine"]
        POLL["PollingScheduler"]
        RECON["PortfolioReconciler"]
        JRN["OrderStateJournal (SQLite + Audit)"]
    end

    subgraph Transport["Rate-Limited Client & Transport Layer"]
        RL["RateLimitController (x-ratelimit-* / 429)"]
        CLIENT["Trading212Client (v0 Typed REST)"]
        SEC["Host Allowlist + Basic Auth Redaction"]
        OFF["OfflineDemoBrokerTransport (Default)"]
        HTTP["DemoHttpTransport (demo.trading212.com only)"]
    end

    SVC --> CAP
    SVC --> EXEC
    SVC --> POLL
    SVC --> RECON
    EXEC --> VAL
    EXEC --> QP
    EXEC --> CACHE
    EXEC --> JRN
    EXEC --> CLIENT
    POLL --> CLIENT
    RECON --> CLIENT
    RECON --> CACHE
    CACHE --> CLIENT
    CLIENT --> RL
    CLIENT --> SEC
    CLIENT --> OFF
    CLIENT --> HTTP
```

## Ambiguous Order Outcome Flow

Trading 212's beta `POST /api/v0/equity/orders/*` endpoints do not guarantee client idempotency keys. If a socket timeout, connection reset, or `502`/`503`/`504` occurs after dispatch, the engine never blindly retries the `POST`.

```mermaid
sequenceDiagram
    participant Caller
    participant Exec as OrderExecutionEngine
    participant Journal as SQLite OrderJournal
    participant Broker as Trading 212 Demo API

    Caller->>Exec: submit_order(request)
    Exec->>Journal: Record PENDING_SUBMIT + correlation_id
    Exec->>Broker: POST /api/v0/equity/orders/limit
    Broker--xExec: Socket Timeout (order committed server-side)
    Exec->>Journal: Mark AMBIGUOUS_OUTCOME (no duplicate POST)
    Exec->>Broker: GET /api/v0/equity/orders + /history/orders
    Broker-->>Exec: Returns committed order ID
    Exec->>Journal: Mark RECONCILED_FOUND + broker_order_id
    Exec-->>Caller: ExecutionResult(reconciled=True, duplicate_prevented=True)
```

## Key Design Decisions

1. **Strict Demo Host Allowlist (`security.py`)**: Every outbound URL — including cursor pagination `nextPagePath` URLs — is validated against `https://demo.trading212.com`. `live.trading212.com`, HTTP URLs, embedded credentials, non-443 ports, and lookalike subdomains raise `HostNotAllowedError`.
2. **Exact Decimal Accounting (`money.py`, `reconciliation.py`)**: All cash, prices, FX conversions, GBX↔GBP (`÷ 100` / `× 100`), quantities, and P&L sums use `decimal.Decimal` with explicit `ROUND_HALF_UP` at `0.01` minor units and a configurable reconciliation tolerance (`£0.02` default).
3. **Zero Mandatory Runtime Dependencies**: Core domain logic, SQLite journal, CLI, fixture simulator, and stdlib `urllib` fallback run on Python `>=3.9` out of the box. Optional extras (`httpx`, `fastapi`, `uvicorn`, `psycopg`, `pytest`) integrate cleanly when installed.
