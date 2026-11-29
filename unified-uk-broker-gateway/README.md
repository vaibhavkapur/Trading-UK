# Unified UK Broker Gateway

A deterministic, offline-first trading gateway exposing one consistent execution, capability, reconciliation, and portfolio interface across **Interactive Brokers (IBKR)**, **Trading 212**, **IG**, **Saxo**, and **OANDA** **without hiding product or execution differences**.

> **Safety notice:** Defaults to offline local fixtures (`environment="offline_sim"`, `allow_live_brokers=false`). No credentials, paid market-data subscriptions, or funded brokerage accounts are required. Live production broker endpoints and ports (`:7496`, `:4001`, `live.trading212.com`, `api.ig.com`, `gateway.saxobank.com/openapi`, `api-fxtrade.oanda.com`) are hard-blocked at config load time. This is an engineering prototype, not a production trading service.

## Architecture

```mermaid
flowchart LR
    CLIENT["CLI / HTTP API / Dashboard"] --> ROUTER["GatewayHTTPRouter (Stdlib or Optional FastAPI)"]
    ROUTER --> GW["UnifiedBrokerGateway"]
    GW --> IDEM["Idempotency Ledger + Outbox (SQLite / PostgreSQL)"]
    GW --> PRE["PreTradeControlEngine (Explicit Routing, Creds, Capabilities, Stale Data, Risk)"]
    GW --> CB["Per-Broker CircuitBreakerRegistry (Zero Cross-Broker Failover)"]
    GW --> AUD["Audit Log (Correlation ID, Config Version, Secret Redaction)"]
    GW --> PORT["PortfolioAggregator (CASH_EQUITY vs CFD vs FX)"]
    GW --> RECON["ReconciliationWorker (UNKNOWN Resolution & Fill Dedup)"]
    GW --> ADPT["BrokerAdapter Port"]
    ADPT --> IBKR["IBKRFixtureAdapter (conId, GBX->GBP, SDRT)"]
    ADPT --> T212["Trading212FixtureAdapter (ticker, ISA, Fractional)"]
    ADPT --> IG["IGFixtureAdapter (epic, CFD Margin, G-Stop)"]
    ADPT --> SAXO["SaxoFixtureAdapter (Uic+AssetType, Multi-Asset)"]
    ADPT --> OANDA["OandaFixtureAdapter (instrument, Spot FX)"]
```

### Explicit Broker Capability Matrix

| Broker | Product Classes | Account Types | Order Types | Fractional | Shorting | Guaranteed Stop | Native ID Scheme |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **IBKR** | `CASH_EQUITY`, `FX` | `CASH`, `MARGIN` | `MARKET`, `LIMIT`, `STOP`, `STOP_LIMIT` | No | Margin only | No | `conId` + `secType` (`26559801`) |
| **Trading 212** | `CASH_EQUITY` | `CASH`, `ISA` | `MARKET`, `LIMIT`, `STOP`, `STOP_LIMIT` | Yes | No | No | `ticker` (`SHELl_EQ`) |
| **IG** | `CFD` | `CFD` | `MARKET`, `LIMIT`, `STOP` | Yes | Yes | Yes | `epic` + `dealId` (`IX.D.FTSE.DAILY.IP`) |
| **Saxo** | `CASH_EQUITY`, `CFD`, `FX` | `CASH`, `MARGIN` | `MARKET`, `LIMIT`, `STOP`, `STOP_LIMIT`, `TRAILING_STOP` | No | Margin only | No | `Uic:AssetType` (`21749:Stock`) |
| **OANDA** | `FX` | `FX_MARGIN` | `MARKET`, `LIMIT`, `STOP`, `MARKET_IF_TOUCHED` | No | Yes | Yes | `instrument` + `transactionId` (`GBP_USD`) |

### Project Layout

```text
unified-uk-broker-gateway/
├── plan.md                         # Implementation plan & acceptance checklist
├── README.md                       # Setup, architecture, demo output & test guide
├── pyproject.toml                  # Zero-dependency core; optional [api, postgres, redis, dev]
├── Dockerfile                      # Container image for offline demo / HTTP server
├── docker-compose.yml              # Gateway + PostgreSQL 16 local stack
├── src/uk_broker_gateway/          # Domain contracts, 5 fixture adapters, reliability engine, HTTP/OpenAPI/dashboard, CLI
├── tests/                          # Unit, adapter contract, reliability, fault-injection & API tests
├── fixtures/                       # Synthetic UK equity, CFD, FX instruments, quotes, FX rates & accounts
├── configs/                        # Safe offline default config + demo-only template + .env.example
├── docs/                           # Architecture, implementation notes, fault-injection runbook, PostgreSQL DDL
└── scripts/                        # Single-command offline demo and test runners
```

## Quick Start (Clean Checkout, Zero External Dependencies)

Requires **Python 3.9+**. No `pip install`, secrets, or external accounts required.

### 1. Run the Offline Multi-Broker Demo

```bash
python3 scripts/run_demo.py
```

### 2. Run the Full Automated Test Suite

```bash
bash scripts/run_tests.sh
```

### 3. Additional CLI Commands

```bash
# Validate config safety guardrails (verifies live endpoints are blocked)
PYTHONPATH=src python3 -m uk_broker_gateway check-config

# Export or validate the OpenAPI 3.1.0 specification
PYTHONPATH=src python3 -m uk_broker_gateway export-openapi --check

# Print the full broker capability registry as JSON
PYTHONPATH=src python3 -m uk_broker_gateway capabilities

# Launch the local HTTP API & Operations Dashboard at http://127.0.0.1:8080/dashboard
PYTHONPATH=src python3 -m uk_broker_gateway serve --port 8080
```

## Example Demo Output

Measured on macOS (Apple Silicon) with Python 3.9.6 using `configs/offline_gateway.json` and synthetic local fixtures (`fixtures/*.json`). Automated test suite: `20 tests` in `0.019s` (`OK`).

```text
====================================================================================
Unified UK Broker Gateway — Offline Multi-Broker Comparison & Recovery Demo
====================================================================================
Config Version : 1.0.0-offline-fixtures (environment=offline_sim, allow_live_brokers=False)

[1] Identical Cash Equity Intent Across All 5 Brokers (BUY 100 SHEL.L LIMIT @ 2650.00 GBX)
  - ibkr       : ACCEPTED -> FILLED | broker_id=IBKR-PERM-1001 | native=26559801 | comm=£3.00 sdrt=£13.25
  - trading212 : ACCEPTED -> FILLED | broker_id=T212-ORD-1001 | native=SHELl_EQ | comm=£0.00 sdrt=£13.25
  - ig         : BLOCKED (CAPABILITY_NOT_SUPPORTED): ig does not support product class CASH_EQUITY (supported: ['CFD']); ig does not support asset class EQUITY; ig has no broker-native identifier mapping for SHEL.L
  - saxo       : ACCEPTED -> FILLED | broker_id=SAXO-ORD-1001 | native=21749:Stock | comm=£3.00 sdrt=£13.25
  - oanda      : BLOCKED (CAPABILITY_NOT_SUPPORTED): oanda does not support product class CASH_EQUITY (supported: ['FX']); oanda does not support asset class EQUITY; oanda has no broker-native identifier mapping for SHEL.L; oanda does not support time_in_force DAY (supported: ['FOK', 'GTC', 'IOC'])

[2] Product & Capability Differentiation (No Hidden Product Differences)
  - T212 fractional 12.5 SHEL.L (ISA) : FILLED (broker_id=T212-ORD-1002, sdrt=£1.66)
  - IBKR fractional 12.5 SHEL.L       : BLOCKED (CAPABILITY_NOT_SUPPORTED: ibkr does not support fractional quantity (12.5))
  - IG short 0.5 UK100.CFD + G-Stop   : FILLED (epic=IX.D.FTSE.DAILY.IP, gstop_fee=£20.61, sdrt=£0.00)
  - OANDA BUY 10000 GBP_USD (FX)      : FILLED (tx=OANDA-TX-1001, fill_px=1.275000 USD)

[3] Safety & Fail-Closed Controls
  - Idempotency replay (same key)     : replayed=True, order_id=GW-IBKR-16376A8054 (zero duplicate orders created)
  - Delayed/stale quote (VOD.L)       : BLOCKED (MARKET_DATA_STALE_OR_UNENTITLED)
  - Expired credentials (Saxo)        : BLOCKED (CREDENTIAL_STALE_OR_MISSING)

[4] Ambiguous Submission, Circuit Breaker & Reconciliation Recovery
  - Step 1 (DROP_AFTER_ACCEPT)        : order_id=GW-IBKR-A9C0F00B30 -> state=UNKNOWN (broker_order_id=None, no failover)
  - Step 2 (Replay while UNKNOWN)     : BLOCKED (AMBIGUOUS_ORDER_RECONCILIATION_REQUIRED)
  - Step 3 (Per-broker breaker trip)  : ibkr=OPEN | trading212=CLOSED (isolated; no silent failover)
  - Step 4 (Reconciliation recovery)  : status=MATCHED | unknown_resolved=1 | fills_ingested=1 | dup_fills_suppressed=4
  - Step 5 (Resolved order + breaker) : order_id=GW-IBKR-A9C0F00B30 -> state=FILLED (broker_id=IBKR-PERM-1002), ibkr_breaker=CLOSED

[5] Aggregated Multi-Broker Portfolio (GBP Equivalent, Separated by Product Class)
  - Totals           : cash=£254924.94 | margin_used=£2394.38 | margin_avail=£235526.72
  - CASH_EQUITY     : positions=4 | gross_mv=£10648.09 | net_mv=£10648.09 | margin_req=£0.00
  - CFD             : positions=1 | gross_mv=£41230.00 | net_mv=£-41230.00 | margin_req=£2061.38
  - FX              : positions=1 | gross_mv=£9999.22 | net_mv=£9999.22 | margin_req=£333.00
====================================================================================
```

## Documented Failure & Recovery Scenario

Exercised both in `scripts/run_demo.py` and `tests/test_phase3_reliability_controls.py`:

1. Fault `DROP_AFTER_ACCEPT` is injected on `ibkr` alongside `DUPLICATE_FILL_EVENT`.
2. A market buy for `20 AZN.L` passes pre-trade checks and is persisted atomically in `(idempotency_ledger, orders, outbox)` before dispatch.
3. IBKR accepts and fills the order (`IBKR-PERM-1002`), then the transport drops before the client receives an acknowledgement.
4. The gateway marks the order `UNKNOWN` (`outbox.status = UNKNOWN`), increments IBKR's circuit breaker failure counter, and **never retries or fails over** to Trading 212 or Saxo.
5. Replaying the same client request while `UNKNOWN` fails closed with `AmbiguousOrderError` (HTTP `409`); cancelling while `UNKNOWN` is similarly blocked.
6. A second transport error (`HTTP_503`) trips IBKR's circuit breaker to `OPEN`, isolating IBKR while leaving all other brokers `CLOSED`.
7. Running `gateway.reconcile(broker=BrokerId.IBKR)` queries IBKR by client order ID, discovers `IBKR-PERM-1002` is `FILLED`, promotes `UNKNOWN -> FILLED`, ingests the fill once while suppressing duplicate execution events by `(broker, broker_exec_id)`, verifies position alignment (`status=MATCHED`), and restores IBKR's circuit breaker to `CLOSED`.

## Limitations & Scope

- Engineering prototype only; not a regulated OMS, smart order router, or production execution service.
- Default adapters use local deterministic synthetic fixtures (`fixtures/*.json`); no live market data, order-book depth, corporate actions, margin-call liquidations, or live broker connections are enabled.
- Optional FastAPI mounting (`create_fastapi_app()`), PostgreSQL persistence (`docs/schema.sql`), and sibling demo engine discovery (`src/uk_broker_gateway/adapters/engine_bridges.py`) are provided as opt-in extensions while keeping the core zero-dependency.

## Documentation

- [Architecture & Design Assumptions](docs/architecture.md)
- [Implementation Notes by Milestone](docs/implementation_notes.md)
- [Fault-Injection & Operations Runbook](docs/runbook.md)
- [PostgreSQL Schema](docs/schema.sql)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/unified-uk-broker-gateway.yml)
