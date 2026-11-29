# Operational Runbook — AI Trading Compliance Agent

## 1. Local Offline Demo

```bash
python3 scripts/run_demo.py
```

Custom output directory or persistent SQLite database:

```bash
python3 scripts/run_demo.py --db-path ./data/compliance_agent.db --output-dir ./artifacts/custom_run
```

## 2. Running Automated Tests

```bash
python3 scripts/run_tests.py
```

With `pytest` installed:

```bash
pytest -v
```

## 3. Running the Local HTTP API

Zero-dependency local server:

```bash
python3 scripts/run_demo.py --serve --host 127.0.0.1 --port 8015
```

Available endpoints:

- `GET /health` — service health and loaded policy version/hash
- `GET /v1/policies` — versioned policy rules and FCA theme definitions
- `POST /v1/evaluate` — evaluate an `OrderIntent` (returns deterministic result, advisory summary, and queue item if routed)
- `GET /v1/queue?status=PENDING` — list human reviewer queue items
- `GET /v1/cases/{case_id}` — inspect evaluation, advisory summary, queue status, and immutable audit history
- `POST /v1/cases/{case_id}/review` — record human review action (`UPHOLD`, `OVERRIDE_ALLOW`, `ESCALATE`, `REQUEST_EVIDENCE`)
- `GET /v1/kill-switch` — list kill-switch states
- `POST /v1/kill-switch` — activate or clear a `GLOBAL` or strategy-level kill switch
- `GET /v1/audit` — query immutable audit history (optional `case_id` / `correlation_id` filters)

## 4. Incident & Recovery Procedure (Kill Switch / Risk-Store Outage)

1. **Detect & Halt:** Activate strategy or global halt via `POST /v1/kill-switch` (`{"scope": "STRAT-FTSE-MR", "active": true, "operator_identity": "ops_risk:<name>", "reason": "..."}`) or ingest a Project 27 shared control event.
2. **Verify Fail-Closed State:** Confirm `GET /v1/kill-switch` reports `active: true` and subsequent order evaluations return `BLOCK` under `RULE-KS-001`.
3. **Reconcile & Remediate:** Resolve underlying feed staleness, risk-store connectivity, or strategy bug. Reconcile any in-flight duplicate `client_order_id` values before issuing a `reconciled_retry_token`.
4. **Authorized Restart:** A senior role (`compliance_officer` or `head_of_compliance`) clears the kill switch (`active: false`) with documented rationale. Confirm `KILL_SWITCH_CLEARED` appears in `GET /v1/audit` with `policy_version` and `reviewer_identity`.
5. **Post-Recovery Smoke Check:** Submit a synthetic `PAPER` validation order and confirm `PASS`.

## 5. Optional External Credentials Policy

- Never place API keys or database passwords in `configs/*.json`, `fixtures/*.json`, prompts, logs, or Git.
- Optional PostgreSQL DSN is supplied exclusively via `COMPLIANCE_DATABASE_URL`.
- Optional external LLM API key is supplied exclusively via `COMPLIANCE_LLM_API_KEY`.
