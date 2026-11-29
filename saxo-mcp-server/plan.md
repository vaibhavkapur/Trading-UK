# Saxo MCP Server — Implementation Plan

**Project:** 10/30 · **Repository:** `trading-uk/saxo-mcp-server`  
**Status:** Planned · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Expose an unofficial MCP interface for Saxo SIM multi-asset research, portfolio information and optional controlled demo execution.

**Suggested stack:** TypeScript, MCP SDK, Zod, OAuth client, Vitest.

**Dependencies:** Project 4 client optional.

## 2. Scope and architecture

- Tools: search_instruments, get_account, get_positions, get_quote where permitted
- UIC/AssetType schema and SIM OAuth adapter
- Capability and permission policy per account/asset
- Expiring proposal store and trusted approval bridge

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
saxo-mcp-server/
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
- [x] Build read-only mock MCP server and test instrument identity validation.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Implement SIM OAuth and reference/account endpoints; indicate missing SIM quote or reporting support.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Add order proposal with explicit account, instrument and quantity; enable demo submission only after human approval and capability checks.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Publish tool schema manifest, sample transcripts and token expiry/reconnect runbook.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] UIC with wrong AssetType rejected.
- [x] SIM token cannot be used against a live endpoint; network policy blocks live host.
- [x] Missing market data marked unavailable, not fabricated.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Find two asset classes in fixtures, compare account holdings and preview a SIM order.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://developer.saxobank.com/openapi/learn/environments
- https://modelcontextprotocol.io/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
