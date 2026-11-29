# Trading 212 MCP Server

Unofficial TypeScript Model Context Protocol (MCP) wrapper around the documented Trading 212 beta public API (`v0`), built for read-only account/instrument queries and cryptographically gated **demo-only** order intents.

> **Engineering prototype notice:** This project defaults to offline synthetic fixtures (`offline_fixture`) and permanently blocks `https://live.trading212.com`. It is not affiliated with Trading 212 and is not a production brokerage or financial-advice service.

---

## Key Capabilities

- **Read-only MCP queries**: `list_instruments`, `get_account`, `get_positions`, `list_orders`, and `get_rate_limits`.
- **Cursor-based polling & quota visibility**: Tracks documented Trading 212 per-endpoint rate-limit windows, synchronizes with `x-ratelimit-*` headers, exposes cursor pagination (`nextCursor` / `nextPagePath`), and explicitly reports `streamingSupported: false` (no real-time WebSocket claims).
- **Demo-only two-step order workflow**: `propose_order` creates an expiring proposal with an immutable canonical SHA-256 `proposalDigest`; `approve_demo_order` requires a single-use HMAC-SHA256 `ApprovalToken` signed by a **separate out-of-band trusted approval surface** (`TrustedApprovalAuthority` / `npm run approve`).
- **Defense-in-depth domain controls**: Enforces `DEMO_INVEST` account type, demo-only host/endpoint allowlist, exact `BigInt` scaled-integer decimal math (`GBX` → `GBP`, `HALF_EVEN` rounding), stale-data freshness checks, fractional-limit and short-sell restrictions, and reconciliation before any ambiguous retry.
- **Secret isolation & redacted auditing**: Secrets live only in `SecretStore` (masked in logs/JSON/inspect) and every tool call writes a redacted JSONL audit record with `correlationId` and `configVersion`.

---

## Architecture

```mermaid
flowchart LR
    Client["MCP Client / LLM Host"] -->|"JSON-RPC over stdio / InMemory"| Server["Trading 212 MCP Server (Zod Schemas)"]
    Server --> Service["Trading212Service (Domain & Risk Controls)"]
    Service --> Decimal["ScaledDecimal (BigInt GBP/GBX)"]
    Service --> Quota["QuotaManager (Per-Endpoint Allowlist & x-ratelimit-*)"]
    Service --> Audit["AuditLogger (Redacted JSONL + correlationId)"]
    Service --> Store["ProposalStore (Canonical SHA-256 Digest)"]
    Service --> Transport{"Trading212Transport"}
    Transport -->|"Default (Zero Secrets)"| Fixture["FixtureTransport (Synthetic UK ETFs)"]
    Transport -->|"Optional Demo Only"| Http["HttpTrading212Transport (demo.trading212.com ONLY)"]
    Secrets["SecretStore (Env Only, Never in MCP)"] -.-> Http
    Secrets -.-> Authority["Separate Trusted Approval Surface (CLI / Out-of-Band)"]
    Operator["Human Operator"] -->|"Reviews Digest & Signs HMAC Token"| Authority
    Authority -.->|"Single-Use ApprovalToken"| Client
```

See [docs/architecture.md](docs/architecture.md) for numeric/rounding rules, rate-limit tables, and threat-model details, and [docs/runbook.md](docs/runbook.md) for MCP Inspector setup, operator CLI steps, sample prompts, and failure playbooks.

---

## Quick Start (Clean Offline Checkout)

Requires **Node.js >= 20**. Runs with zero API keys and zero external accounts:

```bash
cd trading-212-mcp-server
npm install
npm test
npm run demo
```

### Documented Commands

| Command | Purpose |
| --- | --- |
| `npm run demo` | Runs the end-to-end offline MCP client/server portfolio demonstration (zero secrets) |
| `npm test` | Runs Vitest unit, security, replay, and MCP protocol integration tests |
| `npm run typecheck` | Runs strict TypeScript typechecking (`tsc --noEmit`) |
| `npm run build` | Compiles TypeScript to `dist/` |
| `npm start` | Starts the stdio MCP server (defaults to `offline_fixture` mode) |
| `npm run approve -- --list` | Separate trusted operator CLI for inspecting/signing pending demo proposals |

---

## MCP Tools

| Tool | Mode | Description |
| --- | --- | --- |
| `list_instruments` | Read-only | Filter UK/global equities & ETFs by query, type, or currency with cursor pagination and quota metadata. |
| `get_account` | Read-only | Return account metadata, exact GBP cash balances, execution eligibility (`DEMO_INVEST` only), and rate limits. |
| `get_positions` | Read-only | Return open positions with exact `GBX`→`GBP` market valuation, cost basis, unrealized P&L, and pagination. |
| `list_orders` | Read-only | Query active pending orders and/or cursor-paginated order history (`nextCursor`, `nextPagePath`) with REST polling guidance. |
| `get_rate_limits` | Read-only | Inspect current per-endpoint quota buckets without making upstream requests. |
| `propose_order` | Demo preview | Validate limits, account type, freshness, and cash/holdings; return an expiring proposal + SHA-256 `proposalDigest`. |
| `approve_demo_order` | Demo gated | Verify out-of-band signed `ApprovalToken`, digest integrity, expiry, nonce uniqueness, and reconcile ambiguous timeouts before execution. |

---

## Example Output (Measured Offline Demo)

Captured by running `npm run demo` against local synthetic fixtures (`fixtures/*.json`, 13 audited MCP operations, Node `v20.20.2` on `darwin/arm64`, measured elapsed time `21.8ms`):

```text
=== 0. MCP Tool Discovery ===
Registered MCP tools: list_instruments, get_account, get_positions, list_orders, get_rate_limits, propose_order, approve_demo_order

=== 1. Query Demo Account & UK ETF Positions ===
Open positions (3): totalMarketValueGbp=£13408.40, totalUnrealizedPnlGbp=£440.40
  - VUAGl_EQ: qty=80.00000000 @ 84.5000 GBP -> £6760.00 GBP (P&L £360.00)
  - ISFl_EQ: qty=400.00000000 @ 812.5000 GBX -> £3250.00 GBP (P&L £50.00)
  - VWRLl_EQ: qty=32.00000000 @ 106.2000 GBP -> £3398.40 GBP (P&L £30.40)

=== 3. Preview Demo ETF Order (propose_order) ===
Created proposalId: prop_2ea8dec9c0f4a9c9
Immutable SHA-256 digest: ae7a5f3f203ead9a525880430dc44a79c8afd3ec32845fe27a33042351da8507
Estimated notional: £417.50 GBP | expiresAt: 2026-11-28T10:07:00.000Z

=== 4. Refusal Without Out-of-Band Approval & Refusal of Forged Token ===
No-token refusal: {"code":"APPROVAL_REQUIRED_OUT_OF_BAND","category":"APPROVAL",...}
Forged-token refusal: {"code":"INVALID_APPROVAL_SIGNATURE","category":"APPROVAL",...}

=== 5. Separate Trusted Approval Surface -> Execute Demo Order ===
Executed demo order: status="EXECUTED", order.id=7002001, approvedBy="operator.uk.demo"

=== 6. Refusal of Replayed Approval ===
Replay refusal: {"code":"PROPOSAL_ALREADY_EXECUTED","category":"APPROVAL",...}

=== 7. Failure & Recovery Scenario (ISA Refusal + Ambiguous Timeout Reconciliation) ===
ISA account execution refusal: {"code":"ACCOUNT_TYPE_NOT_ALLOWED_FOR_EXECUTION","category":"UNSUPPORTED_OPERATION",...}
Ambiguous timeout captured: {"code":"SUBMISSION_AMBIGUOUS_RECONCILE_REQUIRED","category":"RECONCILIATION",...}
Reconciled without duplicate order: status="RECONCILED_EXISTING", order.id=7002002, reconciledBeforeRetry=true

=== 8. Audit Summary & Measured Runtime ===
Audit records captured: 13
Outcomes: SUCCESS=8, DENIED=4, ERROR=1
Measured offline demo duration: 21.8ms on Node v20.20.2 (darwin/arm64)
```

---

## Limitations & Operating Constraints

- **Unofficial beta API wrapper**: Trading 212's public `v0` API is beta and subject to schema, quota, account-type, and jurisdiction changes. Recheck official documentation (`https://docs.trading212.com/api`) before enabling optional external demo mode.
- **No real-time streaming**: Data retrieval is strictly REST polling with cursor pagination; never treat responses as low-latency streaming quotes.
- **No live execution**: `https://live.trading212.com`, `LIVE_INVEST`, `ISA`, and `CFD` execution paths are permanently blocked.
- **Currency scope**: Exact notional checks currently support `GBP` and `GBX` (pence) without external FX feeds; other quote currencies are explicitly rejected rather than approximated.
- **Synthetic fixtures**: All data in `fixtures/` is synthetic and intended solely for reproducible local development, testing, and demonstration.

---

## Project Layout

```text
trading-212-mcp-server/
├── configs/                    # Safe default config & example.env (no secrets)
├── docs/                       # Architecture, assumptions, and runbook
├── fixtures/                   # Synthetic UK equity/ETF account, positions, orders
├── scripts/
│   ├── approve-proposal.ts     # Separate trusted operator approval CLI
│   └── demo.ts                 # Zero-secret end-to-end MCP demo
├── src/
│   ├── approval/               # Canonical SHA-256 digest & TrustedApprovalAuthority
│   ├── audit/                  # Redacted JSONL audit logger
│   ├── config/                 # Zod config validation (blocks live host)
│   ├── domain/                 # Exact BigInt ScaledDecimal, types, and Trading212Service
│   ├── errors/                 # Structured provider & control error mapping
│   ├── mcp/                    # MCP server and tool registrations
│   ├── quota/                  # Per-endpoint rate-limit tracker & endpoint allowlist
│   ├── security/               # SecretStore and recursive Redactor
│   ├── transport/              # FixtureTransport & demo-only HttpTrading212Transport
│   ├── index.ts                # Stdio MCP entrypoint
│   └── runtime.ts              # Dependency composition root
└── tests/                      # Unit, security, approval-control, and MCP integration tests
```

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/trading-212-mcp-server.yml)
