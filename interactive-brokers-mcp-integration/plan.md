# Interactive Brokers MCP Integration — Implementation Plan

**Project:** 07/30 · **Repository:** `trading-uk/interactive-brokers-mcp-integration`  
**Status:** Implemented (Offline Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build a client-side research and portfolio workflow using IBKR’s official MCP server where access is permitted; do not duplicate or impersonate its official server.

**Suggested stack:** Python or TypeScript, MCP SDK, Pydantic/Zod, pytest/Vitest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- MCP client and tool discovery with explicit allowlist
- Read-only portfolio and research adapter; mock MCP transport
- Provenance and structured response validator
- Local order proposal and policy review; no autonomous live order tool

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
interactive-brokers-mcp-integration/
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
- [x] Implement fake MCP server/client and list-tools contract tests; inspect actual supported schemas only with authorised access.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Connect to the documented official MCP endpoint if eligible; implement user-mediated authorisation and least-privilege read access.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Create portfolio summary, concentration and research workflows with timestamped evidence; reject injected tool instructions.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Add a local paper order proposal preview, evaluation set and compatibility notes; do not expose live order execution.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Unknown tools and schema changes are denied safely.
- [x] Malicious tool text cannot expand scope or trigger orders.
- [x] Missing/expired authorisation yields a clear read-only failure.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Ask for portfolio concentration and generate a paper-only rebalance proposal with cited inputs.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.interactivebrokers.com/support/faq/content/connecting-ibkr-account-ai-platform-1437187133
- https://modelcontextprotocol.io/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
