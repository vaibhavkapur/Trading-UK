# Operational Runbook (Demo & Offline Simulation)

## 1. Safety Policy: Demo-Only Enforcement

- **Default mode:** `offline_mock` (`mock://demo-api.ig.com/gateway/deal`, `mock://demo-apd.marketdatasystems.com`). No secrets or external network access are required.
- **Hard block on live endpoints:** `DemoAllowlist` rejects `api.ig.com`, `apd.marketdatasystems.com`, `live-api.ig.com`, and any non-`demo-` `*.ig.com` host at startup and prior to every login/stream connection.
- **Credentials hygiene:** Optional external demo credentials are read exclusively from environment variables (`IG_DEMO_API_KEY`, `IG_DEMO_IDENTIFIER`, `IG_DEMO_PASSWORD`) and redacted in `repr()`, `str()`, and logged HTTP headers. Never commit `.env` files or API keys to Git.

## 2. Standard Commands

```bash
# Run full unit, integration, and fault-injection test suite
./scripts/run_tests.sh

# Run offline portfolio demo (writes artifacts/deal_lifecycle_trace.json & demo_report.md)
./scripts/run_demo.sh

# Verify demo allowlist and optional external demo eligibility
PYTHONPATH=src python3 -m ig_engine.cli --root . smoke-demo
```

## 3. Failure & Recovery Playbooks

### A. Streaming Disconnection (`STREAM_UNAVAILABLE:DISCONNECTED`)
1. **Automatic behavior:** `RiskGuard` fails closed and rejects all new open/close intents while `stream.state != CONNECTED`.
2. **Recovery:** Invoke `stream.reconnect()` (exponential backoff from `reconnect_base_delay_seconds` up to `reconnect_max_delay_seconds`, max `max_reconnect_attempts`). Active `MARKET:*`, `ACCOUNT:*`, and `TRADE:*` subscriptions are restored automatically.
3. **Verification:** Wait for a fresh `PriceTick` (`age <= max_quote_age_seconds`) before resuming order submission.

### B. Stale Quotes (`STALE_QUOTE`) or Non-Tradeable Market (`MARKET_NOT_TRADEABLE`)
1. **Automatic behavior:** New risk-increasing intents are blocked when quote age exceeds `streaming.max_quote_age_seconds` or `market_status != TRADEABLE`.
2. **Recovery:** Confirm stream heartbeat and market hours in IG instrument metadata. If a market enters `EDITS_ONLY` while a position is open, closes are permitted only when `risk.allow_close_on_edits_only` is `true`.

### C. Broker Rejected Deal Confirmation (`dealStatus=REJECTED`)
1. **Automatic behavior:** `ExecutionService` persists the rejected `DealConfirmation` and appends `DEAL_CONFIRMATION_REJECTED` to `audit_events`. **No local position is created** and portfolio exposure remains unchanged.
2. **Investigation:** Inspect `deal_confirmations.reason` (e.g., `INSUFFICIENT_FUNDS`, `ATTACHED_ORDER_LEVEL_ERROR`, `MARKET_CLOSED`) and correlate via `correlation_id` in `audit_events`.

### D. Ambiguous Submission Timeout (`TransportTimeoutError`)
1. **Automatic behavior:** Do **not** blindly resubmit the order. `ExecutionService` logs `SUBMISSION_TIMEOUT_RECONCILING` and polls `GET /confirms/{dealReference}` up to `confirmation.max_poll_attempts`.
2. **If confirmation resolves:** Local position and exposure are updated idempotently using the broker's authoritative `dealId` and fill level.
3. **If confirmation still times out:** `ExecutionService` logs `CONFIRMATION_TIMEOUT` without inventing a local position. Run `engine.reconcile_with_broker(correlation_id)` to synchronize local open positions against `GET /positions` before placing any further orders.
