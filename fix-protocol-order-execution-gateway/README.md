# FIX Protocol Order Execution Gateway

A simulated institutional **FIX 4.4** order execution gateway with ACID persistent session and OMS state, XML data-dictionary validation, pre-trade risk controls, TLS 1.2+ transport support, and a deterministic mock counterparty for order lifecycle and failure-recovery testing.

> **Disclaimer & Scope**: This project is an offline educational engineering prototype running exclusively against local synthetic fixtures. It does **not** connect to live markets or funded brokerage accounts. **Real venue certification**, production control validation, and regulatory applicability are explicitly out of scope and require separate conformance testing and review.

## Key Capabilities

- **FIX 4.4 Wire Protocol & XML Data Dictionary**: SOH (`\x01`) framing, `BodyLength (9)` / modulo-256 `CheckSum (10)`, QuickFIX-compatible `configs/FIX44.xml` validation, automatic `Reject (35=3)` generation, UTC timestamp tolerance checks, and automatic redaction of sensitive tags (`Password (554)`, `RawData (96)`) in traces.
- **Full Session Lifecycle & Recovery**: `Logon (35=A)`, `Heartbeat (35=0)`, `TestRequest (35=1)`, `ResendRequest (35=2)`, `SequenceReset-GapFill (35=4, 123=Y)`, `PossDupFlag (43=Y)` / `OrigSendingTime (122)`, `Logout (35=5)`, out-of-order buffering, and restart recovery from SQLite.
- **Persistent OMS State Machine**: Exact `Decimal` arithmetic (explicit rounding rules, fixed-point wire quantities, ISO-4217 currency validation), `ClOrdID`/`OrigClOrdID` correlation chain tracking, database-enforced `ExecID` deduplication, cancel-reject state restoration, and out-of-order execution safety.
- **Pre-Trade Safety Controls**: Stale market-data checks, max quantity/notional limits, price collar checks, allow-lists, duplicate `ClOrdID` retry guard, and correlation-ID audit logging with `config_version`.
- **Observability & TLS**: Structured JSONL protocol trace, JSON + Prometheus text metrics with measured round-trip latency, and TLS 1.2+ configuration & automated encrypted session test.

## Architecture

```mermaid
flowchart LR
    CLI["CLI / Demo Runner"] --> GW["OrderExecutionGateway"]
    subgraph Gateway["Initiator Gateway (UK_BUY_OMS)"]
        GW --> CTRL["PreTradeControlGate"]
        GW --> OMS["OmsStateMachine\n(ExecID Dedupe + State)"]
        GW --> SESS["FixSessionEngine\n(FIX 4.4 + XML Dict)"]
        OMS --> DB1["SQLite Store (WAL)"]
        SESS --> DB1
        SESS --> OBS["ProtocolTracer & Metrics"]
    end
    SESS <--> TCP1["FixTcpInitiator (TCP/TLS)"]
    TCP1 <== "FIX 4.4 SOH Frames" ==> TCP2["FixTcpAcceptor (TCP/TLS)"]
    subgraph Venue["Mock Counterparty (SIM_LSE_VENUE)"]
        TCP2 <--> CSESS["FixSessionEngine"]
        CSESS <--> SIM["MockCounterparty\n(Fixture Rules + Fault Injection)"]
        CSESS --> DB2["SQLite Store (WAL)"]
    end
```

See [docs/architecture.md](docs/architecture.md) for the recovery sequence diagram, OMS state transition table, and rounding/timestamp specifications, and [docs/runbook.md](docs/runbook.md) for the operational failure/recovery playbook.

## Quick Start

**Requirements**: Python 3.9+ (zero third-party runtime dependencies; `openssl` optional for the TLS test).

### 1. Run the Offline Portfolio Demo (one command)

```bash
python3 scripts/run_demo.py
```

### 2. Run All Unit, Integration, Replay & TLS Tests (one command)

```bash
./scripts/run_tests.sh
```

### 3. Optional: Local TLS Certificates & PostgreSQL Reference Schema

```bash
# Generate ephemeral git-ignored local dev TLS certificates
./scripts/generate_dev_certs.sh

# Optional PostgreSQL reference stack (requires Docker and POSTGRES_PASSWORD env var)
POSTGRES_PASSWORD=localdev docker compose up -d
```

## Project Layout

```text
fix-protocol-order-execution-gateway/
├── plan.md                     # Implementation plan & completed acceptance checklist
├── README.md                   # Setup, architecture, measured output & limitations
├── pyproject.toml              # Package metadata (zero runtime dependencies)
├── docker-compose.yml          # Optional PostgreSQL reference container
├── configs/
│   ├── FIX44.xml               # FIX 4.4 XML Data Dictionary
│   ├── gateway_local.json      # Safe offline simulation configuration
│   ├── tls_example.json        # TLS 1.2+ configuration template (env-var paths)
│   └── postgres_schema.sql     # PostgreSQL DDL matching the SQLite store
├── fixtures/
│   ├── market_reference.json   # Synthetic UK equity reference prices (GBP)
│   └── demo_orders.json        # Deterministic venue rules & demo paper orders
├── src/fix_gateway/
│   ├── protocol/               # FIX 4.4 constants, wire codec, XML dictionary
│   ├── session/                # Transport-agnostic FIX 4.4 session state machine
│   ├── oms/                    # Decimal models, pre-trade controls, OMS state machine
│   ├── storage/                # Storage protocols & ACID SQLite WAL store
│   ├── transport/              # Stream framer, TCP initiator/acceptor, TLS 1.2+
│   ├── counterparty/           # Mock FIX 4.4 counterparty with fault injection
│   ├── observability/          # Redacted JSONL protocol tracer & Prometheus/JSON metrics
│   ├── gateway.py              # High-level OrderExecutionGateway facade
│   └── cli.py                  # Portfolio demo CLI
├── tests/                      # Unit, session recovery, OMS, restart & TLS tests
├── scripts/                    # Demo, test, and local TLS cert scripts
├── docs/                       # Architecture, runbook & milestone notes
```

## Example Output & Failure/Recovery Demonstration

The output below was captured directly from running `python3 scripts/run_demo.py` on **macOS (Darwin arm64), Python 3.9.6**, executing 5 synthetic UK equity orders over local loopback TCP (`127.0.0.1`) with SQLite WAL persistence, fault injection, and an abrupt initiator crash/restart:

```text
==============================================================================
FIX 4.4 Order Execution Gateway — Offline Institutional Simulation Demo
==============================================================================
Environment   : Python 3.9.6 on Darwin (arm64)
Config Version: 1.0.0-local-sim | Mode: offline_simulation
Sessions      : FIX.4.4:UK_BUY_OMS->SIM_LSE_VENUE <-> 127.0.0.1:51172

[1/7] Session Logon established | Initiator seq(in=2, out=2)
[2/7] Partial Fill + Cancel : ORD-DEMO-001 (AZN.L) status=4 cumQty=400 leavesQty=0 avgPx=112.580000
[3/7] Two-Tranche Fill + Dedupe + CancelReject : ORD-DEMO-002 (HSBA.L) status=2 cumQty=2000 avgPx=7.237500 | dupExecSuppressed=1 | cancelRejects=1
[4/7] Rejects & Controls    : Venue rejected ORD-DEMO-004 (Simulated venue halt on BP.L); Pre-trade blocked ORD-DEMO-COLLAR-BREACH (PRICE_COLLAR_BREACH)
[5/7] Sequence Gap & Resend : ORD-DEMO-GAP-005 (BARC.L) recovered to status=2 cumQty=1000 | gapsDetected=1 | resendReqSent=1 | appMsgResent=2
[6/7] Endpoint Crash & Offline Fill : Initiator crashed at seq(in=14, out=10); Counterparty filled 1500 VOD.L while Initiator offline
[7/7] Restart Recovery      : ORD-DEMO-003 (VOD.L) recovered offline fill (cumQty=1500, avgPx=0.720000) and canceled remaining 3500 | Final seq(in=18, out=14)

--- Reconciled Persistent OMS State ---
ClOrdID            Symbol   Status        Qty   CumQty   Leaves       AvgPx
ORD-DEMO-001       AZN.L    4            1000      400        0  112.580000
ORD-DEMO-002       HSBA.L   2            2000     2000        0    7.237500
ORD-DEMO-004       BP.L     8             500        0        0           0
ORD-DEMO-GAP-005   BARC.L   2            1000     1000        0    2.480000
ORD-DEMO-003       VOD.L    4            5000     1500        0    0.720000

--- Measured Metrics & Protocol Trace Summary ---
Total Demo Wall Time    : 517.8 ms
Measured Order RTT (ms) : samples=5 min=0.652 median=0.841 p95=0.963 max=1.417
Protocol Trace Entries  : 66 (written to runtime/demo/protocol_trace.jsonl)
Duplicate ExecID Blocked: 1
Sequence Gaps Recovered : 2
App Messages Resent     : 3
GapFills Sent/Received  : 1/0
```

*Measurement assumptions*: Single-host loopback TCP (`127.0.0.1`), synchronous SQLite WAL commits on local SSD, 5 paper order submissions with simulated fault injection and 1 forced disconnect/reconnect cycle. These numbers reflect local prototype execution only and are not production latency benchmarks.

## Documented Failure & Recovery Scenarios Tested

1. **Mid-Session Sequence Gap (`ORD-DEMO-GAP-005`)**: Counterparty drops outbound `New` ack on wire; incoming `Filled` report creates a sequence gap; Initiator buffers out-of-order frame, sends `ResendRequest (35=2)`, receives `PossDupFlag=Y` replay, and restores ordered OMS state.
2. **Duplicate `ExecutionReport` Deduplication (`ORD-DEMO-002`)**: Counterparty injects a duplicate `ExecutionReport` carrying an already-applied `ExecID` on a fresh `MsgSeqNum`; OMS suppresses it via SQLite `(session_id, exec_id)` primary key — `CumQty` remains `2000` (zero double-counting).
3. **Abrupt Initiator Crash & Restart Recovery (`ORD-DEMO-003`)**: Initiator drops TCP without `Logout` at `seq(in=14, out=10)`; counterparty executes a 1500-share partial fill offline (`seq=14`); restarted Initiator reloads SQLite sequences, logs back in without sequence reset, auto-recovers the missed fill via `ResendRequest`, and cancels the remaining 3500 shares.
4. **Cancel Reject & Out-of-Order Events**: Attempting to cancel an already-filled order produces `OrderCancelReject (35=9, CxlRejReason=0)` without corrupting terminal `FILLED` state; unit tests additionally verify late `New`, mid-cancel partial fills, and late `Canceled` events.

## Limitations

- Single-session acceptor per port; multi-session routing/multiplexing and high-availability active-passive failover are not implemented.
- Repeating groups (e.g., `NoPartyIDs`, `NoAllocs`) and `OrderCancelReplaceRequest (35=G)` are not included in the FIX 4.4 subset.
- Venue-specific FIX dialects, certification test suites, and production operational controls (hardware security modules, network isolation, regulatory reporting) are out of scope.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/fix-protocol-order-execution-gateway.yml)
