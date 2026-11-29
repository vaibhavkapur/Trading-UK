# Operations Runbook

## 1. Local Offline Setup (Zero Secrets)

```bash
cd ig-mcp-server
npm install
npm run typecheck
npm test
npm run demo
```

To start the MCP server on stdio for a local MCP client (offline fixture mode by default):

```bash
npm start
```

## 2. Optional IG Demo REST Mode

> **Warning:** Only authorised IG **Demo** accounts are supported. Live endpoints (`api.ig.com`) and live credential variables are hard-blocked in code.

1. Copy `configs/demo-rest.example.json` to a local untracked path (or use it directly).
2. Export your IG Demo credentials in the shell environment (never place credentials in JSON configs, prompts, fixtures, or Git):

```bash
export IG_MCP_CONFIG="configs/demo-rest.example.json"
export IG_DEMO_API_KEY="<your-demo-api-key>"
export IG_DEMO_IDENTIFIER="<your-demo-username>"
export IG_DEMO_PASSWORD="<your-demo-password>"
export IG_APPROVAL_SIGNING_KEY_HEX="$(openssl rand -hex 32)"
npm start
```

## 3. Failure & Recovery Scenarios

### Scenario A: Stale Quote or Closed Market Rejection
- **Symptom:** `create_demo_proposal` returns `isError: true` with `QUOTE_FRESHNESS` or `MARKET_TRADEABLE` failing in `policyChecks`.
- **Action:** Do not override the freshness threshold blindly. Confirm market trading hours (`Europe/London`) via `get_market`, verify the streaming snapshot bridge or REST poll is healthy, and re-create a fresh proposal once `freshness.state === "FRESH"` and `marketStatus === "TRADEABLE"`.

### Scenario B: Broker Deal Confirmation Rejection (`DEAL_CONFIRMATION_REJECTED`)
- **Symptom:** `execute_demo_proposal` returns `ok: false`, `errorCode: "DEAL_CONFIRMATION_REJECTED"`, and `confirmation.reason` (e.g., `ATTACHED_ORDER_LEVEL_ERROR` or `INSUFFICIENT_FUNDS`).
- **Verification:** Call `get_positions` to verify no phantom position was added. Inspect `artifacts/audit.jsonl` by `correlationId`.
- **Action:** Adjust stop distance or size per `get_market` dealing rules and create a new proposal for fresh human approval.

### Scenario C: Ambiguous Timeout & Mandatory Reconciliation (`AMBIGUOUS_SUBMISSION_RECONCILE_REQUIRED`)
- **Symptom:** Network timeout occurs during `POST /positions/otc`. The server marks the proposal `EXECUTION_AMBIGUOUS_RECONCILE_REQUIRED` and blocks subsequent executions with `RECONCILIATION_REQUIRED`.
- **Recovery:**
  1. Do **not** blindly resubmit the order.
  2. Call `get_deal_confirmation` with the returned `dealReference`.
  3. If `dealStatus === "ACCEPTED"`, the position is committed once idempotently and the reconciliation lock clears.
  4. If `dealStatus === "REJECTED"`, the lock clears safely with no fill; operator may issue a new proposal if still desired.
  5. If `dealStatus === "UNKNOWN"`, inspect the IG Demo web portal and audit log (`artifacts/audit.jsonl`) before taking further action.

### Scenario D: Untrusted / Forged Approval (`UNTRUSTED_OR_INVALID_APPROVAL`)
- **Symptom:** Execution blocked with `MODEL_APPROVER_FORBIDDEN`, `INVALID_APPROVAL_SIGNATURE`, `PROPOSAL_HASH_MISMATCH`, or `APPROVAL_REPLAY_DETECTED`.
- **Action:** Inspect the audit log by `correlationId`. Only an out-of-band human operator holding the host signing key may approve a valid, unexpired proposal.
