# Architecture & Design Assumptions

## High-level component architecture

```mermaid
flowchart LR
    Client["MCP Client / LLM Host"] <-->|"stdio or InMemoryTransport (JSON-RPC)"| McpServer["MCP Tool Layer\n(src/mcp/server.ts)"]
    Operator["Human / Out-of-Band Approver"] -.->|"HMAC-SHA256 Attestation\n(Never exposed as MCP tool)"| Approval["TrustedApprovalAuthority\n(src/domain/approval.ts)"]

    McpServer --> ProposalSvc["DemoProposalService\n(src/services/proposalService.ts)"]
    McpServer --> BrokerIface["IgBrokerAdapter Interface\n(src/adapters/broker.ts)"]
    McpServer --> Audit["AuditLogger (JSONL)\n(src/observability/audit.ts)"]

    ProposalSvc --> Sizing["Deterministic Sizing\n(BigInt Decimal)"]
    ProposalSvc --> Policy["Risk & Freshness Policy\n(src/domain/policy.ts)"]
    ProposalSvc --> Approval
    ProposalSvc --> BrokerIface
    ProposalSvc --> Audit

    BrokerIface --> Offline["OfflineIgBrokerAdapter\n(fixtures/*.json)"]
    BrokerIface --> DemoRest["IgDemoRestAdapter\n(demo-api.ig.com ONLY)"]
    Stream["OfflineReplayStreamingBridge\n(Lightstreamer-compatible)"] --> Cache["QuoteSnapshotCache\n(UTC Freshness TTL)"]
    Cache --> Offline
    Cache --> DemoRest
```

## Separation of domain logic and transport

1. **Domain core (`src/domain/`)**: Pure TypeScript with zero HTTP, MCP, or filesystem dependencies.
   - `decimal.ts`: Scaled-integer `BigInt` fixed-point arithmetic (scale `1e6`) with explicit rounding modes (`HALF_EVEN` default, `HALF_UP`, `FLOOR`, `CEIL`).
   - `sizing.ts`: Deterministic Spread Bet and CFD sizing (`referenceEntryPrice`, `stopLevel`, `limitLevel`, `riskPerPointGbp`, `maxLossGbp`, `notionalExposureGbp`, `requiredMarginGbp`, `rewardToRiskRatio`).
   - `policy.ts`: Evaluates 13 explicit policy rules (intent, market status, quote presence, quote freshness, deal size bounds & step increment, guaranteed stop allowance, mandatory stop loss & bounds, risk per trade, single-position exposure, portfolio gross exposure, available margin, and margin utilization).
   - `approval.ts`: Cryptographic out-of-band approval verifier bound to a canonical SHA-256 proposal hash with single-use replay protection and model-identity blocking.
   - `clock.ts`: Injectable `Clock` interface (`SystemClock` and `FixedClock`) ensuring deterministic replay and unit tests.
2. **Broker & streaming adapters (`src/adapters/`)**:
   - `OfflineIgBrokerAdapter`: Runs cleanly from local synthetic fixtures (`fixtures/`) with no network or secrets, supporting injectable failure modes (rejected deal confirmation, ambiguous timeout).
   - `IgDemoRestAdapter`: Optional authorised IG Demo REST v1/v2/v3 adapter. Hard-blocks any live IG endpoint (`api.ig.com`) at config validation, adapter construction, and every HTTP call.
   - `QuoteSnapshotCache` + `OfflineReplayStreamingBridge`: Optional streaming quote cache annotating every market snapshot with `FRESH`, `STALE_WARNING`, `STALE`, `FUTURE_SKEW`, or `MISSING` in UTC.
3. **MCP surface (`src/mcp/server.ts`)**:
   - Exposes 7 strictly Zod-validated tools over `@modelcontextprotocol/sdk`.
   - Every tool response wraps output in a metadata envelope containing `correlationId`, `configVersion`, `environment`, `timestampUtc`, and an explicit `untrustedExternalDataNotice`.
   - Approval issuance is intentionally **not** exposed as an MCP tool so a model cannot self-approve.

## Documented numerical, currency, and time assumptions

- **Arithmetic precision**: Internal fixed-point scale is `10^6` (`BigInt`). All monetary display outputs are rounded to 2 decimal places using banker's rounding (`HALF_EVEN`).
- **Currency**: Offline fixtures are denominated in `GBP`. Cross-currency FX conversion for non-GBP CFDs must be added before enabling multi-currency demo accounts.
- **Timestamps & time zones**: All internal timestamps, quote freshness evaluations, proposal TTLs, and audit logs use UTC ISO-8601 strings (`Z`). UK market-hour annotations reference `Europe/London`.
- **Reconciliation-first state transitions**: Position state is never mutated on order submission alone; local demo state updates only after `/confirms/{dealReference}` returns `dealStatus === "ACCEPTED"`.
