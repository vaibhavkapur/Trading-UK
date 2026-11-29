# Saxo MCP Server

Unofficial Model Context Protocol (MCP) server for **Saxo SIM** multi-asset research, portfolio inspection, and human-approved demo order workflows.

> **Status:** Reproducible engineering prototype (offline-first, SIM-only). **No live trading is enabled** and live Saxo endpoints are unconditionally blocked.

---

## Key Capabilities

- **Multi-asset SIM research & portfolio tools**: `search_instruments`, `get_account`, `get_positions`, `get_quote`, `get_capabilities`.
- **Strict `(UIC, AssetType)` identity validation**: Rejects any valid Saxo UIC paired with the wrong `AssetType` (`UIC_ASSET_TYPE_MISMATCH`).
- **SIM-only network & OAuth boundary**: `NetworkPolicy` allowlists only `gateway.saxobank.com/sim/openapi/*` and `sim.logonvalidation.net/*`, unconditionally blocking live Saxo API and OAuth hosts (`LIVE_ENDPOINT_BLOCKED`). SIM tokens refuse attachment to live URLs.
- **Honest missing market data & SIM limitations**: Unentitled or absent SIM feeds return `status: "UNAVAILABLE"` (`NO_SIM_FEED` / `MISSING_ENTITLEMENT`) and `null` mark-to-market fields — prices are never fabricated. Missing SIM reporting endpoints (historical performance, tax statements) are surfaced explicitly.
- **Exact scaled-integer decimal arithmetic**: `BigInt`-backed `Decimal` with documented `HALF_EVEN` rounding, GBP conversion, exact tick/lot increment validation, and UTC ISO-8601 timestamps.
- **Expiring proposals + out-of-band human approval**: `propose_order` enforces account/asset capability policies, GBP notional/quantity limits, and stale-quote checks. **No approval tool is exposed to the LLM** — `submit_approved_order` requires an HMAC-SHA256 `ApprovalReceipt` minted out-of-band by `TrustedApprovalBridge`.
- **Ambiguous-timeout reconciliation**: Gateway timeouts transition proposals to `RECONCILIATION_REQUIRED` and block blind retries until `reconcile_proposal` checks the SIM broker by `externalReference`.

---

## Architecture

```mermaid
flowchart LR
    Agent["MCP Client / LLM"] <-->|JSON-RPC stdio / InMemory| Server["McpServer (10 Tools)"]
    Server --> Service["SaxoMcpService"]
    Service --> Controls["Decimal · UIC/AssetType · CapabilityPolicy · ProposalStore · AuditLogger"]
    Service --> Bridge["TrustedApprovalBridge\n(HMAC-SHA256 Verification)"]
    Human["Human Operator\n(Out-of-Band)"] -->|Signed ApprovalReceipt| Bridge
    Service --> Port["SaxoBrokerPort"]
    Port --> Fixture["FixtureSaxoAdapter\n(Default Offline Fixtures)"]
    Port --> Http["SaxoSimHttpAdapter\n(Optional SIM REST)"]
    Http --> Policy["NetworkPolicy + SimOAuthClient\n(SIM Only · Live Blocked)"]
```

See [docs/architecture.md](docs/architecture.md), [docs/runbook.md](docs/runbook.md), [docs/sample-transcript.md](docs/sample-transcript.md), [docs/implementation-notes.md](docs/implementation-notes.md), and the generated JSON Schema manifest [docs/tool-manifest.json](docs/tool-manifest.json).

---

## Project Layout

```text
saxo-mcp-server/
├── configs/         # Safe offline default and env-var-only SIM OAuth example
├── docs/            # Architecture, runbook, transcripts, tool-manifest.json, notes
├── fixtures/        # Synthetic multi-asset UK Stock, ETF, FX, Bond, CFD fixtures
├── scripts/         # Offline demo (demo.ts) and schema manifest generator
├── src/
│   ├── adapters/    # SaxoBrokerPort, FixtureSaxoAdapter, SaxoSimHttpAdapter
│   ├── auth/        # SimOAuthClient (PKCE, refresh, expiry, redaction)
│   ├── config/      # Zod config schema and SIM-endpoint startup validator
│   ├── domain/      # Decimal, types, errors, identity, policy, proposals
│   ├── mcp/         # MCP tool registrations (no model approval tool)
│   ├── observability/ # Correlation-ID AuditLogger
│   ├── security/    # NetworkPolicy, TrustedApprovalBridge, redaction
│   └── services/    # SaxoMcpService application orchestration
└── tests/           # Unit, MCP protocol integration, and reconciliation replay tests
```

---

## Quick Start

Requires **Node.js >= 20**. Clean checkout runs completely offline with zero credentials or external brokerage account.

```bash
npm install
```

### Run the Offline Portfolio Demo
```bash
npm run demo
```

### Run Automated Tests (Unit, Integration & Replay)
```bash
npm test
```

### Typecheck, Build & Regenerate Tool Manifest
```bash
npm run typecheck
npm run build
npm run manifest
```

### Start the MCP Server over Stdio
```bash
npm start
# Or with an explicit config path:
npx tsx src/index.ts --config configs/default.offline.json
```

---

## MCP Tools Exposed

| Tool | Purpose | Mutates State |
|---|---|---|
| `search_instruments` | Multi-asset instrument discovery (`Stock`, `Etf`, `FxSpot`, `Bond`, `CfdOnIndex`) | No |
| `get_account` | SIM account balances, policy permissions, and missing SIM reporting notices | No |
| `get_positions` | Open positions with exact GBP cost basis, asset-class summary, and honest unpriced counts | No |
| `get_quote` | Strict `(uic, assetType)` quote lookup; marks missing feeds `UNAVAILABLE` | No |
| `get_capabilities` | Redacted SIM OAuth state, blocked live-host guarantee, and account policies | No |
| `propose_order` | Creates expiring SIM-only proposal with tick/lot, staleness, and risk-limit checks | Local proposal store |
| `get_proposal` | Inspects a proposal's state, payload hash, and expiration | No |
| `list_proposals` | Lists proposals with updated expiration states | No |
| `submit_approved_order` | Submits SIM demo order **only** with out-of-band human `ApprovalReceipt` | SIM demo order |
| `reconcile_proposal` | Queries SIM broker by `externalReference` before retrying ambiguous timeouts | Local proposal state |

---

## Example Output (Measured Local Offline Demo)

Measured on **Node.js v20.20.2**, **macOS (`darwin/arm64`)**, running `npm run demo` in `offline-fixture` mode (15 audited MCP operations over `InMemoryTransport`, zero external network calls, **16 ms** elapsed wall-clock time):

```text
==========================================================================
  SAXO MCP SERVER — OFFLINE SIM PORTFOLIO DEMONSTRATION
==========================================================================
Environment: SIM (offline-fixture) | Node v20.20.2 | darwin/arm64
Secrets required: NONE | External network calls: ZERO

  Found 5 LSE Stock/ETF instruments and 2 FX Spot instruments (GBPUSD, EURGBP)
  SIM-UK-MULTI-001 holdings: 4 total (3 valued, 1 unvalued due to missing SIM quote)
  SIM-UK-EQUITY-002 holdings: 2 total (2 valued, 0 unvalued)

  UKT425_32 (44102/Bond — missing SIM feed, never fabricated):
    {"status":"UNAVAILABLE","unavailableReason":"NO_SIM_FEED"}
  UIC 211 with wrong AssetType FxSpot (expected rejection):
    {"error":"InstrumentIdentityError","code":"UIC_ASSET_TYPE_MISMATCH"}
  Live host policy check (expected block):
    {"error":"LiveEndpointBlockedError","code":"LIVE_ENDPOINT_BLOCKED"}

  Created proposal prop-49416b6e-b7d: Buy 25 AZN:xlon @ 116.50 GBP (est GBP 2912.50)
  Unapproved submission attempt (expected block):
    {"error":"ApprovalError","code":"APPROVAL_REQUIRED"}
  Approved SIM demo order confirmation:
    {"orderId":"SIM-ORD-1001","status":"Working","environment":"SIM"}

  Failure & Recovery (Ambiguous Timeout + Reconciliation):
    1) AMBIGUOUS_BROKER_RESPONSE -> proposal locked in RECONCILIATION_REQUIRED
    2) Blind retry blocked -> RECONCILIATION_REQUIRED
    3) reconcile_proposal -> ORDER_CONFIRMED_ON_BROKER (SIM-ORD-1002 recovered, no duplicate)

  Total audited MCP operations: 15 | Elapsed wall-clock time: 16 ms
```

---

## Limitations & Safety Disclaimers

- **Prototype only**: Designed for offline simulation and authorized Saxo SIM experimentation; not a production trading service or investment advice.
- **No live execution**: Live Saxo hosts (`gateway.saxobank.com/openapi/*`, `live.logonvalidation.net`) are blocked in code.
- **External SIM API access**: Optional `sim-http` mode requires your own Saxo Developer SIM app registration, OAuth credentials provided strictly via environment variables, and verification of current Saxo OpenAPI schemas, entitlements, quotas, and jurisdiction terms.
- **In-memory proposal store**: Proposals and fixture order ledgers live in process memory by default; durable storage would be required for multi-process deployments.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation-notes.md)
- [Sample MCP Transcript](docs/sample-transcript.md)
- [MCP Tool Manifest](docs/tool-manifest.json)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/saxo-mcp-server.yml)
