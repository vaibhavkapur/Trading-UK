# OANDA MCP Server — Operations Runbook

## 1. Local Setup & Verification (Offline, Zero Secrets)

```bash
cd oanda-mcp-server
npm install
npm run typecheck
npm run build
npm test
npm run demo
```

## 2. Starting the MCP Server (Stdio)

Default offline fixture mode (no credentials required):

```bash
npm start
```

Custom config path:

```bash
OANDA_MCP_CONFIG=/path/to/practice.config.json npm start
```

## 3. Optional Practice-Only HTTP Mode

Live OANDA endpoints are disabled in code and cannot be enabled via config. To connect to an authorized **practice** account only:

1. Copy `configs/practice.example.json` to a local untracked config (e.g., `practice.local.json`), set `"mode": "practice-http"`, and update `"accountId"`.
2. Export credentials via environment variables (never put them in config JSON, fixtures, prompts, or Git):

```bash
export OANDA_PRACTICE_TOKEN="<your-practice-token>"
export OANDA_APPROVAL_HMAC_SECRET="<32+-char-operator-secret>"
OANDA_MCP_CONFIG=./practice.local.json npm start
```

## 4. Failure & Recovery Playbooks

### A. Transaction-Stream Gap (`gapDetected: true`)

- **Symptom**: `get_transactions` receives non-contiguous transaction IDs (e.g., `1006` then `1009`, skipping `1007`, `1008`).
- **Automatic Action**: `ReconciliationService` records `transactions.gap_detected` in the audit log, fetches a full account snapshot and full transaction ledger from the transport, reconciles missing IDs, updates `lastKnownTransactionID`, and returns `snapshotRefreshed: true` with `missingTransactionIDs`.
- **Operator Check**: Inspect recovered transactions and call `reconcile_account` if needed to confirm exposure reconciliation (`reconciled: true`).

### B. Ambiguous Order Submission (`AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION`)

- **Symptom**: Upstream HTTP 504 / network drop occurs during `submit_practice_proposal`.
- **Automatic Action**: The proposal is marked `SUBMITTED_AMBIGUOUS`. The service checks the transaction ledger for `clientOrderId`. If the fill landed, it immediately recovers and returns `RECONCILED_ALREADY_FILLED` with zero duplicate orders. If the fill is not present, it throws `AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION` and refuses any blind retry.
- **Operator Action**: Run `reconcile_account` and inspect `get_transactions` to confirm whether `clientOrderId` executed before creating a fresh proposal.

### C. Market Closed (`MARKET_CLOSED`) or Stale Quote (`STALE_QUOTE`)

- **Symptom**: `create_practice_proposal` or `submit_practice_proposal` returns `MARKET_CLOSED` (Fri 22:00 UTC–Sun 22:00 UTC or `tradeable: false`) or `STALE_QUOTE` (`ageMs > quoteMaxAgeMs`).
- **Behavior**: Read-only tools (`list_instruments`, `get_prices`, `get_exposure`, `get_transactions`) remain available. Order proposals remain blocked until fresh tradeable quotes arrive during open market hours.

### D. Prompt-Injection Alert (`injectionIndicatorsDetected` non-empty)

- **Symptom**: Untrusted broker fields (instrument descriptions, account alias, transaction comments) contain suspicious instructions, live host URLs, script tags, or secret-exfiltration attempts.
- **Automatic Action**: The offending field is replaced with `[UNTRUSTED_TEXT_REDACTED:<indicators>]`, flagged in `injectionIndicatorsDetected`, and wrapped with `untrustedDataNotice`.
- **Operator Action**: Review the audit trail by `correlationId` and confirm no unexpected proposal creation occurred.
