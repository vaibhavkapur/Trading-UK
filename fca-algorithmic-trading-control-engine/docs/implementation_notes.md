# Implementation Notes

## Milestone Progress

### Phase 1: Foundation and Contracts
- Authored `configs/control_matrix.json` mapping 10 deterministic controls (`FCA-GOV-01..02`, `FCA-PTC-01..05`, `FCA-REL-01..02`, `FCA-AUD-01`) to selected FCA algorithmic-trading review themes, owner roles, failure modes, and required evidence.
- Implemented immutable versioned policy loading (`configs/policy_v1.json`, `configs/policy_v2.json`) with four-eyes `ChangeApproval` validation and SHA-256 content checksums.
- Implemented `StrategyRegistry` (`configs/strategies.json`) enforcing `APPROVED` deployment status.
- Enforced exact `Decimal` monetary arithmetic (rejecting raw `float`), explicit `ROUND_HALF_EVEN`/`ROUND_HALF_UP` rounding, GBP base currency validation, and strict timezone-aware UTC ISO-8601 timestamps.
- Verified via `tests/test_phase1_governance.py` (5 tests).

### Phase 2: Core Implementation
- Implemented pure stateless pre-trade checks in `domain/controls.py`: strategy approval, economics/currency, restricted & permitted instruments, quote freshness, max order quantity, max order notional, and dynamic bps price collars.
- Implemented `SQLiteRiskStore` using `threading.RLock()` + explicit `BEGIN IMMEDIATE` ACID transactions and exact integer minor-unit (`notional_pence`) SQL aggregations for sliding-window message rates and strategy/global gross notional caps.
- Implemented reservation lifecycle (`RESERVED` -> `COMMITTED` / `RELEASED` / `AMBIGUOUS_PENDING_RECONCILIATION`) with idempotency protection and explicit reconciliation before retry.
- Proved via `tests/test_phase2_pretrade.py` (5 tests, including a 32-order / 16-thread concurrent cap stress test verifying aggregate exposure never exceeds strategy or global limits).

### Phase 3: Reliability and Domain Controls
- Implemented `ControlStateMachine` supporting `RUNNING`, `DEGRADED_FAIL_CLOSED`, `GLOBAL_HALTED`, and independent per-strategy halts persisted across restarts in SQLite.
- Added fault-injection hooks for stale quotes, market data feed outages, and risk store unavailability; verified all fail closed and emit structured `HIGH`/`CRITICAL` alerts.
- Implemented dual-control authorised restart checking store health, zero unreconciled ambiguous reservations, distinct operator/approver identities, authorised role membership, incident ticket, and reconciliation confirmation.
- Verified via `tests/test_phase3_reliability.py` (4 tests).

### Phase 4: Integration, Reporting and Demo
- Implemented `HashChainedAuditSink` (SHA-256 hash chain with tamper detection), `OTelCompatibleTracer` (OpenTelemetry-compatible JSON spans), `ControlAPIHandler` + stdlib `ThreadingHTTPServer`, synthetic replay runner, incident drill runner, and `evidence.py` pack exporter/verifier.
- Provided one-command test runner (`./scripts/run_tests.sh`) and one-command offline portfolio demo (`./scripts/run_demo.sh`), plus GitHub Actions CI (`.github/workflows/ci.yml`).
- Verified via `tests/test_phase4_integration.py` (3 tests, covering full replay, 9-step incident drill, tamper detection, HTTP API routes, and CLI end-to-end execution).

## Measured Results (Observed Locally)

- **Environment:** Python `3.9.6`, `macOS-26.5.1-arm64-arm-64bit` (`arm64`), offline SQLite WAL/in-memory mode, zero external dependencies.
- **Automated Test Suite (`./scripts/run_tests.sh`):** 17/17 tests passed in `0.090s` (includes 32-order 16-thread concurrency cap test, fault injection, persistence across restart, tamper detection, API routes, and CLI demo smoke test).
- **Offline Portfolio Demo (`./scripts/run_demo.sh`):**
  - Workload: 10 synthetic orders (`fixtures/synthetic_orders.json`) + 9-step kill-switch/restart incident drill (`fixtures/incident_drill.json`) with SQLite WAL persistence and JSONL audit/alert sinks.
  - Measured 10-order replay duration: `5.051 ms` (`APPROVED: 3`, `REJECTED: 6`, `BLOCKED_FAIL_CLOSED: 1`).
  - Incident drill: `9/9` expectations passed (`all_expectations_met=True`).
  - Evidence pack verification: `PASS` (`19` hash-chained audit events, `10` alerts, `14` telemetry spans, final committed global gross exposure `31025.00 GBP`).

*Note: Latency numbers reflect single-machine offline simulation with local SQLite and synthetic fixtures; they are not representative of production low-latency venue gateways.*
