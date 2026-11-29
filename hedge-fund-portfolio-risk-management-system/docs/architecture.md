# Architecture — Hedge Fund Portfolio Risk Management System

## 1. Design Principles

- **Offline-first & reproducible:** All calculations execute deterministically from local synthetic fixtures (`fixtures/`) and versioned configuration (`configs/default_risk_config.json`) without paid market-data subscriptions or live brokerage credentials.
- **Strict domain/transport separation:** Core domain modules (`snapshot`, `exposure`, `var_es`, `stress`, `backtest`, `limits`, `engine`, `report`) contain zero HTTP, UI, or database dependencies. Storage (`storage.py`), CLI (`cli.py`), FastAPI (`api.py`), and Streamlit (`dashboard.py`) are isolated boundary adapters.
- **Fail-closed data quality:** Missing prices, missing FX quotes, non-positive prices, currency mismatches, or missing return histories block report issuance (`ReportStatus.BLOCKED`) by default, or mark the report `ReportStatus.INCOMPLETE` if degraded mode is explicitly configured.
- **Auditability & correlation:** Every run records a `correlation_id`, `config_version`, `config_hash`, and SHA-256 prefixes of every input file. Limit breaches are emitted as `OPEN` escalations and acknowledged only via a separate audited action.

## 2. System Architecture Diagram

```mermaid
flowchart LR
    subgraph Inputs["Local Fixtures & Versioned Config"]
        POS["positions.json"]
        MKT["market_snapshot.json"]
        RET["historical_returns.csv"]
        STR["stress_scenarios.json"]
        CFG["default_risk_config.json"]
    end

    subgraph Domain["Core Domain Engine (Pure Python >=3.9)"]
        SNAP["snapshot.py\nGBP Decimal Valuation\n& Data Quality Gates"]
        EXP["exposure.py\nGross/Net, Factor,\nFX & Concentration"]
        VAR["var_es.py\nHistorical & Parametric\nVaR/ES + Component VaR"]
        STX["stress.py\nStress Shocks &\nLiquidity Proxies"]
        BKT["backtest.py\nRolling VaR Backtest\n& Kupiec POF"]
        LIM["limits.py\nLimit Checks &\nBreach Workflow"]
        REP["report.py\nJSON / Markdown /\nReconciliation Checks"]
    end

    subgraph Adapters["Transports & Persistence"]
        CLI["cli.py\n(hf-risk)"]
        DB["storage.py\nSQLite Audit Ledger"]
        API["api.py\nOptional FastAPI"]
        UI["dashboard.py\nOptional Streamlit"]
    end

    POS & MKT & CFG --> SNAP
    SNAP -->|COMPLETE / INCOMPLETE| EXP
    SNAP -->|BLOCKED| REP
    EXP --> LIM
    SNAP & RET --> VAR --> LIM
    SNAP & RET --> BKT --> REP
    SNAP & STR --> STX --> LIM
    EXP & VAR & STX & LIM --> REP
    REP --> CLI & DB & API & UI
    CLI & API -->|Separate Ack| DB
```

## 3. Module Responsibilities

| Module | Layer | Responsibility |
|---|---|---|
| `models.py` | Domain | Immutable dataclasses, enums, exact `Decimal` monetary helpers, timezone-aware ISO-8601 parsing |
| `config.py` | Domain | Risk config validation and SHA-256 config versioning |
| `snapshot.py` | Domain | Position + cash GBP valuation, currency checks, missing/stale quote detection |
| `exposure.py` | Domain | Gross/net/long/short, delta-adjusted exposure, leverage, HHI concentration, factor betas, DV01, NAV reconciliation |
| `var_es.py` | Domain | Historical & parametric Normal VaR/ES, EWMA/sample covariance, Euler component VaR, nonlinear warnings |
| `stress.py` | Domain | ADV days-to-liquidate proxies, liquidity buckets, multi-asset stress shocks (including delta-gamma options & FX) |
| `backtest.py` | Domain | Out-of-sample rolling VaR exception backtest, Kupiec POF likelihood ratio test, Basel traffic-light zone |
| `limits.py` | Domain | Soft warning / hard breach evaluation, SLA routing, separate breach acknowledgement validation |
| `engine.py` | Domain | Orchestrates data-quality gating, analytics, reconciliation checks, and report assembly |
| `report.py` | Domain | JSON, Markdown, and terminal summary renderers |
| `storage.py` | Persistence | SQLite audit ledger for reports, breaches, and immutable breach acknowledgements |
| `cli.py` / `api.py` / `dashboard.py` | Transport | Command-line runner, optional FastAPI service, optional Streamlit viewer |
