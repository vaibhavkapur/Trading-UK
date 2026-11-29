# IG MCP Server — Implementation Plan

**Project:** 09/30 · **Repository:** `trading-uk/ig-mcp-server`  
**Status:** Implemented (Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Create an unofficial read-mostly MCP adapter for IG market research and controlled demo derivatives workflows.

**Suggested stack:** TypeScript, MCP SDK, Zod, Lightstreamer bridge optional, Vitest.

**Dependencies:** Project 3 client optional.

## 2. Scope and architecture

- Tools: search_markets, get_market, get_positions, get_sentiment (where available)
- Session and EPIC metadata adapter
- Demo proposal and confirmation service; no live credentials accepted
- Quote freshness, size, stop distance and exposure policy

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
ig-mcp-server/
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
- [x] Build mock tool schemas and read-only market/account operations.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Connect to IG demo REST; optionally integrate streaming snapshot cache and annotate quote timestamps.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Implement a structured proposal with deterministic CFD/spread-bet sizing and trusted approval; confirm deal references before updating state.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Add adversarial prompts, logging, client walkthrough and error/capability documentation.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Closed markets and stale quotes reject proposals.
- [x] Incorrect stop distance and size are blocked before demo order.
- [x] Rejected deal confirmation produces no fill or misleading success.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Ask for a market summary and review a hypothetical demo position with risk controls.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://labs.ig.com/
- https://labs.ig.com/rest-trading-api-guide.html
- https://modelcontextprotocol.io/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
