# Implementation Notes

## Phase 1: Foundation and contracts
- Scaffolded ESM TypeScript (`NodeNext`, strict mode) package with `@modelcontextprotocol/sdk`, `zod`, and `vitest`.
- Created strict Zod config schema (`src/config/loader.ts`) that rejects unknown keys, live IG hosts (`api.ig.com`, `live-api.ig.com`), non-HTTPS `demo-api.ig.com` URLs, and live credential env var names.
- Built synthetic UK/IG offline fixtures (`fixtures/markets.json`, `fixtures/positions.json`, `fixtures/sentiment.json`, `fixtures/adversarial.json`) covering Spread Bet & CFD EPICs, a `CLOSED` LSE equity market, a `95s STALE` Gold market, and a sentiment-unavailable market.
- Implemented read-only MCP tools (`search_markets`, `get_market`, `get_positions`, `get_sentiment`) and exact BigInt fixed-point `Decimal` arithmetic (`src/domain/decimal.ts`).

## Phase 2: Core implementation
- Implemented `IgDemoRestAdapter` (`src/adapters/igDemoRestAdapter.ts`) supporting IG Demo REST v2 session login (`CST` and `X-SECURITY-TOKEN` caching), v1 search & client sentiment, v3 EPIC details, v1/v2 accounts & positions, v2 OTC demo positions, and v1 `/confirms/{dealReference}`.
- Added client-side RPM rate limiting, request timeouts via `AbortController`, and automatic token/password redaction in error messages.
- Implemented `QuoteSnapshotCache` (`src/adapters/snapshotCache.ts`) and `OfflineReplayStreamingBridge` (`src/adapters/lightstreamerBridge.ts`) as a Lightstreamer-compatible streaming snapshot layer that annotates every quote with UTC age and freshness status (`FRESH`, `STALE_WARNING`, `STALE`, `FUTURE_SKEW`, `MISSING`).

## Phase 3: Reliability and domain controls
- Built deterministic CFD and Spread Bet sizing (`src/domain/sizing.ts`) using `BigInt` `Decimal` (`HALF_EVEN`).
- Implemented 13-rule `evaluateProposalPolicy` (`src/domain/policy.ts`) enforcing demo-only intent, tradeable status, quote freshness, size bounds & step increments, mandatory stops (with distinct normal vs guaranteed stop distances), single-trade risk cap, single-position notional cap, gross portfolio exposure cap, available margin, and margin utilization cap.
- Built `TrustedApprovalAuthority` (`src/domain/approval.ts`) with out-of-band HMAC-SHA256 attestations bound to canonical proposal hashes, explicit model-approver identity blocking, expiry checks, and single-use replay prevention.
- Implemented `DemoProposalService` (`src/services/proposalService.ts`) with TOCTOU pre-flight re-validation before submission, mandatory `/confirms/{dealReference}` confirmation before state mutation, and reconciliation locks blocking blind retries after ambiguous transport timeouts.

## Phase 4: Integration, reporting and demo
- Implemented structured JSONL `AuditLogger` (`src/observability/audit.ts`) recording correlation IDs, `configVersion`, redacted inputs, and outcomes.
- Hardened external text sanitization (`src/security/sanitize.ts`) and tested adversarial scenarios `ADV-01` through `ADV-05` end-to-end over real MCP `InMemoryTransport`.
- Built single-command offline portfolio walkthrough (`scripts/demo.ts`), CI workflow (`.github/workflows/ci.yml`), runbook, error/capability catalog, and `README.md`.
