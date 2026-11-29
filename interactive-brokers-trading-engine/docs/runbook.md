# Integration & Operations Runbook

## 1. Offline Default Mode (No Credentials Required)

Run the end-to-end offline demonstration:
```bash
python3 scripts/run_demo.py
```

Run the deterministic recorded LSE session replay:
```bash
PYTHONPATH=src python3 -m ib_engine replay
```

Launch the local Audit Dashboard (runs offline demo then serves HTTP on `127.0.0.1:8080`):
```bash
PYTHONPATH=src python3 -m ib_engine dashboard --port 8080
```
Available endpoints:
- `GET /` — HTML audit dashboard
- `GET /health` — Session state, pacing metrics, OMS counters, reconciliation status
- `GET /api/orders` — All orders with quantities, prices, and correlation IDs
- `GET /api/executions` — Deduplicated execution ledger
- `GET /api/portfolio` — Multi-currency cash balances and positions
- `GET /api/reconciliation` — Latest local-vs-broker reconciliation report
- `GET /api/journal?correlation_id=...` — Correlated audit event stream

## 2. Failure & Recovery Playbook

### Scenario A: Disconnect While Order Is Pending (`SUBMIT_UNCERTAIN`)
1. When TWS/Gateway drops after `placeOrder` but before acknowledgment, the OMS transitions the order to `SUBMIT_UNCERTAIN` and the session enters `RECONNECTING`.
2. **Never blindly resubmit.** Any duplicate call with the same `intent_id` raises `UncertainSubmissionError`.
3. Call `engine.reconnect()`:
   - Retries connection with exponential backoff.
   - Enters `RECONCILING` (blocking new orders).
   - Fetches `reqOpenOrders`, `reqExecutions`, `reqPositions`, and `reqAccountSummary`.
   - If the broker holds the order or execution, the local record is restored to `SUBMITTED` / `PARTIALLY_FILLED` / `FILLED` with zero duplicate submission.
   - If the broker has no record of the order, the local record transitions to `FAILED_SUBMISSION` and may then be retried cleanly with a fresh monotonic `order_id`.

### Scenario B: Pacing Violation (IBKR Error Code 100 / 162)
1. `TwsCallbackBridge` classifies error codes `100` and `162` as `PACING_VIOLATION`.
2. `PacingController.on_pacing_violation` drains available tokens and enforces a cooldown window before further outbound requests are permitted.

### Scenario C: Reconciliation Discrepancy
1. Inspect `GET /api/reconciliation` to identify discrepancy category (`POSITION_QTY`, `POSITION_AVG_COST`, `CASH_BALANCE`).
2. Activate the risk kill switch (`engine.risk.set_kill_switch(True)`) to halt new orders until the execution journal (`GET /api/journal`) and broker statements are reconciled.

## 3. Optional Authorised IBKR Paper Account Connection

> **WARNING:** Live trading endpoints (ports `7496` and `4001`) are strictly blocked in code. Only connect an authorised IBKR **Paper** account after verifying account eligibility, market-data subscriptions, and current IBKR TWS API terms.

1. Install the optional `ibapi` dependency in a local virtual environment:
   ```bash
   python3 -m venv .venv && source .venv/bin/activate
   pip install -e ".[tws]"
   ```
2. Start IB Gateway or TWS logged into your **Paper** account (default paper ports: TWS `7497`, IB Gateway `4002`) with Read-Only unchecked only for paper testing and localhost API enabled.
3. Copy `configs/.env.example` to `.env` (gitignored) and set:
   ```bash
   export IB_ENABLE_PAPER_CONNECTION=true
   export IB_TWS_HOST=127.0.0.1
   export IB_TWS_PORT=7497
   export IB_TWS_CLIENT_ID=101
   export IB_PAPER_ACCOUNT_ID=DU1234567
   ```
4. Validate configuration before connecting:
   ```bash
   PYTHONPATH=src python3 -m ib_engine --config configs/paper_tws.example.json check-config
   ```
