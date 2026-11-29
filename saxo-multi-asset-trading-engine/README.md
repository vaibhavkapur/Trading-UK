# Saxo Multi-Asset Trading Engine

An offline-first, SIM-only Saxo OpenAPI multi-asset trading adapter prototype built with a clean separation between domain logic and external transports. It models multiple asset classes (`Stock`, `FxSpot`, and SIM-enabled `Etf`) without assuming all products or real-time market data feeds are enabled in Saxo SIM.

> **Safety notice:** This repository is a reproducible engineering prototype locked strictly to Saxo SIM / local mock endpoints. Live endpoints (`gateway.saxobank.com/openapi`, `live.logonvalidation.net`, `environment=LIVE`) are rejected deterministically at configuration and transport initialization time.

## Architecture

```mermaid
flowchart LR
    CLI["CLI / Optional FastAPI"] --> Engine["SaxoTradingEngine"]
    Engine --> Auth["OAuthTokenManager\n(SIM lifecycle + redaction)"]
    Engine --> RefData["ReferenceDataService\n(UIC + AssetType Registry)"]
    Engine --> Stream["StreamingSubscriptionManager\n(Snapshots, Deltas, Reset & Reconnect)"]
    Engine --> OMS["OrderManagementSystem\n(Precheck, Idempotency, Retry Guard)"]
    OMS --> Validator["OrderValidator\n(Asset/Account, Tick/Lot, Stale Quote, Limits)"]
    OMS --> Recon["PortfolioReconciler\n(Orders, Fills, Positions, Balances)"]
    Engine --> Report["PortfolioReporter\n(JSON + Markdown + Stream Trace)"]

    RefData --> RestPort["SaxoRestPort"]
    Stream --> RestPort
    Stream --> StreamPort["SaxoStreamPort"]
    OMS --> RestPort
    OMS --> StorePort["StateStorePort"]

    RestPort --> MockRest["MockSaxoSimAdapter\n(Default Offline SIM)"]
    RestPort -. optional .-> HttpRest["SaxoSimHttpAdapter\n(httpx, SIM-only URL locked)"]
    StreamPort --> MockWS["MockSaxoStreamAdapter\n(Deterministic Replay)"]
    Stream --> Fixtures["Labelled Synthetic Fixtures\n(Fallback when SIM UNAVAILABLE)"]
    StorePort --> SQLite["SQLiteStateStore / InMemory"]
    StorePort -. optional .-> Postgres["PostgresStateStore\n(Docker / psycopg)"]
```

## Key Capabilities

- **SIM-only Guardrails & OAuth Token Lifecycle (`src/saxo_engine/config.py`, `src/saxo_engine/auth.py`):**
  - Strictly enforces `/sim/openapi` and `sim.logonvalidation.net` (or `localhost` / `127.0.0.1`) allowlists; live Saxo endpoints fail fast with `LiveEndpointForbiddenError`.
  - Manages proactive bearer token refresh within a configurable lead window, deterministic `TokenExpiredError` handling when expired/unrefreshable, and automatic secret redaction in `__repr__` and structured JSONL audit logs.
- **Composite `(UIC, AssetType)` Instrument Identity (`src/saxo_engine/domain/models.py`, `src/saxo_engine/application/reference_data.py`):**
  - Treats `(UIC, AssetType)` as the canonical key (demonstrated in fixtures where `211:Stock` is `AZN:xlon` and `211:Etf` is `ISF:xlon`).
  - Deterministically rejects invalid UICs, unknown `AssetType` values, and missing instruments.
- **Snapshot + Streaming Recovery & Labelled Fixture Fallback (`src/saxo_engine/application/streaming.py`):**
  - Bootstraps books from REST snapshots and applies ordered WebSocket deltas using exact `Decimal` prices and sizes.
  - Handles stale/duplicate deltas, sequence-gap resync, Saxo `_resetsubscriptions` control events, and `_disconnect` reconnects with exponential backoff and fresh `ContextId` re-subscription.
  - Falls back to explicitly labelled synthetic fixtures (`source="FIXTURE_FALLBACK"`, `is_synthetic=True`, `fixture_label="synthetic-uk-sim-market-v1"`) when SIM market data entitlement is `UNAVAILABLE`.
- **Pre-Trade Validation, OMS & Reconciliation (`src/saxo_engine/application/order_validation.py`, `oms.py`, `reconciliation.py`):**
  - Maps `Stock`, `FxSpot`, and SIM-enabled `Etf` order intents to Saxo OpenAPI `/trade/v2/orders` payloads.
  - Rejects unsupported asset/account pairs (e.g., FX on a cash-equity account), disabled SIM asset classes (`StockOption`), inactive accounts, invalid tick/lot sizes, stale quotes, and risk-limit breaches **before sending**.
  - Enforces **reconciliation-before-retry** on ambiguous transport timeouts using idempotent `ExternalReference` keys, reconciling local OMS state against broker orders, net positions, and balances.

## Quick Start (Zero External Dependencies or Secrets)

Requires Python 3.9+ (the core engine and test suite run cleanly with only the Python standard library).

### Run the Offline Portfolio Demo

```bash
./scripts/run_demo.sh --output-dir artifacts/demo
```

### Run the Automated Test Suite

```bash
./scripts/run_tests.sh
```

### Optional Extras (FastAPI, httpx/WebSockets, PostgreSQL, Docker)

```bash
pip install -e ".[api,http,postgres,dev]"
saxo-engine validate-config --config configs/sim_config.json
saxo-engine serve --config configs/sim_config.json --host 127.0.0.1 --port 8000
# Or via Docker Compose (PostgreSQL + FastAPI SIM API):
docker compose up --build
```

## Example Measured Demo Output

Measured on **macOS (arm64)** with **Python 3.9.6**, executing the full deterministic offline workload (OAuth proactive refresh, client/account/instrument discovery across 3 accounts and 6 instruments, 5 streaming subscriptions including 2 synthetic fixture fallbacks, 7-frame stream replay with 1 `_resetsubscriptions` and 1 `_disconnect` reconnect, 4 valid equity/FX/ETF orders including 1 limit cancel, 2 pre-trade rejections, 1 ambiguous timeout failure/recovery drill, SQLite persistence, JSONL audit logging, and dual-account reconciliation):

```text
==============================================================================
SAXO MULTI-ASSET TRADING ENGINE — OFFLINE SIM PORTFOLIO DEMO
==============================================================================
Environment : SIM (local_mock) | Config v1.0.0 | Base CCY: GBP
Correlation : demo-707c5eec88c6 | OAuth Refreshes: 1 | Elapsed: 15.68 ms
------------------------------------------------------------------------------
ACCOUNT BALANCES (GBP Base):
  ACC_MULTI_GBP_01     (Normal   active=True ) Cash=£ 206294.08  PosMV=£ 11845.00  Equity=£ 218137.10  MarginAvail=£ 204622.48
  ACC_EQUITY_CASH_02   (CashOnly active=True ) Cash=£  45922.00  PosMV=£  4072.50  Equity=£  49994.50  MarginAvail=£  45922.00
  ACC_INACTIVE_03      (Normal   active=False) Cash=£      0.00  PosMV=£     0.00  Equity=£      0.00  MarginAvail=£      0.00
------------------------------------------------------------------------------
MARKET BOOKS & STREAM RECOVERY:
  Active ContextId=sim-ctx-002 | Resets=1 | Reconnects=1 | Backoffs=[0.25]s
  211:Etf        [SYNTHETIC:synthetic-uk-sim-market-v1] seq=50  bid=8.14     ask=8.15     resets=1 deltas=0
  211:Stock      [SYNTHETIC:synthetic-uk-sim-market-v1] seq=100 bid=118.40   ask=118.50   resets=1 deltas=0
  212:Stock      [SIM_DELAYED                         ] seq=200 bid=26.82    ask=26.84    resets=1 deltas=0
  21:FxSpot      [SIM_REALTIME                        ] seq=1   bid=0.84180  ask=0.84200  resets=1 deltas=0
  31:FxSpot      [SIM_REALTIME                        ] seq=21  bid=1.27450  ask=1.27460  resets=2 deltas=1
------------------------------------------------------------------------------
RECONCILIATION & GUARDRAILS:
  Reconcile ACC_MULTI_GBP_01    : CLEAN (orders=5, positions=3, ambiguous_resolved=1)
  Reconcile ACC_EQUITY_CASH_02  : CLEAN (orders=2, positions=1, ambiguous_resolved=0)
  [REJECTED_PRE_TRADE] FX order on Cash-Equity-only account (ACC_EQUITY_CASH_02)
  [REJECTED_PRE_TRADE] Disabled SIM asset class (StockOption UIC 9901)
  [MARKED_AMBIGUOUS_PENDING_RECON] Transport timeout after broker fill (DEMO-FX-EURGBP-AMBIG-001)
  [RETRY_BLOCKED] Blind retry before reconciliation (DEMO-FX-EURGBP-AMBIG-001)
  [RESOLVED_CLEAN] Post-timeout broker reconciliation (ACC_MULTI_GBP_01)
------------------------------------------------------------------------------
ARTIFACTS WRITTEN:
  audit_trail_jsonl   : artifacts/demo/audit_trail.jsonl
  report_json         : artifacts/demo/portfolio_report.json
  report_md           : artifacts/demo/portfolio_report.md
  sqlite_db           : artifacts/demo/demo_oms.sqlite3
  trace_json          : artifacts/demo/stream_recovery_trace.json
==============================================================================
```

## Documented Failure & Recovery Scenarios

1. **WebSocket Stream Reset & Disconnect Recovery (`fixtures/stream_replay.json`):**
   - `31:FxSpot` (`GBPUSD`) starts on `sim-ctx-001` at `seq=1` (`1.27380 / 1.27400`), applies deltas `seq=2..3`, receives `_resetsubscriptions` (purging stale book levels and re-syncing to `seq=10`), applies `seq=11`, experiences `_disconnect` (backing off `0.25s`, reconnecting with `sim-ctx-002`, re-subscribing to `seq=20`), and applies `seq=21` to reconstruct the exact final book (`1.27450 / 1.27460`).
2. **Ambiguous Order Timeout & Reconciliation-Before-Retry (`DEMO-FX-EURGBP-AMBIG-001`):**
   - A transport timeout is injected *after* the SIM broker fills a `SELL 10,000 EURGBP` market order.
   - The OMS transitions the local record to `AMBIGUOUS_PENDING_RECON` with `requires_reconciliation=True`.
   - A subsequent blind retry with the same `ExternalReference` is deterministically blocked (`AmbiguousExecutionError`).
   - Running `reconcile_account("ACC_MULTI_GBP_01")` queries broker orders and net positions, discovers the broker fill, updates the local order to `FILLED`, backfills the missing `FillRecord`, and completes with `is_clean=True` and zero duplicate executions.

## Limitations & Assumptions

- **Prototype scope:** Designed as an offline engineering prototype; not a production trading service and not certified for live execution or FCA/MiFID II production reporting.
- **Synthetic fixtures:** Market prices, FX rates, commissions (`0.05%`, min `£3.00` for equities/ETFs; spread-only for FX), and margin (`5%` for FX spot) are synthetic approximations for deterministic offline verification.
- **SIM API schema verification:** Before enabling optional `sim_http` mode against an authorized Saxo developer SIM account, re-verify current Saxo OpenAPI schemas, OAuth2 PKCE/token endpoints, rate limits, and jurisdictional product entitlements.

## Documentation

- [Architecture & Domain Contracts](docs/architecture.md)
- [Saxo SIM vs Live Differences](docs/sim_vs_live.md)
- [Implementation Notes (Phases 1–4)](docs/implementation_notes.md)
- [Operational Runbook](docs/runbook.md)
- [Original Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/saxo-multi-asset-trading-engine.yml)
