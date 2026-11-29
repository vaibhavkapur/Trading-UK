# Saxo SIM MCP Server — Operations, Token Expiry & Reconnect Runbook

## 1. Scope

This runbook covers operating `saxo-mcp-server` in default **offline-fixture** mode and optional authorized **SIM HTTP** (`sim-http`) mode. Live Saxo endpoints are unconditionally blocked by `NetworkPolicy` and must never be enabled in this prototype.

## 2. Token Lifecycle & Expiry Recovery (SIM OAuth 2.0 + PKCE)

Saxo SIM OAuth access tokens are short-lived (typically ~20 minutes) and refresh tokens are also time-bounded (typically ~60 minutes).

### Inspect current auth state safely
Call the MCP tool `get_capabilities` to inspect `auth` without exposing raw tokens:
- `state: "AUTHENTICATED"` — token valid beyond skew buffer (`tokenExpirySkewSeconds`, default 60s).
- `state: "EXPIRING_SOON"` — within skew buffer; next request triggers automatic refresh.
- `state: "EXPIRED"` — access token expired.
- `state: "UNAUTHENTICATED"` — no SIM token loaded.

### Scenario A: Access token expires (`HTTP 401` or `EXPIRING_SOON`) while refresh token is valid
1. `SimOAuthClient.getAuthHeaderForUrl` automatically calls `refreshAccessToken()` against `https://sim.logonvalidation.net/token` when inside the skew window.
2. If Saxo SIM still responds `HTTP 401` (e.g., clock drift or early server revocation), `SaxoSimHttpAdapter` performs **one** automatic refresh and retries the request.
3. Verify recovery via `get_capabilities` (`state: "AUTHENTICATED"`, updated `expiresAtUtc`).

### Scenario B: Refresh token expired or revoked (`OAUTH_REFRESH_FAILED` / `OAUTH_REFRESH_TOKEN_EXPIRED` / persistent `401`)
1. Generate a fresh SIM PKCE authorization request via `SimOAuthClient.createAuthorizationRequest(['openapi'])`. Confirm the URL targets `https://sim.logonvalidation.net/authorize` (never `live.logonvalidation.net`).
2. Complete interactive login in your Saxo Developer SIM account and capture the authorization `code` from the redirect callback.
3. Exchange `code` + `codeVerifier` via `SimOAuthClient.exchangeAuthorizationCode(code, codeVerifier)`, or export refreshed SIM credentials to your local process environment (`SAXO_SIM_ACCESS_TOKEN`, `SAXO_SIM_REFRESH_TOKEN`) outside Git, prompts, and logs, then restart the MCP server.
4. Confirm `get_capabilities` reports `state: "AUTHENTICATED"` and `environment: "SIM"`.

## 3. Handling Missing SIM Market Data or Reporting Endpoints

Saxo SIM accounts frequently omit real-time Level-1 exchange feeds and do not provide production historical performance or tax statement reporting:
- **`get_quote` returns `status: "UNAVAILABLE"` (`NO_SIM_FEED` or `MISSING_ENTITLEMENT`)**:
  - Expected behavior for unentitled LSE equities (e.g. `SHEL:xlon` in fixtures) and fixed-income Gilts (`UKT425_32`).
  - Do **not** substitute synthetic prices. `propose_order` will reject `Market` orders when quotes are unavailable.
- **`propose_order` returns `QUOTE_STALE`**:
  - Quote age exceeds `proposalPolicy.maxQuoteAgeSeconds` (default `120s` offline, `60s` SIM HTTP).
  - Re-fetch quote and confirm venue session is open before re-proposing.
- **Missing SIM reporting endpoints**:
  - `get_account` and `get_capabilities` explicitly flag `historicalPerformanceReporting: "UNAVAILABLE_IN_SIM"` and `taxStatementsAndCorporateActions: "UNAVAILABLE_IN_SIM"`.

## 4. Ambiguous Order Timeout & Reconciliation Procedure

If `submit_approved_order` fails with `AMBIGUOUS_BROKER_RESPONSE`:
1. **Do not blindly retry.** The proposal is locked in `RECONCILIATION_REQUIRED` and `submit_approved_order` will refuse retries.
2. Invoke `reconcile_proposal` with `{ "proposalId": "<id>" }`.
3. Inspect `reconciliationOutcome`:
   - `ORDER_CONFIRMED_ON_BROKER`: Saxo SIM already accepted the order under `externalReference`. The proposal transitions to `SUBMITTED` with the recovered `brokerOrderId`. No duplicate order is placed.
   - `ORDER_NOT_FOUND_SAFE_TO_RESUBMIT`: Confirmed absent on Saxo SIM and still within TTL. Re-verify quote freshness and submit with the valid human `approvalReceipt`.
   - `PROPOSAL_EXPIRED`: Proposal TTL elapsed. Create a fresh `propose_order` and obtain a new out-of-band human approval.

## 5. Live Endpoint Block (`LIVE_ENDPOINT_BLOCKED`)

If a misconfigured URL targets `https://gateway.saxobank.com/openapi/...` (missing `/sim/`) or `https://live.logonvalidation.net/...`:
- Startup config loading (`loadConfigFromFile`), `SaxoSimHttpAdapter`, `SimOAuthClient`, and `NetworkPolicy` immediately throw `LIVE_ENDPOINT_BLOCKED`.
- Fix `simBaseUrl` to `https://gateway.saxobank.com/sim/openapi` and OAuth URLs to `https://sim.logonvalidation.net/*`.
