# Trading 212 Trading Engine

**Project:** 02/30 · **Repository:** `Trading-UK/trading-212-trading-engine`  
**Default mode:** Offline simulation from local fixtures (`demo.trading212.com` allowlist only; live endpoints permanently disabled)

A retail UK equity and UCITS ETF order, rate-limit-aware polling, and portfolio/cash reconciliation engine built against the Trading 212 public beta API (`v0`). Runs out of the box on Python `>=3.9` with zero mandatory third-party dependencies, zero secrets, and zero network calls.

---

## Architecture

```mermaid
flowchart LR
    CLI["CLI / Optional FastAPI App"] --> SVC["Trading212EngineService"]

    subgraph Domain["Domain & Reliability Layer"]
        CAP["CapabilityMatrix"]
        VAL["Decimal Money & Order Validator (GBP/GBX/FX)"]
        QP["FixtureQuoteProvider (Staleness Guard)"]
        CACHE["InstrumentCache (TTL)"]
        EXEC["OrderExecutionEngine (Reconciliation-First)"]
        POLL["PollingScheduler (Interval + Backoff)"]
        RECON["PortfolioReconciler (3-Way Cash Check)"]
        JRN["OrderStateJournal (SQLite + Redacted Audit)"]
    end

    subgraph Transport["Rate-Limited Client & Transport Layer"]
        RL["RateLimitController (x-ratelimit-* / 429)"]
        CLIENT["Trading212Client (v0 Typed REST)"]
        SEC["Demo Host Allowlist + Basic Auth Redaction"]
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

See [docs/architecture.md](docs/architecture.md), [docs/assumptions_and_limits.md](docs/assumptions_and_limits.md), [docs/implementation_notes.md](docs/implementation_notes.md), and [docs/runbook.md](docs/runbook.md) for deeper design and operational details.

---

## Quick Start

### 1. Run the Offline Demo (No Secrets or Account Required)

```bash
python3 scripts/run_demo.py
```

### 2. Run the Automated Test Suite

```bash
./scripts/run_tests.sh
```

> Runs `pytest` automatically when installed, or falls back to Python's built-in `unittest` runner (`python3 -m unittest discover`).

### 3. Optional Extras (`httpx`, `fastapi`, `pytest`)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[http,api,dev]"
```

### 4. CLI Subcommands

```bash
PYTHONPATH=src python3 -m t212_engine.cli capabilities
PYTHONPATH=src python3 -m t212_engine.cli instruments
PYTHONPATH=src python3 -m t212_engine.cli portfolio
PYTHONPATH=src python3 -m t212_engine.cli reconcile
PYTHONPATH=src python3 -m t212_engine.cli history
PYTHONPATH=src python3 -m t212_engine.cli demo
```

---

## Measured Example Output

Captured on macOS (`Python 3.9.6`, offline fixture workload in `configs/default.json`):

```text
=== Trading 212 Demo-Only Trading Engine (Offline Simulation) ===
Config version      : 2026.11.0-offline (mode=offline)
Catalogue loaded    : 5 instruments
Initial free cash   : £5327.78 (reconciled=True)

[1] Market Buy (GBX fractional): AZNl_EQ qty=2.5
    -> broker_order_id=700002 status=FILLED corr=demo-market-buy-azn
[2] Limit Buy (GBP ETF): VUAGl_EQ qty=4 @ £84.00 GTC
    -> broker_order_id=700003 status=NEW corr=demo-limit-buy-vuag
[3] Portfolio Polling with HTTP 429 recovery: positions=3 rate_limit_waits=2
[4] Ambiguous HTTP Timeout after POST (VWRPl_EQ limit buy qty=3 @ £101.50):
    -> journal_state=RECONCILED_FOUND broker_order_id=700004 duplicate_prevented=True
[5] Order Cancellation: order_id=700003 cancelled=True

[6] Final Portfolio & Cash Reconciliation (GBP):
    Free cash       : £4733.09 (ledger expected £4733.09, diff £0.00)
    Blocked cash    : £804.5
    Invested        : £4471.75 (positions sum £4471.75, diff £0.00)
    Unrealised P&L  : £137.1
    Total equity    : £10146.44 (computed £10146.44, diff £0.00)
    Reconciled      : True (tolerance £0.02)
    Active orders   : 2
    Audit events    : 9 exported to artifacts/demo_audit_trail.jsonl
```

---

## Documented Failure & Recovery Scenarios

1. **HTTP `429 Too Many Requests` Rate-Limit Recovery**:
   - `RateLimitController` parses `x-ratelimit-limit`, `x-ratelimit-period`, `x-ratelimit-remaining`, `x-ratelimit-reset`, and `Retry-After`.
   - Waits `max(Retry-After, x-ratelimit-reset - now)` and enforces a strict retry cap (`max_rate_limit_retries`) and ceiling (`max_retry_wait_seconds`) so retries can never run unboundedly.
2. **Timeout / `503` After Order Submission (Duplicate Prevention)**:
   - Before dispatching `POST /api/v0/equity/orders/*`, `OrderExecutionEngine` persists a `PENDING_SUBMIT` intent with a `correlation_id` in SQLite.
   - If the HTTP call times out or returns `502`/`503`/`504`, the engine transitions the intent to `AMBIGUOUS_OUTCOME` and **never blindly retries the `POST`**.
   - Instead, it queries `GET /api/v0/equity/orders` and `GET /api/v0/equity/history/orders` to match the order:
     - Found on broker -> transitions to `RECONCILED_FOUND` with `duplicate_prevented=True` and attaches `broker_order_id`.
     - Absent on broker -> transitions to `RECONCILED_NOT_FOUND` for explicit operator review.
3. **Stale Market Data & Invalid Quantity Rejection**:
   - Quotes older than `max_quote_age_seconds` raise `StaleDataError` before any HTTP call.
   - Whole-share-only stocks (e.g., `HSBAl_EQ`) reject fractional quantities; LSE `GBX` pence prices convert to `GBP` via exact `Decimal` division by `100`; short-selling above held quantity is rejected.

---

## Limitations & Safety Constraints

- **Prototype only**: Engineered as a reproducible demo/test harness, not a production brokerage execution service.
- **Demo host allowlist**: `https://live.trading212.com` is permanently blocked in code (`security.validate_demo_base_url`). External demo mode requires explicit `T212_MODE=demo`, `T212_API_KEY`, and `T212_API_SECRET` environment variables (never committed to Git or logged).
- **No streaming quote feed**: Trading 212's beta API does not provide streaming quotes; quotes come from `FixtureQuoteProvider` and portfolio/order state from rate-limited REST polling.
- **Unsupported surfaces**: CFD accounts, live Invest/ISA accounts, short-selling, trailing stops, OCO/bracket orders, and Pie rebalancing mutations are explicitly recorded as unsupported in `CapabilityMatrix`.
- Re-verify current Trading 212 schemas, auth headers, quotas, and terms at `https://docs.trading212.com/api` before connecting to an external demo account.

---

## Repository Layout

```text
trading-212-trading-engine/
├── configs/                        # Safe offline & demo example configs
├── docs/                           # Architecture, assumptions, implementation notes, runbook
├── fixtures/                       # Synthetic Trading 212 v0 data & pinned contract fixtures
├── scripts/
│   ├── run_demo.py                 # One-command offline portfolio & recovery demo
│   └── run_tests.sh                # One-command unit, integration, and contract test runner
├── src/t212_engine/                # Typed domain logic, client, poller, execution, journal, API, CLI
└── tests/                          # 29 unit, integration, ambiguity, and contract tests
```

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Limits](docs/assumptions_and_limits.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/trading-212-trading-engine.yml)
