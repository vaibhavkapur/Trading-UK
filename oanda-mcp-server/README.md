# OANDA MCP Server

Unofficial Model Context Protocol (MCP) adapter for FX analytics and a **practice-only** trading proposal workflow, running offline from synthetic local fixtures with zero credentials or external account required.

> **Disclaimer:** This repository is a reproducible engineering prototype and unofficial MCP integration. It is **not** a production trading service, is not affiliated with OANDA, and never enables live brokerage endpoints.

## Key Capabilities

- **MCP Tools (Read & Analytics)**: `list_instruments`, `get_prices`, `get_exposure`, `get_transactions`, `calculate_risk`, `reconcile_account`.
- **MCP Tools (Practice-Only Proposal Workflow)**: `create_practice_proposal`, `submit_practice_proposal`.
- **Practice-Only Host Enforcement**: Strictly allows only `https://api-fxpractice.oanda.com` and `https://stream-fxpractice.oanda.com`. Live hosts (`api-fxtrade.oanda.com`, `stream-fxtrade.oanda.com`), HTTP, custom ports, embedded credentials, and spoofed hostnames are hard-rejected.
- **Exact Scaled-Integer Decimal Math**: `BigInt`-backed `Decimal` engine (`src/domain/decimal.ts`) with explicit rounding policies (`HALF_EVEN` for valuation/P&L, `CEIL` for margin/risk, `HALF_UP` for pip distances).
- **Instrument Precision & Unit Sign Validation**: Rejects wrong unit sign (`BUY` requires `> 0`, `SELL` requires `< 0`), zero size, excess fractional digits beyond `tradeUnitsPrecision` or `displayPrecision`, and out-of-bounds quantities.
- **Cross-Currency Exposure Reconciliation**: Decomposes multi-pair FX positions (`GBP_USD`, `EUR_GBP`, `EUR_USD`, `USD_JPY`, etc.) into per-currency net exposures, converts to `GBP` (identity, direct, inverse, USD triangulation), and reconciles against NAV and margin.
- **No Model-Controlled Approval**: Submitting a practice proposal requires a signed, expiring out-of-band `HUMAN_OPERATOR` HMAC proof. No MCP tool can sign or issue approvals.
- **Stream-Gap Refresh & Ambiguous Retry Protection**: Non-contiguous transaction IDs automatically trigger a full account/transaction snapshot refresh; ambiguous order submission failures check the transaction ledger by `clientOrderId` and forbid blind retries.
- **Prompt-Injection Defense & Secret Redaction**: Sanitizes untrusted broker text fields, flags injection indicators, wraps tool responses with an explicit untrusted-data notice, and scrubs tokens from logs and errors.

## Architecture

```mermaid
flowchart LR
    Host["MCP Host / Client"] <-->|stdio JSON-RPC| Server["McpServer (src/mcp/server.ts)"]
    Server --> App["OandaMcpApplication"]
    App --> Domain["Domain Engine (src/domain/*)\nDecimal · FX Risk · Exposure · QuoteCache\nMarketHours · Reconciliation · Proposals · Security"]
    Operator["Human Operator\n(Out-of-Band Signer)"] -.->|Signed Expiring Proof| Domain
    Domain --> Transport["BrokerTransport"]
    Transport --> Fixture["FixtureTransport\n(Default Offline JSON Fixtures)"]
    Transport --> PracticeHTTP["OandaPracticeHttpTransport\n(Optional Practice REST + NDJSON Stream)"]
    PracticeHTTP -->|HTTPS Allowlist Only| OANDA["api-fxpractice.oanda.com\nstream-fxpractice.oanda.com"]
```

Detailed design notes live in [docs/architecture.md](docs/architecture.md), [docs/assumptions.md](docs/assumptions.md), and [docs/runbook.md](docs/runbook.md).

## Quick Start

Requirements: Node.js `>= 20.0.0` and npm.

```bash
cd oanda-mcp-server
npm install
```

### Run Tests (Unit, Integration, Security & Replay)

```bash
npm test
```

### Run Offline Portfolio Demo (No Secrets or Account Required)

```bash
npm run demo
```

### Typecheck, Build & Start Stdio MCP Server

```bash
npm run typecheck
npm run build
npm start
```

## Example Output (`npm run demo`)

Captured on macOS (Node v20.20.2) running offline against `configs/practice.example.json` and `fixtures/`:

```text
OANDA MCP Server — Offline Practice Demo (Zero Secrets / Zero External Network)
Mode: fixture | Environment: practice | Account: 101-004-0000000-001 (GBP) | Config v1.0.0
Configured Order Cap: £5000.00 | Max Gross Exposure: £50000.00 | Max Margin Util: 35.00%

=== 1. Simulated Cross-Currency GBP Exposure & Reconciliation ===
Correlation ID: exp-fba342b9-1ef
Balance: £25000.00 | Unrealized P&L: £72.19 | NAV: £25072.19
Gross Position Notional: £23993.17 | Margin Used: £798.99 (3.19%) | Reconciled: true (residual £0.0000)

Net Currency Exposures (reconciled to GBP):
  - GBP | Net:     16679.20 GBP | GBP Eq: £  16679.20 | Pairs: EUR_GBP, GBP_USD
  - EUR | Net:     -3000.00 EUR | GBP Eq: £  -2504.70 | Pairs: EUR_GBP, EUR_USD
  - JPY | Net:   -605640.00 JPY | GBP Eq: £  -3139.41 | Pairs: USD_JPY
  - USD | Net:    -14059.50 USD | GBP Eq: £ -11034.85 | Pairs: EUR_USD, GBP_USD, USD_JPY

=== 2. Practice Order Preview Under Configured Cap (£5,000) ===
[Expected Cap Rejection] RISK_LIMIT_EXCEEDED: Practice proposal rejected by pre-trade risk controls: single_order_notional_cap (7500.00 GBP > 5000.00 GBP)
Created Proposal: prop-16ad2584-530 (Client Order ID: prac-c871061e-d77)
Order: BUY 2500 GBP_USD @ 1.27420 | Stop: 1.26920 | Target: 1.28420
Notional: £2500.00 | Margin Req: £83.25 | Stop Risk: £9.82 (50.0 pips, 0.04% NAV)
Exposure Impact: £23993.17 -> £26493.17 | Margin Util: 3.19% -> 3.52%
Expires At (UTC): 2026-11-26T10:32:00.000Z | Hash: 890668d8bbd998ba...

=== 3. Out-of-Band Human Approval & Ambiguous Timeout Recovery ===
[Expected Guard] MODEL_APPROVAL_FORBIDDEN: Out-of-band human approval proof is required before submission; model-controlled approval is disabled
Submission Outcome: RECONCILED_ALREADY_FILLED | Tx ID: 1006 | Fill: 1.27420 | Transport Submit Calls: 1 (no blind retry)
Post-Trade Gross Exposure: £26493.17 | Margin Util: 3.52% | Reconciled: true

=== 4. Failure & Recovery Scenario: Transaction-Stream Gap Refresh ===
Gap Detected: true | Missing IDs: [1008, 1009] | Snapshot Refreshed: true
Recovered Sequence: [1007:DAILY_FINANCING, 1008:MARKET_ORDER, 1009:ORDER_CLIENT_EXTENSIONS_MODIFY, 1010:ORDER_FILL] | Latest Tx ID: 1010
Audit Trail Recorded Events: 10
```

## Failure & Recovery Scenarios Tested

| Scenario | Test Coverage | Observed Behavior |
| --- | --- | --- |
| Live endpoint / spoofed host | `tests/phase1-foundation.test.ts` | Rejected with `LIVE_ENDPOINT_FORBIDDEN` or `PRACTICE_HOST_VIOLATION` |
| Wrong unit sign / fractional precision | `tests/phase2-core.test.ts` | Rejected with `INVALID_UNIT_SIGN` / `INVALID_UNIT_PRECISION` |
| Oversized order / margin cap breach | `tests/phase3-reliability.test.ts` | Rejected with `RISK_LIMIT_EXCEEDED` and full check breakdown |
| Model self-approval / expired approval | `tests/phase3-reliability.test.ts` | Rejected with `MODEL_APPROVAL_FORBIDDEN` / `APPROVAL_EXPIRED` |
| Upstream timeout on submit | `tests/phase3-reliability.test.ts` | Reconciles `clientOrderId` first; blocks blind retries (`AMBIGUOUS_SUBMISSION_REQUIRES_RECONCILIATION`) |
| Transaction-stream ID gap | `tests/phase3-reliability.test.ts` | Auto-triggers snapshot refresh and recovers missing sequence IDs |
| Prompt injection in broker text | `tests/phase4-integration.test.ts` | Redacted with `[UNTRUSTED_TEXT_REDACTED:...]` and flagged in envelope |
| Weekend / halted market closure | `tests/phase4-integration.test.ts` | Read analytics work with `marketOpen: false`; proposals blocked (`MARKET_CLOSED`) |

## Project Layout

```text
oanda-mcp-server/
├── plan.md               # Implementation plan & completed milestone notes
├── README.md
├── package.json
├── tsconfig.json
├── vitest.config.ts
├── configs/              # Safe example configuration (no secrets)
├── fixtures/             # Synthetic offline datasets and fault scenarios
├── docs/                 # Architecture, assumptions, and operations runbook
├── scripts/              # Reproducible offline demo (scripts/demo.ts)
├── src/
│   ├── config.ts
│   ├── index.ts
│   ├── domain/           # Pure domain engine, exact decimal math, security, reconciliation
│   ├── transport/        # FixtureTransport & OandaPracticeHttpTransport
│   └── mcp/              # Zod tool schemas & MCP server wiring
└── tests/                # Phase 1–4 unit, integration, security & replay tests
```

## Limitations

- **Prototype Scope**: In-memory proposal store and audit log; no persistent database or production order routing.
- **Practice-Only**: Live endpoints are intentionally unreachable. Optional `practice-http` integration requires verifying current OANDA v20 API terms, account permissions, and jurisdiction rules before use.
- **Simplified Financing & Margin**: Margin uses flat instrument `marginRate` without tiered liquidity schedules, weekend margin hikes, or broker-specific financing calendars.
- **No Financial Advice**: Built solely for engineering evaluation and portfolio demonstration.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/oanda-mcp-server.yml)
