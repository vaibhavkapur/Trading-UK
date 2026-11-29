# Interactive Brokers Trading Engine

Event-driven multi-asset execution adapter for Interactive Brokers, starting with UK LSE equities (`GBX` pence quoting -> `GBP` settlement) and an offline local exchange simulator.

> **Safety notice:** Defaults to offline local fixtures (`mode="simulator"`). No credentials, paid market-data subscriptions, or brokerage accounts are required. Live IBKR ports (`7496`, `4001`) are hard-blocked. This is a reproducible engineering prototype, not a production trading service.

## Architecture

```mermaid
flowchart LR
    CLI["CLI / Replay / Audit Dashboard"] --> ENG["TradingEngine"]
    ENG --> CR["ContractResolver + TTL Cache"]
    ENG --> MD["MarketDataManager + Stale-Quote Gate"]
    ENG --> RISK["PreTradeRiskEngine"]
    ENG --> OMS["OrderManagementSystem"]
    ENG --> PORT["PaperPortfolio + Reconciler"]
    ENG --> JRN["ExecutionJournal (SQLite)"]
    ENG --> SES["SessionStateMachine"]
    ENG --> PACE["PacingController (<=45 msg/s)"]
    ENG --> BR["TwsCallbackBridge"]
    BR <--> SIM["LocalExchangeSimulator (Default)"]
    BR <-. Optional Paper-Only .-> TWS["TwsPaperTransport (7497/4002)"]
```

### Project Layout

```text
interactive-brokers-trading-engine/
├── plan.md                 # Implementation plan & acceptance criteria
├── README.md               # Setup, architecture, usage, and example output
├── pyproject.toml          # Zero-dependency core; optional extras [api, tws, postgres, dev]
├── Dockerfile              # Container build for offline demo / dashboard
├── docker-compose.yml      # Engine + PostgreSQL local dev stack
├── src/ib_engine/          # Domain logic, transports, risk, OMS, portfolio, replay, dashboard, CLI
├── tests/                  # Unit, integration, fault-injection, and replay tests
├── fixtures/               # Synthetic UK LSE contracts, quotes, and JSONL replay tape
├── configs/                # Safe offline default config + paper-only template
├── docs/                   # Architecture, implementation notes, runbook, PostgreSQL DDL
└── scripts/                # Single-command demo and test runners
```

## Quick Start (Clean Checkout, Zero External Dependencies)

Requires **Python 3.9+**. No `pip install`, secrets, or network access required.

### 1. Run the Offline Portfolio Demo

```bash
python3 scripts/run_demo.py
```

### 2. Run the Full Automated Test Suite

```bash
bash scripts/run_tests.sh
```

### 3. Additional CLI Commands

```bash
# Replay recorded LSE session tape deterministically
PYTHONPATH=src python3 -m ib_engine replay

# Validate config safety guardrails
PYTHONPATH=src python3 -m ib_engine check-config

# Launch local Audit Dashboard at http://127.0.0.1:8080/
PYTHONPATH=src python3 -m ib_engine dashboard --port 8080
```

## Example Demo Output

Measured on macOS (Apple Silicon) with Python 3.9.6 using `configs/offline_sim.json` and synthetic LSE fixtures (`fixtures/uk_contracts.json`, `fixtures/uk_quotes.json`):

```text
============================================================================
Interactive Brokers Trading Engine — Offline UK Equities Demo
============================================================================
Instrument Resolved : SHEL (conId=26559801, LSE, quote=GBX -> settle=GBP, min_tick=0.50)
Config Version      : 1.0.0-offline-sim (mode=simulator)

[1] Pre-Trade Safety Gates (Failure Cases Blocked)
  - ambiguous_contract    : BLOCKED (CONTRACT_RESOLUTION_BLOCKED: Ambiguous contract query (None, 'RIO', None, None, None, None): matched 2 [RIO(conId=26559805, LSE/GBX), RIO(conId=26559806, NYSE/USD)])
  - missing_entitlement   : BLOCKED (PERMISSION_BLOCKED: Missing market-data entitlement for VOD(conId=26559804).)
  - stale_quote           : BLOCKED (MARKET_DATA_BLOCKED: Stale quote for HSBA: age=30.00s > max=5.00s)
  - uncertain_blind_retry : BLOCKED (reconciliation required)

[2] Limit Order Lifecycle + Disconnect/Reconnect + Partial Fill + Cancel
  - Order ID          : 1000 (permId=900000, attempts=1, status=CANCELLED)
  - Quantities        : total=300 | filled=120 | cancelled=180 | remaining=0
  - Avg Fill Price    : 2649.500000 GBX (26.495000 GBP)
  - Fees (GBP)        : commission=3.00 | UK stamp duty=15.90
  - Dedup & Recovery  : reconnects=1 | duplicate execs suppressed=1 | duplicate submits blocked=1

[3] Paper Portfolio & Local-vs-Broker Reconciliation
  - Cash Balances     : {'EUR': '20000.00', 'GBP': '96801.70', 'USD': '25000.00'}
  - Position          : SHEL qty=120 avg_cost=26.495000 GBP mark=26.495000 unrealized_pnl=0.00
  - Reconciliation    : MATCHED (positions_checked=1, currencies_checked=3, discrepancies=0)
============================================================================
```

## Documented Failure & Recovery Scenario

The demo and `tests/test_phase2_bridge_pacing_reconnect.py` exercise a real-world IBKR failure mode:

1. A limit order for `300 SHEL @ 2650.00 GBX` passes risk checks and is transmitted to the broker.
2. Fault `DROP_AFTER_ACCEPT` fires: the exchange accepts `orderId=1000` (`permId=900000`), but the socket drops **before** the client receives `openOrder`/`orderStatus`.
3. The OMS marks `orderId=1000` as `SUBMIT_UNCERTAIN` and the session transitions to `RECONNECTING`.
4. Attempting to retry the same `intent_id` raises `UncertainSubmissionError` — preventing duplicate orders on the exchange.
5. `engine.reconnect()` reconnects with exponential backoff, enters `RECONCILING`, queries `reqOpenOrders`, `reqExecutions`, `reqPositions`, and `reqAccountSummary`, discovers `orderId=1000` is live, and promotes it to `SUBMITTED` with **zero duplicate submission**.
6. A partial fill of `120` shares arrives (`EX-DEMO-SHEL-001`), is redelivered a second time (suppressed by `exec_id` deduplication), and the remaining `180` shares are cancelled — reconciling exact cash (`£96,801.70` after `£3,179.40` principal, `£3.00` commission, and `£15.90` UK 0.5% stamp duty) and position (`120 SHEL`) against the broker.

## Limitations & Scope

- Prototype engineering implementation; not a production trading service or regulated OMS.
- Offline simulator models top-of-book limit/market fills, commissions, and UK 0.5% Stamp Duty Reserve Tax (`SDRT`), not full L2 order-book queue priority, corporate actions, margin calls, or LSE auction phases.
- Optional IBKR Paper TWS integration (`src/ib_engine/tws_adapter.py`) requires installing `ibapi`, enabling a local paper IB Gateway/TWS instance, and setting `IB_ENABLE_PAPER_CONNECTION=true`. Live ports (`7496`, `4001`) are intentionally rejected.
- Default persistence uses embedded SQLite (`:memory:` in demo); PostgreSQL schema is provided in [`docs/schema.sql`](docs/schema.sql) for containerized runs.

## Documentation

- [Architecture & Design Assumptions](docs/architecture.md)
- [Implementation Notes by Milestone](docs/implementation_notes.md)
- [Operations & Paper Integration Runbook](docs/runbook.md)
- [PostgreSQL Schema](docs/schema.sql)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/interactive-brokers-trading-engine.yml)
