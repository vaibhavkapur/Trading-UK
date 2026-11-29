# OANDA Forex Trading Engine

Practice-only OANDA v20 FX order and portfolio engine with HTTP NDJSON transaction-stream reconciliation, netting and hedging account models, financing-aware GBP exposure, and exact decimal accounting.

> **Safety notice:** Default mode is 100% offline simulation using deterministic local fixtures (`fixtures/`). Live OANDA endpoints (`api-fxtrade.oanda.com`, `stream-fxtrade.oanda.com`) and `environment="live"` are explicitly blocked in configuration and transport validation. External practice access is optional and requires your own authorised practice credentials via environment variables.

## Architecture

```mermaid
flowchart LR
    CLI["CLI / Optional FastAPI Service"] --> ENG["OandaTradingEngine"]
    ENG --> RISK["PreTradeRiskEngine\n(staleness, limits, margin)"]
    ENG --> STRM["StreamCoordinator\n(heartbeats, cursor, recovery gate)"]
    ENG --> LEDG["PortfolioLedger\n(Decimal netting/hedging, P&L, financing)"]
    ENG --> AUD["AuditStore\n(Correlation IDs: JSONL / SQLite / PG DDL)"]
    LEDG --> CAT["InstrumentCatalog\n(pipLocation, precision, signed units)"]
    LEDG --> FX["FXConverter\n(direct, inverse, triangulated)"]
    ENG --> TR{"OandaTransport"}
    TR -->|Default Offline| FIX["FixtureTransport\n(fixtures/*.json & *.ndjson)"]
    TR -->|Optional Practice HTTP| HTTP["V20PracticeHttpTransport\n(v20 REST + HTTP NDJSON stream)"]
```

See [docs/architecture.md](docs/architecture.md) for quote/rounding conventions and [docs/runbook.md](docs/runbook.md) for disconnect recovery procedures.

## Key Capabilities

- **v20 REST & HTTP Streaming (not WebSocket):** `OandaTransport` separates domain logic from I/O with a deterministic `FixtureTransport` default and an optional `V20PracticeHttpTransport` (`httpx` async or stdlib fallback) locked strictly to `api-fxpractice.oanda.com` and `stream-fxpractice.oanda.com`.
- **Instrument Metadata & Signed Units:** Discovers `pipLocation`, `displayPrecision`, `tradeUnitsPrecision`, `marginRate`, and `financingDaysOfWeek` (`GBP_USD`, `EUR_GBP`, `EUR_USD`, `USD_JPY`, `GBP_JPY`). Positive units (`> 0`) represent BUY/long; negative units (`< 0`) represent SELL/short; all arithmetic uses `decimal.Decimal` (`ROUND_HALF_EVEN`).
- **Stream Reconciliation & Idempotency:** Consumes pricing and transaction NDJSON streams, monitors heartbeats, deduplicates transaction IDs so duplicate deliveries never alter balances twice, blocks new orders on disconnect/timeout/gap, recovers via `transactions/sinceid` + account snapshot reconciliation, and requires a fresh post-recovery quote before resuming execution.
- **Netting & Hedging Accounts:** Supports both `AccountMode.NETTING` (FIFO reduction/close and position flip) and `AccountMode.HEDGING` (independent simultaneous long and short trades with explicit `close_trade_id` support).
- **FX Conversion, Margin, Financing & P&L Attribution:** Direct, inverse, and triangulated currency conversion to `GBP` home currency, per-instrument and per-currency exposure limits, margin utilization checks, weekday/Wednesday-3x/weekend daily financing calculation, and full P&L attribution (`realised_trade_pnl`, `unrealised_pnl`, `financing_pnl`, `commission`, `net_total_pnl`).
- **Correlation-ID Audit Trail:** Records config version, inputs, rejections, fills, and reconciliations to in-memory records, JSONL, SQLite, and ships PostgreSQL DDL (`POSTGRES_SCHEMA_SQL`).

## Quick Start

No external packages, API keys, or brokerage account are required on a clean checkout (`Python >= 3.9` standard library).

### Run the Offline Portfolio Demo

```bash
python3 scripts/run_demo.py
```

Optional flags:

```bash
# Emit structured JSON report
python3 scripts/run_demo.py --json

# Inspect discovered instrument pip/precision metadata
PYTHONPATH=src python3 -m oanda_engine instruments
```

### Run Tests

```bash
./scripts/run_tests.sh
```

Or directly via `unittest` or `pytest`:

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v
```

### Optional Extras (FastAPI / httpx / PostgreSQL / pytest)

```bash
pip install -e ".[http,api,dev]"
```

## Example Output (Measured Offline Replay)

Measured on Python 3.9.6 (macOS, offline `FixtureTransport`, 5 instruments, full GBP/USD order + duplicate tx + disconnect/recovery + financing + closing fill replay):

```text
=== OANDA Forex Trading Engine (Practice / Offline Fixture Demo) ===
Account: 101-004-0000000-001 | Mode: netting | Home: GBP | Transport: fixture
Discovered Instruments (5): EUR_GBP, EUR_USD, GBP_JPY, GBP_USD, USD_JPY
Pip Metadata: GBP_USD pipLocation=-4 (pip=0.0001), USD_JPY pipLocation=-2 (pip=0.01)

[1] Initial Stream & Duplicate Protection
    Pricing stream: 5 quotes, 1 heartbeat(s)
    Transaction stream: 2 applied, 1 duplicate(s) ignored
    GBP/USD position: +25000 units | Exposure: £25000.0000 | Margin used: £832.5000 (1.67%)
    Currency legs: {'GBP': '25000.0000', 'USD': '-31852.5000'} | Est. Wed 3x financing: £-3.8014

[2] Stream Disconnect & Recovery Replay
    Order during outage: REJECTED [STREAM_RECONCILIATION_REQUIRED]
    lastTransactionID catch-up: 102 -> 105 (applied=3, in_sync=True, balance=£50029.8318)
    Order with stale pre-recovery quote: REJECTED [STALE_QUOTE]
    Post-recovery open exposure: +15000 GBP_USD (£15000.0000), Unrealised P&L: £81.9416

[3] Post-Recovery Closing Fill & Final GBP P&L Attribution
    Close fill: tx #107 | units=-15000 @ 1.28120 | realised=£81.9544
    Retry deduplication: ALREADY_FILLED (reconciled_existing=True, tx #107)
    Final Balance/NAV: £50111.7862 / £50111.7862 | Open GBP_USD: 0 units
    P&L Attribution (GBP): Realised Trade=£115.5876 | Financing=£-3.8014 | Unrealised=£0.0000 | Net Total=£111.7862
    Audit records: 10 | Measured runtime: 1.21 ms (Python 3.9.6)
```

## Project Layout

```text
oanda-forex-trading-engine/
├── configs/                   # Safe practice JSON configs + .env.example
├── docs/                      # Architecture notes and disconnect/recovery runbook
├── fixtures/                  # Synthetic OANDA v20 snapshots, streams, and replay fixture
├── scripts/                   # run_demo.py and run_tests.sh
├── src/oanda_engine/          # Domain models, transports, streams, ledger, risk, audit, API, CLI
├── tests/                     # Phase 1–4 unit, integration, failure-case, and replay tests
├── plan.md                    # Implementation plan and milestone status
├── pyproject.toml             # Package metadata and optional extras
└── README.md
```

## Limitations & Disclaimers

- **Engineering prototype only:** Not a production trading service and not financial advice.
- **Practice-only:** Live endpoints are hard-blocked. Before integrating with an authorised OANDA practice account, verify current OANDA v20 REST/stream schemas, account permissions, UK/FCA retail rules, and API rate limits.
- **Simplified financing & margin model:** Offline fixture financing rates and `marginRate` values (`0.0333` / `0.0500`) are synthetic placeholders illustrating 30:1 / 20:1 FX margin and Wednesday 3x rollover accounting; live broker financing rates change daily and include broker-specific markups and holiday calendars.
- **Single-process in-memory state:** Real-time ledger state is held in memory with optional JSONL/SQLite audit persistence (and PostgreSQL DDL provided for external storage integration).

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/oanda-forex-trading-engine.yml)
