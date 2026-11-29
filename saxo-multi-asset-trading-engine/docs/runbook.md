# Operational Runbook

## 1. Running Offline Verification & Portfolio Demo

```bash
# 1. Validate SIM-only configuration
PYTHONPATH=src python3 -m saxo_engine.cli validate-config --config configs/sim_config.json

# 2. Run full unit, replay, and integration test suite
./scripts/run_tests.sh

# 3. Run the deterministic multi-asset offline demo
./scripts/run_demo.sh --output-dir artifacts/demo
```

Generated artifacts in `artifacts/demo/`:
- `portfolio_report.md` — Human-readable account balances, positions, market books, stream recovery trace, and reconciliation summary.
- `portfolio_report.json` — Machine-readable structured report.
- `stream_recovery_trace.json` — Complete chronological streaming control & delta trace.
- `audit_trail.jsonl` — Correlation-ID-tagged structured audit log (with secrets automatically redacted).
- `demo_oms.sqlite3` — Persisted local OMS orders and fills ledger.

## 2. Incident & Recovery Procedures

### Expired or Revoked OAuth Token (`TokenExpiredError`)
1. Inspect `audit_trail.jsonl` for `AUTH_TOKEN_REJECTED` or `AUTH_TOKEN_REFRESH` events by `correlation_id`.
2. Confirm `SAXO_ENVIRONMENT=SIM` and verify SIM OAuth credentials are injected via environment variables (never committed to Git).
3. Re-authenticate against `https://sim.logonvalidation.net/token` and restart the adapter session.

### Streaming Subscription Reset (`_resetsubscriptions`) or Disconnect (`_disconnect`)
1. `StreamingSubscriptionManager` automatically clears stale book state, fetches a fresh snapshot (or activates labelled fixture fallback when SIM returns `UNAVAILABLE`), increments `ContextId` on reconnect, and applies exponential backoff up to `max_reconnect_attempts`.
2. If reconnects exceed `max_reconnect_attempts`, halt order submission (stale-data checks will reject orders automatically once `max_quote_age_seconds` elapses) and inspect `stream_recovery_trace.json`.

### Ambiguous Order Submission Timeout (`AMBIGUOUS_PENDING_RECON`)
1. **Do not retry blindly.** The OMS enforces `require_reconciliation_before_retry=true` and will raise `AmbiguousExecutionError` for any duplicate attempt on the same `ExternalReference`.
2. Run `reconcile_account(account_key)` (or `POST /reconcile/{account_key}` in API mode).
3. Review the `ReconciliationReport`:
   - If resolved as `AMBIGUOUS_ORDER_RESOLVED_ON_BROKER`: the broker order and fill have been synced into local state; no retry is needed.
   - If resolved as `AMBIGUOUS_ORDER_ABSENT_ON_BROKER`: the order never reached the broker; issue a fresh order intent with a new `ExternalReference` if still desired.
4. If `POSITION_QUANTITY_DRIFT` or `PHANTOM_BROKER_ORDER` is reported (`is_clean=False`), halt automated execution for that account and reconcile manually against Saxo SIM portal statements before resuming.
