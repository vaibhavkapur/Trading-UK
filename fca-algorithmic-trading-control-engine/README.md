# FCA-Oriented Algorithmic Trading Control Engine

An offline-first institutional engineering prototype implementing deterministic pre-trade risk controls, atomic exposure reservation, a fail-closed kill-switch state machine, dual-control authorised restart, and tamper-evident operational audit evidence aligned with selected themes from the FCA's algorithmic-trading multi-firm review.

> **Disclaimer & Scope Limitation:** This repository is an educational institutional prototype operating strictly in **offline simulation mode** against synthetic fixtures. It is **not** a certified regulatory compliance product, **not** legal advice, and does **not** connect to any live broker, exchange, or paid market-data feed. Production deployment requires independent regulatory applicability review, venue certification, and infrastructure hardening.

## Key Capabilities

- **Versioned Governance & Change Approvals (`FCA-GOV-01`, `FCA-GOV-02`):** Immutable policy versions (`configs/policy_v1.json`, `configs/policy_v2.json`) with SHA-256 checksums, four-eyes `change_approval` validation (`requested_by != approved_by`), test evidence references, and a versioned strategy approval registry (`configs/strategies.json`).
- **Deterministic Pre-Trade Checks (`FCA-PTC-01`..`04`):** Exact `Decimal` arithmetic (`ROUND_HALF_EVEN`, GBP base currency, raw `float` inputs rejected) enforcing order size limits, order notional limits, dynamic basis-point price collars, restricted instruments & permitted universes, and sliding-window message rate throttling.
- **Atomic Exposure Reservation & Reconciliation (`FCA-PTC-05`, `FCA-AUD-01`):** Thread-safe SQLite `BEGIN IMMEDIATE` transactions with exact integer minor-unit (`notional_pence`) aggregation guarantee concurrent intents cannot bypass strategy or global gross notional caps. Venue rejections release exposure, partial fills release unfilled remainders, and ambiguous timeouts hold exposure in `AMBIGUOUS_PENDING_RECONCILIATION` while blocking retries and restarts until reconciled.
- **Fail-Closed Reliability & Kill Switch (`FCA-REL-01`, `FCA-REL-02`):** Stale quotes, market data outages, and risk-store outages block new risk-increasing intents (`BLOCKED_FAIL_CLOSED`). Per-strategy and global kill switches persist across restarts, emit structured alerts, and require dual-control authorised restart (`requested_by != approved_by`, authorised roles, incident ticket, healthy risk store, zero unreconciled reservations, and reconciliation confirmation).
- **Tamper-Evident Audit Trail & Evidence Pack (`FCA-AUD-01`):** Append-only SHA-256 hash-chained audit logs recording inputs, policy versions, correlation IDs, decisions, alerts, and OpenTelemetry-compatible spans, exported and verified as a self-contained `evidence_pack.json`.

## Architecture

```mermaid
flowchart LR
    CLI["CLI / Replay / HTTP JSON API"] --> ENG["ControlEngine Orchestrator"]
    ENG --> SM["Fail-Closed State Machine"]
    ENG --> GOV["Policy & Strategy Registries"]
    ENG --> CHK["Pure Pre-Trade Checks (Decimal)"]
    ENG --> MD["FixtureMarketDataProvider"]
    ENG --> RS["SQLiteRiskStore (BEGIN IMMEDIATE)"]
    ENG --> SIM["OfflineExecutionSimulator"]
    ENG --> AUD["HashChainedAuditSink (SHA-256)"]
    ENG --> ALT["AlertDispatcher"]
    ENG --> TEL["OTelCompatibleTracer"]
    ENG --> EVP["Evidence Pack Exporter"]
```

Detailed design notes:
- [docs/architecture.md](docs/architecture.md)
- [docs/fca_control_mapping.md](docs/fca_control_mapping.md)
- [docs/runbook.md](docs/runbook.md)
- [docs/implementation_notes.md](docs/implementation_notes.md)

## Setup & Requirements

- **Runtime:** Python 3.9+ standard library only (zero mandatory external dependencies; no API keys, secrets, or network access required).
- Optional extras (`fastapi`, `uvicorn`, `opentelemetry-sdk`, `pytest`) are listed in `pyproject.toml` if extending transports.

## One-Command Demo & Tests

### Run the Offline Portfolio Demo
Replays valid, oversized, collar-breach, restricted, stale, unapproved-strategy, and rapid-fire synthetic orders, executes the 9-step kill-switch & dual-control restart incident drill, and exports + verifies `artifacts/demo/evidence_pack.json`:

```bash
./scripts/run_demo.sh
```

### Run the Full Test Suite
Runs all unit, concurrency cap stress, fault-injection, tamper-detection, HTTP API, and CLI integration tests:

```bash
./scripts/run_tests.sh
```

### Other CLI Commands
```bash
# Verify any exported evidence pack checksum and SHA-256 audit hash chain
PYTHONPATH=src python3 -m fca_control_engine.cli verify-evidence artifacts/demo/evidence_pack.json

# Start the local offline JSON HTTP API server (default 127.0.0.1:8080)
PYTHONPATH=src python3 -m fca_control_engine.cli serve --host 127.0.0.1 --port 8080
```

## Example Output (Measured Locally)

Measured on `Python 3.9.6`, `macOS-26.5.1-arm64-arm-64bit` (`arm64`), offline SQLite WAL mode, local synthetic fixtures:

```text
==============================================================================
FCA-ORIENTED ALGORITHMIC TRADING CONTROL ENGINE — OFFLINE PORTFOLIO DEMO
Mode: OFFLINE SIMULATION (Synthetic Fixtures Only; Not Live Trading)
==============================================================================
Active Policy: 2026.01.0-v1 (sha256=a422b21336ee10e8...)
Control Matrix: v1.0.0 (10 controls)
------------------------------------------------------------------------------
1) Replaying synthetic order stream (valid, oversized, collar, restricted, stale, rapid-fire):
  [APPROVED           ] INT-0001 | UK-EQ-MM-01   | AZN.L     | valid_baseline_order_1             | ALL_CHECKS_PASSED
  [APPROVED           ] INT-0002 | UK-EQ-VWAP-02 | SHEL.L    | valid_baseline_order_2             | ALL_CHECKS_PASSED
  [REJECTED           ] INT-0003 | UK-EQ-MM-01   | AZN.L     | oversized_quantity_and_notional    | ORDER_SIZE_LIMIT_EXCEEDED,ORDER_NOTIONAL_LIMIT_EXCEEDED
  [REJECTED           ] INT-0004 | UK-EQ-MM-01   | ULVR.L    | price_collar_breach                | PRICE_COLLAR_BREACHED
  [REJECTED           ] INT-0005 | UK-EQ-MM-01   | EMBARGO.L | restricted_instrument_block        | INSTRUMENT_RESTRICTED
  [BLOCKED_FAIL_CLOSED] INT-0006 | UK-EQ-MM-01   | BARC.L    | stale_market_data_block            | STALE_MARKET_DATA
  [REJECTED           ] INT-0007 | UK-EQ-EXP-99  | AZN.L     | unapproved_strategy_block          | STRATEGY_NOT_APPROVED
  [APPROVED           ] INT-0008 | UK-EQ-MM-01   | HSBA.L    | rapid_fire_burst_1                 | ALL_CHECKS_PASSED
  [REJECTED           ] INT-0009 | UK-EQ-MM-01   | HSBA.L    | rapid_fire_burst_2_rate_exceeded   | STRATEGY_MESSAGE_RATE_EXCEEDED
  [REJECTED           ] INT-0010 | UK-EQ-MM-01   | HSBA.L    | rapid_fire_burst_3_rate_exceeded   | STRATEGY_MESSAGE_RATE_EXCEEDED
  -> Replay completed: 10 orders in 5.051 ms | counts={'APPROVED': 3, 'REJECTED': 6, 'BLOCKED_FAIL_CLOSED': 1}
------------------------------------------------------------------------------
2) Running kill-switch & dual-control restart incident drill:
  [PASS] Step 1: strategy_halt                        -> UK-EQ-MM-01 HALTED
  [PASS] Step 2: submit_while_strategy_halted         -> BLOCKED_FAIL_CLOSED
  [PASS] Step 3: submit_other_strategy_still_active   -> APPROVED
  [PASS] Step 4: global_halt                          -> GLOBAL HALTED
  [PASS] Step 5: submit_while_global_halted           -> BLOCKED_FAIL_CLOSED
  [PASS] Step 6: unauthorized_restart_attempt         -> RESTART_DUAL_CONTROL_VIOLATION: requested_by and approved_by must be distinct individuals.
  [PASS] Step 7: authorized_global_restart            -> Global control engine resumed to RUNNING state under dual-control authorisation.
  [PASS] Step 8: authorized_strategy_restart          -> Strategy 'UK-EQ-MM-01' resumed under dual-control authorisation.
  [PASS] Step 9: submit_after_controlled_restart      -> APPROVED
  -> Incident drill all_expectations_met=True
------------------------------------------------------------------------------
3) Exporting and verifying tamper-evident operational evidence pack:
  -> Exported: .../artifacts/demo/evidence_pack.json
  -> Verification: PASS — Evidence pack verified: checksum=e25753fe324e0c1c..., audit_events=19.
  -> Exposure Summary: global_gross_notional_gbp=31025.00 GBP
  -> Audit Events: 19 | Alerts Emitted: 10 | Telemetry Spans: 14
==============================================================================
```

Test suite result (`./scripts/run_tests.sh`): **17/17 tests passed in `0.090s`**.

## Failure & Recovery Scenario Summary

See [docs/runbook.md](docs/runbook.md) for the complete operational runbook covering:
- Per-strategy halt isolation vs global kill-switch escalation
- Risk-store outage transitioning to `DEGRADED_FAIL_CLOSED` (and staying closed after recovery until dual-control restart)
- Ambiguous venue timeout holding reserved exposure and blocking retries/restarts until reconciled

## Project Layout

```text
fca-algorithmic-trading-control-engine/
├── plan.md
├── pyproject.toml
├── README.md
├── configs/         # control_matrix.json, policy_v1.json, policy_v2.json, strategies.json
├── fixtures/        # market_quotes.json, synthetic_orders.json, incident_drill.json
├── docs/            # architecture.md, fca_control_mapping.md, runbook.md, implementation_notes.md
├── scripts/         # run_demo.sh, run_tests.sh
├── src/fca_control_engine/
│   ├── domain/      # pure models, governance registries, pre-trade checks, state machine
│   ├── ports/       # Protocol interfaces
│   ├── adapters/    # SQLite risk store, fixtures, hash-chained audit, alerts, telemetry, sim, HTTP API
│   ├── application/ # ControlEngine orchestrator, replay & drill runner, evidence pack exporter
│   └── cli.py
└── tests/           # Phase 1–4 unit, concurrency, fault-injection, and integration suites
```

## Limitations

- Single-node SQLite ledger is used for offline reproducibility; multi-host production deployments require distributed consensus or PostgreSQL/Redis with fencing tokens.
- No live FIX/REST broker adapters, drop-copy feeds, or real-time market-data subscriptions are included.
- Policy rules cover cash-equity gross notional and price-collar checks only; derivatives Greeks, short-locate, intraday P&L drawdown, and MAR post-trade surveillance are outside prototype scope.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [FCA Control Mapping](docs/fca_control_mapping.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/fca-algorithmic-trading-control-engine.yml)
