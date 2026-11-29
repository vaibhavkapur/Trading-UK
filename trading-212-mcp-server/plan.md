# Trading 212 MCP Server — Implementation Plan

**Project:** 08/30 · **Repository:** `trading-uk/trading-212-mcp-server`  
**Status:** Implemented · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Develop an unofficial MCP wrapper around the documented Trading 212 beta API, for account queries and explicitly approved demo intents.

**Suggested stack:** TypeScript, MCP SDK, Zod, Vitest, HTTP client.

**Dependencies:** Project 2 client optional.

## 2. Scope and architecture

- Tools: list_instruments, get_account, get_positions, list_orders
- Demo-only propose_order and approve_demo_order with immutable proposal digest
- API quota manager and structured provider error mapping
- Secret store and redacted audit log

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
trading-212-mcp-server/
├── plan.md
├── README.md
├── src/             # domain logic and application entry point
├── tests/           # unit, integration and replay tests
├── fixtures/        # synthetic or explicitly redistributable data
├── configs/         # safe example configuration
├── docs/            # architecture, assumptions and runbook
└── scripts/         # setup, demo and evaluation
```

Use the idiomatic language-specific build layout if needed. Provide one documented command for a local demo and one for tests.

## 3. Implementation milestones

### Phase 1: Foundation and contracts
- [x] Define typed MCP tools and fixture transport; implement read-only account and instrument queries.
- [x] Add automated tests and update the implementation notes for this milestone.

**Implementation notes (Phase 1):**
- Defined domain contracts (`src/domain/types.ts`), exact `BigInt` scaled-integer decimal math (`src/domain/decimal.ts` with `GBP`/`GBX` conversion and `HALF_EVEN` rounding), and Zod-validated config (`src/config/config.ts`) hard-blocking `https://live.trading212.com`.
- Built `FixtureTransport` (`src/transport/fixtureTransport.ts`) over synthetic UK equity/ETF fixtures (`fixtures/*.json`) decoupled via `Trading212Transport`.
- Implemented read-only queries (`list_instruments`, `get_account`, `get_positions`, `list_orders`, `get_rate_limits`) with Vitest coverage (`tests/decimal.test.ts`, `tests/mcp-integration.test.ts`).

### Phase 2: Core implementation
- [x] Implement cursor/polling logic where documented and expose rate-limit information; avoid claiming real-time streaming data.
- [x] Add automated tests and update the implementation notes for this milestone.

**Implementation notes (Phase 2):**
- Implemented `QuotaManager` (`src/quota/quotaManager.ts`) encoding documented Trading 212 `v0` per-endpoint windows, `x-ratelimit-*` header synchronization, strict endpoint allowlist enforcement, and explicit `pollingGuidance` (`streamingSupported: false`).
- Implemented cursor pagination (`cursor`, `limit`, `nextCursor`, `nextPagePath`, `hasMore`) for order history and list tools, plus optional demo-only `HttpTrading212Transport` (`src/transport/httpTransport.ts`) and structured provider error mapping (`src/errors/providerErrors.ts`).
- Verified quota enforcement, header sync, secret redaction, and HTTP error mapping in `tests/security-and-quota.test.ts`.

### Phase 3: Reliability and domain controls
- [x] Create expiring demo proposal workflow with separate trusted approval surface; enforce account type, quantity and endpoint allowlist.
- [x] Add automated tests and update the implementation notes for this milestone.

**Implementation notes (Phase 3):**
- Implemented canonical SHA-256 `proposalDigest` (`src/approval/digest.ts`), expiring proposals with `ProposalStore` (`InMemoryProposalStore` and cross-process `FileProposalStore`), and out-of-band `TrustedApprovalAuthority` (`src/approval/authority.ts`) + standalone operator CLI (`scripts/approve-proposal.ts`) using HMAC-SHA256 tokens and single-use nonce tracking.
- Enforced `DEMO_INVEST` account allowlist (blocking `ISA`, `LIVE_INVEST`, `CFD`), demo host/endpoint allowlists, stale-data checks (`maxDataAgeSeconds`), quantity/notional/fractional-limit/short-sell controls, and ambiguous-timeout reconciliation before retry (`src/domain/service.ts`).
- Verified prompt-injection resistance, mutation detection, expiry, replay refusal, ISA refusal, and timeout reconciliation in `tests/approval-controls.test.ts`.

### Phase 4: Integration, reporting and demo
- [x] Run MCP inspector or equivalent client tests, publish setup instructions and sample prompts.
- [x] Add automated tests and update the implementation notes for this milestone.

**Implementation notes (Phase 4):**
- Verified full MCP protocol flows using `@modelcontextprotocol/sdk` `Client` + `InMemoryTransport` connected to `createTrading212McpServer` (`tests/mcp-integration.test.ts`, 23 total tests across 4 suites).
- Built zero-secret offline demo (`scripts/demo.ts`, `npm run demo`), CI workflow (`.github/workflows/ci.yml`), architecture guide (`docs/architecture.md`), operations runbook & sample prompts (`docs/runbook.md`), and `README.md` with measured demo output.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Prompt injection cannot approve an order; approval is outside model control.
- [x] Replayed/expired or mutated proposal is refused.
- [x] Rate limiting and unsupported ISA/Invest operations are surfaced without leaking secrets.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Query positions and preview a demo ETF order; show refusal without approval.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://docs.trading212.com/api
- https://modelcontextprotocol.io/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
