# OANDA MCP Server — Implementation Plan

**Project:** 11/30 · **Repository:** `trading-uk/oanda-mcp-server`  
**Status:** Implemented (Offline Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Create an unofficial MCP adapter for FX analytics and a practice-only trading proposal workflow.

**Suggested stack:** TypeScript, MCP SDK, Zod, Vitest, REST/HTTP streaming client.

**Dependencies:** Project 5 client optional.

## 2. Scope and architecture

- Tools: list_instruments, get_prices, get_exposure, get_transactions
- Practice-only token adapter and quote cache
- Pip, unit and account-currency risk calculator
- Proposal approval and transaction reconciliation service

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
oanda-mcp-server/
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
- [x] Implement tool schemas, fixture transport and practice-host enforcement.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Implement price snapshots and account transactions; add instrument precision and FX conversion validation.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Add structured practice proposal with exposure and margin checks, expiring approval and reconciliation after submission.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Build prompt-injection tests, market closure scenarios and a reproducible demonstration.
- [x] Add automated tests and update the implementation notes for this milestone.

#### Implementation notes
- **Phase 1**: Implemented strict Zod schemas (`src/mcp/schemas.ts`), config validation (`src/config.ts`), `assertPracticeUrl` + `PracticeTokenAdapter` + secret redaction (`src/domain/security.ts`), deterministic `FixtureTransport` (`src/transport/fixture-transport.ts`), and practice-only REST + NDJSON streaming `OandaPracticeHttpTransport` (`src/transport/oanda-practice-http.ts`). Verified in `tests/phase1-foundation.test.ts`.
- **Phase 2**: Implemented `BigInt`-backed `Decimal` arithmetic (`src/domain/decimal.ts`), `QuoteCache` (`src/domain/quote-cache.ts`), unit sign/precision validation and FX conversion/risk calculator (`src/domain/fx-calculator.ts`), and cross-currency GBP exposure reconciliation (`src/domain/exposure.ts`). Verified in `tests/phase2-core.test.ts`.
- **Phase 3**: Implemented `PracticeProposalService` (`src/domain/proposals.ts`), out-of-band `HumanApprovalAuthority` (`src/domain/security.ts`), and `ReconciliationService` (`src/domain/reconciliation.ts`) with stream-gap snapshot refresh and ambiguous-submit reconciliation preventing blind retries. Verified in `tests/phase3-reliability.test.ts`.
- **Phase 4**: Wired `McpServer` (`src/mcp/server.ts`) and stdio entrypoint (`src/index.ts`) with untrusted-output framing, prompt-injection sanitization, UTC weekend/halted market closure checks (`src/domain/market-hours.ts`), correlation-ID audit trail (`src/domain/audit.ts`), offline demo (`scripts/demo.ts`), CI workflow (`.github/workflows/ci.yml`), and documentation (`README.md`, `docs/`). Verified in `tests/phase4-integration.test.ts`.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Incorrect unit sign or precision rejected.
- [x] Exposure calculation reconciles cross-currency positions.
- [x] Transaction-stream gap triggers snapshot refresh; no blind submit retry.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Explain current simulated GBP exposure and preview a practice order under a small configured cap.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://developer.oanda.com/rest-live-v20/development-guide/
- https://modelcontextprotocol.io/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
