# Fault-Injection & Operations Runbook

> **Operating mode:** Offline simulation (`configs/offline_gateway.json`) is the default. Live broker endpoints are hard-blocked at configuration load time.

## 1. Quick Operational Commands

```bash
# Validate config safety guardrails (verifies live endpoints are blocked)
PYTHONPATH=src python3 -m uk_broker_gateway check-config

# Run the offline multi-broker demo and fault-recovery scenario
python3 scripts/run_demo.py

# Run full automated test suite
bash scripts/run_tests.sh

# Launch local HTTP API & Operations Dashboard at http://127.0.0.1:8080/dashboard
PYTHONPATH=src python3 -m uk_broker_gateway serve --port 8080
```

## 2. Fault-Injection Drills (Offline Simulation Only)

When the local server is running (`serve --port 8080`), operators can inject deterministic broker faults via `POST /v1/faults` (or programmatically via `gateway.inject_fault(...)`).

### Drill A: Ambiguous Transport Drop After Broker Acceptance (`DROP_AFTER_ACCEPT`)

**Scenario:** A broker accepts and executes an order, but the network drops before the gateway receives the HTTP/socket acknowledgement.

1. **Inject fault:**
   ```bash
   curl -s -X POST http://127.0.0.1:8080/v1/faults \
     -H "Content-Type: application/json" \
     -d '{"broker": "ibkr", "fault": "DROP_AFTER_ACCEPT", "count": 1}'
   ```
2. **Submit order:**
   ```bash
   curl -s -X POST http://127.0.0.1:8080/v1/orders \
     -H "Content-Type: application/json" \
     -d '{
       "client_id": "ops-drill",
       "idempotency_key": "drill-drop-001",
       "target_broker": "ibkr",
       "canonical_symbol": "SHEL.L",
       "expected_product_class": "CASH_EQUITY",
       "side": "BUY",
       "quantity": "25",
       "order_type": "MARKET"
     }'
   ```
   **Expected:** Order returns with `"state": "UNKNOWN"` and `"broker_order_id": null`. No retry or cross-broker failover occurs.
3. **Verify blind retry is blocked:** Re-sending the exact same request returns HTTP `409` (`AMBIGUOUS_ORDER_RECONCILIATION_REQUIRED`).
4. **Recover via reconciliation:**
   ```bash
   curl -s -X POST http://127.0.0.1:8080/v1/reconcile \
     -H "Content-Type: application/json" \
     -d '{"broker": "ibkr", "correlation_id": "OPS-DRILL-A"}'
   ```
   **Expected:** `status: "MATCHED"`, `unknown_orders_resolved: 1`. Local order transitions `UNKNOWN -> FILLED` with the broker's authoritative `broker_order_id` and deduplicated fill.

### Drill B: Timeout Before Broker Acceptance (`TIMEOUT_BEFORE_ACCEPT`)

1. Inject `{"broker": "saxo", "fault": "TIMEOUT_BEFORE_ACCEPT", "count": 1}`.
2. Submit an order to `saxo` -> state becomes `UNKNOWN`.
3. Run `POST /v1/reconcile` for `saxo`.
4. **Expected:** Reconciliation confirms the order does not exist on Saxo and transitions `UNKNOWN -> REJECTED`. The client may now safely decide whether to issue a **new** `OrderIntent` with a new `idempotency_key`.

### Drill C: Per-Broker Circuit Breaker Trip (`HTTP_503` / `RATE_LIMIT_429`)

1. Inject `{"broker": "ig", "fault": "HTTP_503", "count": 2}`.
2. Submit two orders to `ig` -> both transition to `REJECTED` (definite pre-acceptance failure), and IG's circuit breaker transitions `CLOSED -> OPEN`.
3. Submit a third order to `ig` -> immediately blocked with HTTP `503` (`BROKER_CIRCUIT_BREAKER_OPEN`).
4. Confirm `oanda` / `trading212` / `ibkr` / `saxo` remain `CLOSED` and operational (no cross-broker failover).
5. Wait `recovery_timeout_seconds` (30s) or run `POST /v1/reconcile` after broker health is restored -> breaker returns to `CLOSED`.

### Drill D: Stale Credentials & Stale Market Data (Fail Closed)

- Inject `{"broker": "saxo", "fault": "STALE_CREDENTIAL"}` -> all Saxo submissions return HTTP `401` (`CREDENTIAL_STALE_OR_MISSING`).
- Submit an order on `VOD.L` (configured as `DELAYED_15M` / 45s old in `fixtures/quotes.json`) or inject `STALE_QUOTE` / `UNENTITLED_QUOTE` -> returns HTTP `412` (`MARKET_DATA_STALE_OR_UNENTITLED`).
- Clear faults with `{"action": "clear"}` on `POST /v1/faults`.

## 3. Incident Checklist for `DISCREPANCY` Reconciliation Reports

1. Inspect `GET /v1/audit` filtered by `correlation_id` and `broker`.
2. Check `GET /v1/orders?state=UNKNOWN` for any unresolved orders.
3. Verify broker credential status via `GET /health`. If credentials expired, refresh them before re-running `POST /v1/reconcile`.
4. For `POSITION_QTY` drift, compare broker-authoritative fills against local fills before resuming automated execution on the affected broker.
