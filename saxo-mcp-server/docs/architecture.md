# Saxo MCP Server — Architecture & Design Assumptions

## 1. Layered Architecture

Domain logic is isolated from both the MCP transport (`StdioServerTransport` / `InMemoryTransport`) and broker transports (`FixtureSaxoAdapter` / `SaxoSimHttpAdapter`).

```mermaid
flowchart LR
    Client["MCP Client / Agent"] <-->|JSON-RPC over stdio or InMemory| McpServer["src/mcp/server.ts\n10 Zod-validated MCP Tools"]
    McpServer --> Service["src/services/saxoService.ts\nSaxoMcpService"]

    subgraph Domain["Domain & Security Core"]
        Decimal["Decimal (BigInt scaled-int)\nHALF_EVEN / tick & lot checks"]
        Identity["UIC / AssetType Validator"]
        Policy["CapabilityPolicyEngine\nPer-account & per-asset limits"]
        Proposals["ProposalStore\nTTL + SHA-256 payload hash"]
        Audit["AuditLogger + Redaction\nCorrelation IDs & configVersion"]
    end

    Service --> Domain
    Service --> Bridge["TrustedApprovalBridge\nHMAC-SHA256 verifier"]
    Human["Human Operator\n(Out-of-Band CLI / UI)"] -->|Signed ApprovalReceipt| Bridge

    Service --> Port["SaxoBrokerPort Interface"]
    Port --> Fixture["FixtureSaxoAdapter\n(Default offline JSON fixtures)"]
    Port --> SimHttp["SaxoSimHttpAdapter\n(Optional SIM REST)"]

    SimHttp --> NetPol["NetworkPolicy\nAllow: /sim/openapi & sim.logonvalidation.net\nBlock: /openapi & live.logonvalidation.net"]
    SimHttp --> OAuth["SimOAuthClient\nPKCE + refresh + SIM token binding"]
    NetPol -.->|HTTPS SIM only| SaxoSim["Saxo OpenAPI SIM"]
```

## 2. Security & Trust Boundaries

1. **No model-controlled approval**: The MCP server intentionally exposes zero approval tools (`approve_proposal` does not exist). `submit_approved_order` requires an `ApprovalReceipt` signed out-of-band by `TrustedApprovalBridge` using HMAC-SHA256 over `(SIM | proposalId | payloadHash | approverId | approvedAtUtc | expiresAtUtc)`. Approver IDs prefixed with `model:`, `llm:`, `agent:`, `assistant:`, or `mcp:` are rejected.
2. **SIM-only network boundary (defense in depth)**:
   - `NetworkPolicy` allows only `https://gateway.saxobank.com/sim/openapi/*` and `https://sim.logonvalidation.net/*`.
   - Live Saxo paths (`https://gateway.saxobank.com/openapi/*`), live OAuth (`https://live.logonvalidation.net/*`), non-HTTPS URLs, and arbitrary hosts throw `LiveEndpointBlockedError`.
   - `SimOAuthClient.getAuthHeaderForUrl` enforces both `token.environment === 'SIM'` and `NetworkPolicy.assertSimApiUrl(targetUrl)` before returning any `Bearer` header.
3. **Secret hygiene & untrusted input**:
   - Credentials are never stored in prompts, fixtures, configs, or Git. `configs/sim-oauth.example.json` references environment variable names only.
   - `src/security/redaction.ts` recursively scrubs tokens, secrets, Bearer headers, JWTs, and HMAC signatures before audit logging or MCP responses.
   - External broker/fixture descriptions pass through `sanitizeUntrustedText` to strip control characters, and every response carries a `dataTrustWarning`.

## 3. Numerical, Currency & Timestamp Semantics

- **Exact decimal arithmetic (`src/domain/decimal.ts`)**: All prices, quantities, cash balances, notionals, P&L figures, tick-size checks, and lot-size checks use `BigInt` scaled integers (`Decimal`) rather than IEEE-754 floats.
- **Rounding**: Currency valuation and GBP conversion use banker's rounding (`HALF_EVEN`) at 2 decimal places (`currencyScale: 2`), with `HALF_UP`, `FLOOR`, and `CEIL` also implemented and unit-tested.
- **FX conversion**: Multi-currency exposure aggregation converts instrument notionals to reporting currency `GBP` using configured exact decimal rates (`fxRatesToGbp`).
- **Timestamps & time zones**:
  - All API, quote, proposal, approval, and audit timestamps are stored and serialized in **UTC ISO-8601** (`Z` suffix).
  - Instrument metadata explicitly records `marketSessionTz` (e.g., `Europe/London` for LSE equities/ETFs/Gilts, `UTC` for FX Spot) so callers know local venue session semantics without ambiguity.
- **Missing market data**: When SIM has no feed (`NO_SIM_FEED`) or lacks entitlement (`MISSING_ENTITLEMENT`), `get_quote` returns `status: "UNAVAILABLE"` and `get_positions` emits `null` for `markPrice`, `marketValueGbp`, and `unrealizedPnlGbp` while counting valued vs unvalued positions separately. Prices are never fabricated.

## 4. Reliability & Ambiguous-Retry Reconciliation

Every order proposal carries an `externalReference` and deterministic TTL (`expiresAtUtc`). If `placeDemoOrder` encounters an ambiguous network error or gateway timeout:
1. The proposal transitions to `RECONCILIATION_REQUIRED`.
2. Any blind retry of `submit_approved_order` is blocked with `RECONCILIATION_REQUIRED`.
3. Calling `reconcile_proposal` queries the SIM broker by `externalReference`:
   - If the order exists on Saxo SIM, the proposal resolves to `SUBMITTED` with the recovered `brokerOrderId`, preventing duplicate placement.
   - If the order does not exist and TTL has not expired, the proposal returns to `PENDING_APPROVAL` for controlled resubmission (re-verifying human approval, capabilities, and fresh quotes).
