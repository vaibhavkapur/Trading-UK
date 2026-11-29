# Operations Runbook, Setup & Sample Prompts

## 1. Local Offline Setup (Zero Secrets)

```bash
cd trading-212-mcp-server
npm install
npm test
npm run demo
```

By default `configs/default.config.json` runs in `offline_fixture` mode against synthetic UK equity/ETF fixtures in `fixtures/`. No API key, funded brokerage account, or outbound network access is required.

## 2. Running the Stdio MCP Server & MCP Inspector

Start the MCP server over stdio:

```bash
npm start
```

Inspect interactively with the official MCP Inspector (when Node/npx network access is available):

```bash
npx @modelcontextprotocol/inspector npm run start
```

Or connect via an MCP host configuration:

```json
{
  "mcpServers": {
    "trading-212-demo": {
      "command": "npx",
      "args": ["tsx", "src/index.ts"],
      "cwd": "/path/to/trading-212-mcp-server",
      "env": {
        "T212_MCP_MODE": "offline_fixture",
        "T212_PROPOSAL_STORE_PATH": "./artifacts/proposals.json"
      }
    }
  }
}
```

## 3. Out-of-Band Operator Approval Workflow

To approve a demo order proposal created by `propose_order` in a running stdio server:

1. Start the MCP server with a shared `T212_APPROVAL_SIGNING_SECRET` (kept strictly outside prompts, Git, and MCP tool outputs).
2. The assistant calls `propose_order` and presents the returned `proposalId`, order details, `estimatedNotionalGbp`, `expiresAtUtc`, and `proposalDigest` to the human operator.
3. In a **separate trusted terminal**, the operator inspects pending proposals:
   ```bash
   npm run approve -- --list
   ```
4. The operator signs the verified digest out-of-band:
   ```bash
   T212_APPROVAL_SIGNING_SECRET="<operator-secret>" npm run approve -- \
     --proposal-id prop_xxxxxxxx \
     --digest <64-char-sha256-digest> \
     --approver operator.alice \
     --reason "Verified demo ETF limit order" \
     --confirm-demo-approval
   ```
5. The resulting single-use `approvalToken` JSON is passed to `approve_demo_order` before `expiresAtUtc`.

## 4. Sample Prompts for MCP Clients

- **Portfolio summary**: *"Check my Trading 212 demo account cash balance and list my open UK ETF positions with GBP market values and unrealized P&L."*
- **Instrument lookup**: *"Search Trading 212 instruments for Vanguard ETFs quoted in GBP and show their min/max trade quantities and rate-limit status."*
- **Cursor-paginated order audit**: *"Fetch the first 2 historical orders using `list_orders` with `scope: 'history'`, then follow `nextCursor` to fetch page 2 and note the polling interval guidance."*
- **Demo order preview (safe dry run)**: *"Preview a demo LIMIT BUY for 5 shares of `VUAGl_EQ` at £83.50 using `propose_order`. Do not attempt to approve it—show me the canonical digest and expiry so I can review it out-of-band."*

## 5. Failure & Recovery Playbooks

### Scenario A: HTTP 429 / Local Quota Guard (`RATE_LIMITED`)
- **Symptom**: Tool returns `ok: false`, `error.category: "RATE_LIMIT"`, `error.retryable: true`, and `error.retryAfterSeconds`.
- **Recovery**: Call `get_rate_limits` (does not consume broker quota) or wait `retryAfterSeconds` before polling again. Never tighten polling intervals below `pollingGuidance.recommendedMinIntervalMs`.

### Scenario B: ISA or Live Account Execution Attempt (`ACCOUNT_TYPE_NOT_ALLOWED_FOR_EXECUTION`)
- **Symptom**: `propose_order` or `approve_demo_order` returns `category: "UNSUPPORTED_OPERATION"`.
- **Recovery**: Confirm you are connected to a `DEMO_INVEST` account. ISA and live Trading 212 accounts are read-only by design and live endpoints (`live.trading212.com`) are permanently blocked.

### Scenario C: Ambiguous Submission Timeout (`SUBMISSION_AMBIGUOUS_RECONCILE_REQUIRED`)
- **Symptom**: `approve_demo_order` times out (HTTP 408/504 or network abort) during `POST /api/v0/equity/orders/...`. The proposal transitions to `SUBMISSION_AMBIGUOUS`.
- **Recovery**: Re-invoke `approve_demo_order` with the same `proposalId`, `proposalDigest`, and `approvalToken`. The server reconciles against `GET /api/v0/equity/orders`:
  - If the broker already accepted the order, returns `status: "RECONCILED_EXISTING"` (`reconciledBeforeRetry: true`) **without placing a duplicate order**.
  - If no matching order exists on the broker, transitions the proposal to `REJECTED` (`RECONCILIATION_ORDER_NOT_FOUND`) and requires a fresh proposal and human approval rather than a blind retry.

### Scenario D: Expired, Mutated, or Replayed Proposal
- **Symptom**: `PROPOSAL_EXPIRED`, `APPROVAL_TOKEN_EXPIRED`, `PROPOSAL_MUTATED`, or `PROPOSAL_ALREADY_EXECUTED`.
- **Recovery**: Create a new proposal via `propose_order` against fresh market/account data and obtain a fresh out-of-band approval token.
