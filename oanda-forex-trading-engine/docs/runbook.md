# Operations Runbook — Disconnect, Recovery & Reconciliation

## 1. Routine Offline Verification

```bash
# Run full unit, integration, failure-case, and replay test suite
./scripts/run_tests.sh

# Run offline GBP/USD portfolio & disconnect/recovery demonstration
python3 scripts/run_demo.py

# Inspect discovered instrument metadata and pip conventions
PYTHONPATH=src python3 -m oanda_engine instruments
```

## 2. Failure & Recovery Scenario (Disconnect Replay)

The offline replay (`fixtures/disconnect_recovery_replay.json`) validates the complete incident lifecycle:

1. **Normal intake:** Pricing and transaction streams connect; initial `+25,000 GBP_USD` fill (`tx #102`) is ingested. A duplicate copy of `tx #102` arrives and is ignored without double-counting exposure.
2. **Transport disconnect:** A TCP/HTTP reset drops the stream at `2026-06-10T22:00:00Z`. The coordinator marks `needs_reconciliation = True`.
3. **Order gating during outage:** An attempted `-5,000 GBP_USD` order is immediately rejected with `STREAM_RECONCILIATION_REQUIRED`.
4. **Outage events on broker side:** While disconnected, Wednesday triple rollover (`DAILY_FINANCING`, `tx #103`, `-£3.8014`) and a partial close (`tx #104`/`#105`, `-10,000 GBP_USD @ 1.27850`, `+£33.6332`) occur.
5. **Cursor catch-up & snapshot reconciliation:** `reconcile_and_recover()` calls `transactions/sinceid?id=102`, applies transactions `103`, `104`, `105` idempotently, and validates ledger balance (`£50,029.8318`) against the account snapshot (`diff = £0.0000`).
6. **Stale quote gate:** A pre-recovery stale quote (`21:59:40Z`) still blocks order submission (`STALE_QUOTE`).
7. **Fresh quote & resume:** Once fresh post-recovery quotes arrive (`22:00:26Z`), the closing `-15,000 GBP_USD` order executes (`@ 1.28120`, `+£81.9544`). A subsequent retry with the same `client_order_id` reconciles to `ALREADY_FILLED` without double execution.

## 3. Handling Reconciliation Discrepancies

If `ReconciliationReport.in_sync` is `False` (ledger balance differs from broker snapshot beyond tolerance, or cursor lags snapshot):
1. Do **not** override the order gate automatically.
2. Inspect the `RECONCILIATION` audit record (by `correlation_id`) to see `balance_diff` and `discrepancies`.
3. Verify whether an unsupported manual adjustment (e.g. `TRANSFER_FUNDS` or broker correction) occurred in the practice account history.
4. Re-bootstrap from an authoritative snapshot only after resolving the root cause.

## 4. Optional Authorised Practice Mode

Live endpoints are disabled in code. If connecting to your own authorised OANDA **practice** account:
1. Copy `configs/.env.example` to `.env` (gitignored).
2. Set `OANDA_TRANSPORT=http`, `OANDA_ACCOUNT_ID`, and `OANDA_API_TOKEN` in your local environment (never commit tokens).
3. Verify current OANDA v20 API terms, UK/FCA eligibility, rate limits, and endpoint schemas before enabling external calls.
