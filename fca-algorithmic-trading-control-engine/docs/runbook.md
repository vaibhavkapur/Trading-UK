# Operational Runbook — Failure, Kill Switch & Controlled Recovery

## 1. Kill-Switch Activation Procedures

### Per-Strategy Halt
Use when a single strategy exhibits anomalous message bursts, collar breaches, or unexpected fills while other strategies remain healthy:
- **API:** `POST /v1/kill-switch/strategy` with `strategy_id`, `actor`, `reason`, `incident_ticket`, `correlation_id`.
- **Effect:** Immediately blocks all subsequent intents for `strategy_id` (`BLOCKED_FAIL_CLOSED`), persists halt state in SQLite, emits a `CRITICAL` alert (`STRATEGY_HALT_ACTIVATED`), and appends a hash-chained `STRATEGY_HALT` audit event. Other approved strategies continue unaffected.

### Global Kill Switch
Use during systemic anomalies, market-wide dislocation, or multi-strategy failures:
- **API:** `POST /v1/kill-switch/global` with `actor`, `reason`, `incident_ticket`, `correlation_id`.
- **Effect:** Transitions engine to `GLOBAL_HALTED`, blocks all simulated submissions across every strategy, persists state to SQLite (survives process restarts), emits a `CRITICAL` alert (`GLOBAL_KILL_SWITCH_ACTIVATED`), and logs `GLOBAL_HALT`.

## 2. Fail-Closed Incident Handling

### Scenario A: Stale or Unavailable Market Data
1. Quotes older than `max_quote_age_seconds` (5s in `policy_v1`, 3s in `policy_v2`) or feed outages block risk-increasing orders (`STALE_MARKET_DATA` / `MARKET_DATA_FEED_UNAVAILABLE`).
2. Verify upstream quote feed health and clock synchronization (UTC) before resuming normal flow.

### Scenario B: Risk Store Outage (`DEGRADED_FAIL_CLOSED`)
1. Any `RiskStoreUnavailableError` immediately transitions the engine to `DEGRADED_FAIL_CLOSED` and emits `CRITICAL` alert `RISK_STORE_UNAVAILABLE_FAIL_CLOSED`.
2. Even after database connectivity is restored, the engine **remains fail-closed** until an operator verifies store health (`GET /health` returns HTTP 200 with `risk_store_healthy: true`), confirms reconciliation, and executes a dual-control restart.

### Scenario C: Ambiguous Execution Timeout & Reconciliation Before Retry
1. When the simulated venue times out (`AMBIGUOUS_TIMEOUT`), the reservation transitions to `AMBIGUOUS_PENDING_RECONCILIATION` and its reserved GBP notional remains held against aggregate caps.
2. Any retry reusing the same `idempotency_key` is blocked with `RECONCILIATION_REQUIRED` (`AMBIGUOUS_RETRY_BLOCKED_PENDING_RECONCILIATION`).
3. Furthermore, any restart attempt while `ambiguous_pending_count > 0` is automatically rejected (`RESTART_BLOCKED_UNRECONCILED_INTENTS`).
4. Operations must reconcile the venue drop-copy and call `engine.reconcile_reservation(..., final_status=COMMITTED|RELEASED, actor=..., notes=..., correlation_id=...)` before retrying or restarting.

## 3. Authorised Controlled Restart Procedure

Restarting from `GLOBAL_HALTED`, `DEGRADED_FAIL_CLOSED`, or a strategy halt requires **all** of the following invariants:
1. `risk_store.check_health() == True`
2. `risk_store.count_ambiguous_reservations() == 0`
3. Dual-control segregation of duties: `requested_by != approved_by`
4. `requested_by` in authorised operator roles and `approved_by` in authorised risk approver roles
5. Non-empty `incident_ticket` and `reason`
6. Explicit `reconciliation_confirmed: true`

Any attempt failing these rules is denied (HTTP 403), emits a `HIGH` alert (`UNAUTHORISED_OR_INVALID_RESTART`), and is recorded in the tamper-evident audit log (`RESTART_DENIED`).

## 4. Documented Failure / Recovery Drill Walkthrough

The automated drill in `fixtures/incident_drill.json` executes and verifies this exact sequence:
1. `UK-EQ-MM-01` is halted (`INC-2026-0411`) after rapid-fire rate alerts.
2. `INT-DRILL-001` (`UK-EQ-MM-01`) is blocked (`BLOCKED_FAIL_CLOSED`); `INT-DRILL-002` (`UK-EQ-VWAP-02`) is still `APPROVED`.
3. Global kill switch is activated; `INT-DRILL-003` (`UK-EQ-VWAP-02`) is blocked (`BLOCKED_FAIL_CLOSED`).
4. Self-approved restart without reconciliation (`quant.dev@demo.local` / `reconciliation_confirmed=false`) is **denied** (`RESTART_DUAL_CONTROL_VIOLATION`).
5. Dual-authorised global restart (`risk.ops@demo.local` + `head.risk@demo.local`, `reconciliation_confirmed=true`) restores `RUNNING` mode.
6. Dual-authorised strategy restart clears `UK-EQ-MM-01`.
7. `INT-DRILL-004` (`UK-EQ-MM-01`) is `APPROVED`, and the entire transcript is exported into `evidence_pack.json` with a verified SHA-256 audit hash chain.
