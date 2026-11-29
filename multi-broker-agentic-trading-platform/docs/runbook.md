# Operations & Incident Runbook (Offline Paper Prototype)

## 1. Standard Commands

- **Run full automated test suite (zero external dependencies):**
  ```bash
  python3 scripts/run_tests.py
  ```
- **Run offline multi-broker demo and write artifacts:**
  ```bash
  python3 scripts/run_demo.py --output-dir artifacts/demo_run
  ```
- **Launch loopback-only Human Approval UI/API:**
  ```bash
  PYTHONPATH=src python3 -m mbatp.cli serve-ui --host 127.0.0.1 --port 8765
  ```
  The server refuses to bind to non-loopback interfaces.

## 2. Failure & Recovery Scenario: Broker Outage / Ambiguous Timeout

### Symptom
During `SIMULATED_EXECUTION`, a broker adapter (`ig_paper` or `ibkr_paper`) returns HTTP 503 (`BrokerOutageError`) or times out after submission (`BrokerAmbiguousTimeoutError`).

### Automated Platform Response
1. `PaperOMS` records `OMS_HALTED_BROKER_OUTAGE` or `OMS_AMBIGUOUS_TIMEOUT` in the hash-chained audit trail.
2. `WorkflowStateMachine` transitions to `HALTED_BROKER_OUTAGE` or `AMBIGUOUS_RECONCILIATION_REQUIRED`.
3. `PaperOMS` retains its `(instrument, side)` pending lock so **no second order can be routed around the pending order to another broker** (preventing unintended double fills if the timed-out order actually filled on the primary broker).

### Operator Recovery Procedure
1. **Do NOT manually submit a duplicate order on a secondary broker.** Any automated or manual attempt will be blocked by `OMS_REROUTE_BLOCKED_PENDING_ORDER`.
2. Verify broker connectivity is restored (`BrokerFaultMode.HEALTHY` in simulation).
3. Run explicit reconciliation: `paper_oms.reconcile(oms_order_id)`.
   - `PaperOMS` queries `query_order_status(broker_id, account_id, client_order_id)` and `get_account_snapshot(broker_id, account_id)`.
   - If the broker filled the order before timing out, `PaperOMS` verifies exact post-trade share quantity and cash balance (to `0.01 GBP`), updates status to `RECONCILED_FILLED`, logs `OMS_RECONCILED`, and releases the pending lock.
   - If the order never reached the broker, `PaperOMS` confirms zero position/cash change, marks `RECONCILED_NOT_FOUND`, and releases the lock so a fresh proposal + approval can be created if still desired.
4. Verify audit chain integrity via `audit.verify_chain()` or `GET /audit`.

## 3. Kill Switch Procedure

- **Engage immediately (API):**
  ```bash
  curl -s -X POST http://127.0.0.1:8765/kill-switch \
    -H "Content-Type: application/json" \
    -d '{"action":"engage","actor":"risk.operator","reason":"Manual emergency halt"}'
  ```
- While engaged, `TradingPlatformWorkflow`, `PolicyRiskEngine`, and `PaperOMS` immediately reject all new proposals and executions with `HALTED_KILL_SWITCH` / `KillSwitchActiveError`.
- **Disengage only after incident resolution and reconciliation:** send `{"action":"disengage", ...}` with operator identity and reason (recorded in the audit trail).

## 4. Audit Verification & Secret Hygiene

- Credentials and approval signing secrets must never be placed in prompts, fixtures, logs, or Git.
- `AuditTrail` automatically redacts sensitive dictionary keys (`api_key`, `secret`, `token`, `password`, `authorization`, etc.) and bearer/token patterns before hashing and writing.
- Run `audit.verify_chain()` after any export or restart to confirm no sequence gaps or tampered hashes exist.
