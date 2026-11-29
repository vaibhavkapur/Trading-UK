# Saxo MCP Server — Implementation Notes

## Phase 1: Foundation and Contracts
- Built exact scaled-integer `Decimal` value object (`src/domain/decimal.ts`) backed by `BigInt` with `HALF_EVEN`, `HALF_UP`, `FLOOR`, and `CEIL` rounding, GBP conversion, and exact tick/lot divisibility checks (`isMultipleOf`).
- Defined Saxo multi-asset schemas and `UIC`/`AssetType` validation (`src/domain/types.ts`, `src/domain/identity.ts`) that deterministically reject any valid `UIC` paired with the wrong `AssetType` (`UIC_ASSET_TYPE_MISMATCH`).
- Created offline synthetic UK multi-asset fixtures (`fixtures/instruments.json`, `fixtures/accounts.json`, `fixtures/positions.json`, `fixtures/quotes.json`) covering `Stock`, `Etf`, `FxSpot`, `Bond`, `CfdOnIndex`, and `StockOption`, including explicitly unavailable and stale quote cases.
- Implemented recursive secret redaction (`src/security/redaction.ts`) and correlation-ID audit logging (`src/observability/audit.ts`).
- Automated tests: `tests/unit/decimal-and-identity.test.ts` (9 tests).

## Phase 2: Core Implementation (SIM OAuth, Network Policy & Adapters)
- Implemented `NetworkPolicy` (`src/security/networkPolicy.ts`) enforcing strict HTTPS allowlisting for `gateway.saxobank.com/sim/openapi/*` and `sim.logonvalidation.net/*`, unconditionally blocking live endpoints (`/openapi/*`, `live.logonvalidation.net`, `streaming.saxobank.com`).
- Implemented `SimOAuthClient` (`src/auth/simOAuth.ts`) supporting PKCE S256 authorization requests, code exchange, automatic refresh within configurable skew window, SIM token-to-host binding, and full JSON/log redaction.
- Separated domain from transport via `SaxoBrokerPort` (`src/adapters/brokerPort.ts`) with both `FixtureSaxoAdapter` (`src/adapters/fixtureAdapter.ts`) and optional `SaxoSimHttpAdapter` (`src/adapters/simHttpAdapter.ts`).
- Explicitly indicated missing SIM quote feeds (`status: "UNAVAILABLE"`, `NO_SIM_FEED` / `MISSING_ENTITLEMENT`) and missing SIM reporting endpoints (`historicalPerformanceReporting: "UNAVAILABLE_IN_SIM"`, `taxStatementsAndCorporateActions: "UNAVAILABLE_IN_SIM"`).
- Automated tests: `tests/unit/network-oauth-security.test.ts` (9 tests) and HTTP adapter tests in `tests/integration/sim-http-and-replay.test.ts`.

## Phase 3: Reliability and Domain Controls
- Implemented `CapabilityPolicyEngine` (`src/domain/policy.ts`) enforcing per-account and per-asset allowlists, operation permissions, order-type and currency restrictions, per-asset overrides (e.g., disabled Bond execution, lower CFD notional cap), max open positions, max quantities, and max GBP notional limits.
- Built expiring `ProposalStore` (`src/domain/proposals.ts`) with deterministic clock-driven TTL expiration and canonical SHA-256 `payloadHash`.
- Built out-of-band `TrustedApprovalBridge` (`src/security/approvalBridge.ts`) using HMAC-SHA256 verification and constant-time comparison; no approval tool is registered on the MCP server, preventing model self-approval.
- Implemented `SaxoMcpService` (`src/services/saxoService.ts`) enforcing stale-data checks (`QUOTE_STALE`), rejecting unavailable quotes on market orders, re-verifying capability and freshness at submission, providing idempotent replay protection, and gating ambiguous broker timeouts behind `reconcile_proposal`.
- Automated tests: `tests/unit/proposals-approval-policy.test.ts` (4 tests), `tests/integration/mcp-protocol.test.ts` (5 tests), and replay tests in `tests/integration/sim-http-and-replay.test.ts` (2 replay tests).

## Phase 4: Integration, Reporting and Demo
- Wired 10 Zod-validated MCP tools in `src/mcp/server.ts`, stdio entry point in `src/index.ts`, and composition root in `src/runtime.ts`.
- Published generated tool schema manifest (`docs/tool-manifest.json` via `npm run manifest`).
- Published architecture documentation (`docs/architecture.md`), token expiry & reconnect runbook (`docs/runbook.md`), sample transcripts (`docs/sample-transcript.md`), CI workflow (`.github/workflows/ci.yml`), and end-to-end offline portfolio demo (`scripts/demo.ts` via `npm run demo`).
- Measured local verification (Node `v20.20.2`, `darwin/arm64`, offline fixture mode, zero network calls):
  - `npm test`: 5 test files, 32/32 tests passing (~318 ms).
  - `npm run demo`: 15 audited MCP operations completed in ~16 ms.
