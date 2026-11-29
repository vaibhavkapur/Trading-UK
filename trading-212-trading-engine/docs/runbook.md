# Runbook — Trading 212 Trading Engine

## 1. Offline Local Demo (Default — Zero Secrets)

```bash
python3 scripts/run_demo.py
```

This runs end-to-end against `fixtures/` using an in-memory SQLite journal and exports a redacted JSONL audit trail to `artifacts/demo_audit_trail.jsonl`.

## 2. Running the Automated Test Suite

```bash
./scripts/run_tests.sh
```

The script automatically runs `pytest` if installed, or falls back to Python's built-in `unittest` runner with zero external dependencies.

## 3. CLI Subcommands

```bash
PYTHONPATH=src python3 -m t212_engine.cli capabilities
PYTHONPATH=src python3 -m t212_engine.cli instruments
PYTHONPATH=src python3 -m t212_engine.cli portfolio
PYTHONPATH=src python3 -m t212_engine.cli reconcile
PYTHONPATH=src python3 -m t212_engine.cli history
PYTHONPATH=src python3 -m t212_engine.cli demo
```

## 4. Optional External Demo Mode (`demo.trading212.com` Only)

1. Copy `.env.example` to `.env` (gitignored) and populate `T212_API_KEY` and `T212_API_SECRET` from a Trading 212 **Demo** account.
2. Export environment variables in your shell (never pass secrets as CLI args or commit them):
   ```bash
   export T212_MODE=demo
   export T212_BASE_URL=https://demo.trading212.com
   export T212_API_KEY="your-demo-api-key"
   export T212_API_SECRET="your-demo-api-secret"
   ```
3. Run read-only commands first (`capabilities`, `instruments`, `portfolio`, `reconcile`) with `--config configs/demo.example.json`.

## 5. Failure & Recovery Playbook

### Scenario A: HTTP 429 Rate Limit
- **Behavior**: `RateLimitController` parses `x-ratelimit-reset` and `Retry-After`, sleeps up to `max_retry_wait_seconds`, and retries up to `max_rate_limit_retries`.
- **Action if `RateLimitExceededError` is raised**: Increase polling intervals in `configs/*.json`, verify `InstrumentCache` TTL is `>= 3600s`, and inspect `rate_limiter.all_states()`.

### Scenario B: Timeout / 502 / 503 / 504 After Order Submission
- **Behavior**: `OrderExecutionEngine` marks the SQLite journal record `AMBIGUOUS_OUTCOME`, suppresses any automatic duplicate `POST`, and reconciles against `GET /api/v0/equity/orders` and `GET /api/v0/equity/history/orders`.
  - If matched on broker -> `RECONCILED_FOUND` with `broker_order_id` attached (`duplicate_prevented=True`).
  - If absent on broker -> `RECONCILED_NOT_FOUND`.
- **Operator action for `RECONCILED_NOT_FOUND`**: Inspect exported audit events by `correlation_id`, verify account cash/positions manually, and only then issue a new explicitly approved order intent.

### Scenario C: Cash Reconciliation Discrepancy (`is_reconciled=False`)
- **Action**: Inspect `discrepancies` in `CashReconciliationReport`. Common causes include unsettled corporate actions, delayed dividend postings, FX rate drift between fixture rates and broker fill FX rates, or a pending order blocking funds outside history.
