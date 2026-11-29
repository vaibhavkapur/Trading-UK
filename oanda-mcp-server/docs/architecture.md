# OANDA MCP Server — Architecture

## Design Principles

1. **Domain / Transport Separation**: Exact FX arithmetic, cross-currency exposure reconciliation, risk controls, proposal hashing, and gap detection live exclusively under `src/domain/` with zero dependency on HTTP or MCP transports.
2. **Practice-Only Enforcement**: Live OANDA endpoints (`api-fxtrade.oanda.com`, `stream-fxtrade.oanda.com`) are hard-blocked in `src/domain/security.ts` (`assertPracticeUrl`), config validation (`src/config.ts`), and `OandaPracticeHttpTransport`.
3. **No Model-Controlled Approval**: Out-of-band human approval (`HumanApprovalAuthority`) uses an HMAC-SHA256 signing key kept outside MCP tool surfaces and prompts. No MCP tool exists to sign or issue approvals.
4. **Untrusted Output Boundary**: All broker and fixture text fields (`displayName`, `alias`, `comment`) are sanitized via `sanitizeUntrustedText` and wrapped in an explicit `UNTRUSTED_BROKER_OR_FIXTURE_DATA` envelope before being returned to an MCP client.
5. **Reconciliation Before Retry**: Transaction-stream gaps trigger an automatic full account + transaction snapshot refresh, and ambiguous order submissions record `SUBMITTED_AMBIGUOUS` and query the transaction ledger by `clientOrderId` rather than blindly retrying.

## Component Diagram

```mermaid
flowchart TD
    Client["MCP Client / LLM Host"] -->|JSON-RPC over stdio| MCP["MCP Server (src/mcp/server.ts)"]
    MCP -->|Zod validation| Schemas["Tool Schemas (src/mcp/schemas.ts)"]
    MCP --> App["OandaMcpApplication"]

    subgraph Domain["Domain Layer (src/domain/)"]
        Dec["Decimal (BigInt scaled-int)"]
        Calc["FX Risk & Precision Calculator"]
        Exp["Cross-Currency Exposure & NAV Engine"]
        Cache["QuoteCache (Staleness Guard)"]
        Hours["FX Market Hours (UTC)"]
        Rec["ReconciliationService (Gap & Idempotency)"]
        Prop["PracticeProposalService"]
        Sec["Security (PracticeHost, TokenAdapter, Sanitizer, HumanApproval)"]
        Audit["AuditLogger (Correlation IDs + Redaction)"]
    end

    Human["Human Operator (Out-of-Band CLI / Signer)"] -.->|Signed HUMAN_OPERATOR Proof| Prop

    App --> Calc
    App --> Exp
    App --> Cache
    App --> Hours
    App --> Rec
    App --> Prop
    App --> Sec
    App --> Audit

    subgraph Transports["Transport Layer (src/transport/)"]
        Iface["BrokerTransport Interface"]
        Fix["FixtureTransport (Default Offline)"]
        Http["OandaPracticeHttpTransport (Optional Practice REST + NDJSON Stream)"]
    end

    App --> Iface
    Rec --> Iface
    Prop --> Iface
    Iface --> Fix
    Iface --> Http
    Http -->|HTTPS Allowlist Only| PracticeAPI["api-fxpractice.oanda.com / stream-fxpractice.oanda.com"]
```

## Practice Proposal & Approval State Machine

```mermaid
stateDiagram-v2
    [*] --> PENDING_HUMAN_APPROVAL: create_practice_proposal (precision, freshness, market-open, risk caps pass)
    PENDING_HUMAN_APPROVAL --> EXPIRED: Clock passes expiresAt
    PENDING_HUMAN_APPROVAL --> FILLED: submit_practice_proposal + valid HUMAN_OPERATOR proof + broker fill + reconcile
    PENDING_HUMAN_APPROVAL --> SUBMITTED_AMBIGUOUS: Upstream timeout / transport error
    SUBMITTED_AMBIGUOUS --> FILLED: Reconciliation finds clientOrderId in ledger (no blind retry)
    SUBMITTED_AMBIGUOUS --> SUBMITTED_AMBIGUOUS: Blind retry blocked (AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION)
```
