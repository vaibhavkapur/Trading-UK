# Implementation Notes

This document summarizes the engineering decisions and verification status for each milestone defined in `plan.md`.

## Stack Selection Rationale

`plan.md` lists Java, QuickFIX/J, PostgreSQL, Docker, and JUnit as a suggested stack while also emphasizing:
- Standalone execution from local fixtures with zero external accounts or paid services.
- Idiomatic build layout with one documented command for a local demo and one for tests.

Because the target execution environment provides Python 3.9+ (with `sqlite3`, `decimal`, `ssl`, `socket`, `xml.etree.ElementTree`, and `unittest` in the standard library) and does not require a JVM or Docker daemon to run offline, the prototype is implemented in **zero-dependency Python 3.9+** with:
- A native, wire-accurate FIX 4.4 engine and QuickFIX-compatible XML Data Dictionary validator (`configs/FIX44.xml`).
- ACID SQLite (WAL mode) persistence by default, plus an equivalent PostgreSQL DDL (`configs/postgres_schema.sql`) and `docker-compose.yml` for institutional Postgres testing.

## Milestone Log

### Phase 1: Foundation and Contracts
- Implemented `FixMessage` wire codec (`src/fix_gateway/protocol/message.py`) with SOH (`\x01`) framing, strict `8`/`9`/`35`/`10` ordering, modulo-256 3-digit `CheckSum`, UTC timestamp formatting/parsing, and sensitive tag redaction (`554`, `96`).
- Implemented QuickFIX-compatible XML `DataDictionary` (`configs/FIX44.xml`, `src/fix_gateway/protocol/dictionary.py`) validating required header/trailer/body tags, field data types, enums, and conditional rules (`PossDupFlag=Y` -> `OrigSendingTime`, `OrdType=2` -> `Price`).
- Implemented transport-agnostic `FixSessionEngine` (`src/fix_gateway/session/engine.py`) and TCP framing/transports (`src/fix_gateway/transport/`) supporting `Logon (35=A)`, `Heartbeat (35=0)`, `TestRequest (35=1)`, `Reject (35=3)`, and `Logout (35=5)`.
- Verified with unit tests in `tests/test_protocol_and_dictionary.py` and `tests/test_session_and_recovery.py`.

### Phase 2: Core Implementation
- Implemented `OmsStateMachine` (`src/fix_gateway/oms/state_machine.py`) and `SqliteGatewayStore` (`src/fix_gateway/storage/sqlite_store.py`) supporting `NewOrderSingle (35=D)`, `OrderCancelRequest (35=F)`, `ExecutionReport (35=8)`, and `OrderCancelReject (35=9)`.
- Persisted `ClOrdID`/`OrigClOrdID` correlation links (`oms_cl_ord_links`), venue `OrderID`, `correlation_id`, `config_version`, and exact `Decimal` order/execution records.
- Implemented `PreTradeControlGate` (`src/fix_gateway/oms/controls.py`) enforcing stale market-data checks, quantity/notional limits, price collars, and duplicate `ClOrdID` retry guards.
- Implemented deterministic fixture-driven `MockCounterparty` (`src/fix_gateway/counterparty/simulator.py`) supporting partial fills, multi-tranche fills, rests, venue rejects, cancels, and cancel rejects.
- Verified with `tests/test_oms_and_controls.py` and `tests/test_integration_and_tls.py`.

### Phase 3: Reliability and Domain Controls
- Implemented sequence gap detection, out-of-order message queueing, `ResendRequest (35=2)` generation and servicing, admin `SequenceReset-GapFill (35=4, 123=Y)` coalescing, `PossDupFlag (43=Y)` / `OrigSendingTime (122)` validation, and `MsgSeqNum too low` protective logout.
- Enforced database-backed application-level `ExecID` deduplication via `PRIMARY KEY (session_id, exec_id)` in `oms_executions`, preventing double-counting across both session-level replays and fresh-sequence duplicate wire reports.
- Persisted counterparty `OrderID` and `ExecID` counters across restarts by scanning prior outbound session history on startup, avoiding `ExecID` collisions across acceptor restarts.
- Verified with replay, fault-injection, out-of-order, and endpoint crash/restart tests.

### Phase 4: Integration, Reporting and Demo
- Implemented TLS 1.2+ transport support (`src/fix_gateway/transport/tls.py`), example TLS config (`configs/tls_example.json`), dev cert generator (`scripts/generate_dev_certs.sh`), and automated encrypted TLS integration test.
- Added `ProtocolTracer` (JSONL with redaction) and `GatewayMetrics` (JSON + Prometheus text format + measured RTT stats).
- Built one-command portfolio demo (`scripts/run_demo.py`), one-command test script (`scripts/run_tests.sh`), and GitHub Actions CI workflow (`.github/workflows/ci.yml`).
- Documented architecture, runbook, limitations, and venue certification as explicitly out of scope.
