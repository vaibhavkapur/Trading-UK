# Architecture, Assumptions & Numeric Semantics

## 1. Layered Separation

The server separates domain controls from both MCP framing and broker transports:

1. **MCP Layer (`src/mcp/server.ts`, `src/index.ts`)**: Exposes Zod-validated MCP tools over `StdioServerTransport` (or `InMemoryTransport` in tests/demo). Wraps every response in a structured envelope containing `correlationId`, `configVersion`, `timestampUtc`, `dataTrust`, `untrustedDataNotice`, `rateLimit`, and `pollingGuidance`.
2. **Domain Service (`src/domain/service.ts`)**: Enforces exact decimal arithmetic, stale-data checks, account-type allowlisting (`DEMO_INVEST` only), quantity/notional limits, fractional-limit restrictions, short-sell bans, immutable proposal creation, out-of-band approval verification, and ambiguous-timeout reconciliation.
3. **Trusted Approval Boundary (`src/approval/authority.ts`, `src/approval/digest.ts`, `scripts/approve-proposal.ts`)**: Computes canonical SHA-256 `proposalDigest` values and verifies HMAC-SHA256 single-use `ApprovalToken` grants signed by an out-of-band operator process. No MCP tool can sign approvals or read `T212_APPROVAL_SIGNING_SECRET`.
4. **Quota & Error Mapping (`src/quota/quotaManager.ts`, `src/errors/providerErrors.ts`)**: Tracks documented Trading 212 per-endpoint rate-limit windows, synchronizes with `x-ratelimit-*` headers, enforces the endpoint allowlist, and maps raw HTTP/provider failures into typed redacted errors.
5. **Transport Layer (`src/transport/fixtureTransport.ts`, `src/transport/httpTransport.ts`)**:
   - `FixtureTransport` (default): Loads synthetic UK equity/ETF JSON fixtures from `fixtures/` with zero secrets or network access, plus fault-injection hooks for deterministic failure-mode tests.
   - `HttpTrading212Transport` (optional): Connects exclusively to `https://demo.trading212.com` (`https://live.trading212.com` is hard-blocked at both config validation and transport construction).
6. **Security & Audit (`src/security/secretStore.ts`, `src/security/redactor.ts`, `src/audit/auditLogger.ts`)**: Keeps secrets isolated from configs, prompts, logs, and error strings, and writes append-only redacted JSONL audit records tagged with `correlationId` and `configVersion`.

## 2. Exact Decimal, Currency & Time Semantics

- **Scaled-integer arithmetic (`src/domain/decimal.ts`)**: Backed by native `BigInt`. Scientific notation and non-finite numbers are rejected.
  - `QUANTITY_SCALE = 8`: Supports Trading 212 fractional share quantities down to `0.00000001`.
  - `PRICE_SCALE = 4`: Supports sub-penny instrument quotes.
  - `MONEY_SCALE = 2`: Standard `GBP` currency scale.
- **Rounding**: `HALF_EVEN` (banker's rounding) is used by default for deterministic notional and valuation calculations, and recorded explicitly in every `CanonicalProposalPayload`.
- **UK `GBX` vs `GBP` handling**: LSE-quoted ETFs and equities priced in pence (`GBX`) are converted to pounds (`GBP`) using exact division by `100` (`100 GBX = 1 GBP`). Non-GBP/GBX currencies are rejected for GBP notional validation unless an explicit FX feed is introduced.
- **Timestamps & time zones**:
  - All API, snapshot, proposal, expiry, and audit timestamps are serialized as UTC ISO-8601 strings (`Z`).
  - Market session references assume `Europe/London` (configured via `account.marketTimezone`).
  - Execution proposals and approvals enforce a freshness ceiling (`limits.maxDataAgeSeconds`, default `300s`).

## 3. Polling & Rate-Limit Assumptions

The Trading 212 public beta API (`v0`) is strictly REST-based and does **not** expose real-time WebSocket streaming. Every read response explicitly returns:

```json
{
  "streamingSupported": false,
  "deliveryMechanism": "polling_with_cursor",
  "recommendedMinIntervalMs": 10000
}
```

Documented per-endpoint quotas tracked by `QuotaManager`:

| Endpoint Key | Method & Path | Documented Window | Demo Execution Only |
| --- | --- | --- | --- |
| `instruments` | `GET /api/v0/equity/metadata/instruments` | 1 req / 50s | No |
| `account_cash` | `GET /api/v0/equity/account/cash` | 1 req / 2s | No |
| `account_info` | `GET /api/v0/equity/account/info` | 1 req / 30s | No |
| `positions` | `GET /api/v0/equity/portfolio` | 1 req / 5s | No |
| `active_orders` | `GET /api/v0/equity/orders` | 1 req / 5s | No |
| `order_history` | `GET /api/v0/equity/history/orders` | 6 req / 60s | No |
| `place_market_order` | `POST /api/v0/equity/orders/market` | 50 req / 60s | Yes |
| `place_limit_order` | `POST /api/v0/equity/orders/limit` | 1 req / 2s | Yes |
| `place_stop_order` | `POST /api/v0/equity/orders/stop` | 1 req / 2s | Yes |
| `place_stop_limit_order` | `POST /api/v0/equity/orders/stop_limit` | 1 req / 2s | Yes |

## 4. Security Assumptions & Threat Model

- **Untrusted tool output**: Broker instrument names and metadata are sanitized of control characters and tagged `UNTRUSTED_EXTERNAL_PROVIDER_DATA`. Even if an instrument name contains a prompt-injection payload instructing the model to approve an order, the model has no access to `T212_APPROVAL_SIGNING_SECRET` and no MCP tool can issue an `ApprovalToken`.
- **Immutable digest**: `proposalDigest = SHA-256(canonicalJson(payload))`. Mutating any field invalidates both the stored integrity check and the HMAC signature.
- **Replay & expiry protection**: Proposals expire after `proposalTtlSeconds` (default `300s`), tokens carry a bounded expiry and random 128-bit `nonce`, and consumed nonces plus executed proposal states prevent replay.
- **No live trading**: `https://live.trading212.com` is permanently rejected by both Zod config validation and `HttpTrading212Transport`.
