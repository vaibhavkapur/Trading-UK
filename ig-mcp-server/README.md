# IG MCP Server

Unofficial, read-mostly Model Context Protocol (MCP) adapter for IG market research and controlled **demo-only** derivatives workflows (Spread Bets & CFDs).

> **Safety Notice:** This repository is a reproducible engineering prototype, **not** a production trading service. It runs completely offline from synthetic local fixtures by default with zero secrets or external accounts. Live IG endpoints (`api.ig.com`), live credentials, and model-controlled order approval are hard-disabled in code.

## Architecture

```mermaid
flowchart LR
    Client["MCP Client / LLM"] <-->|"stdio / InMemoryTransport"| Server["IG MCP Server\n7 Zod-validated Tools"]
    Human["Human / Out-of-Band Approver"] -.->|"HMAC-SHA256 Attestation"| Authority["TrustedApprovalAuthority"]

    Server --> Proposal["DemoProposalService\n(TOCTOU + Reconcile Lock)"]
    Server --> Adapter["IgBrokerAdapter"]
    Server --> Audit["Structured JSONL Audit Log"]

    Proposal --> Sizing["Exact BigInt Decimal Sizing\n(Spread Bet & CFD)"]
    Proposal --> Policy["13-Rule Risk & Freshness Policy"]
    Proposal --> Authority
    Proposal --> Adapter

    Adapter --> Offline["OfflineIgBrokerAdapter\n(fixtures/*.json)"]
    Adapter --> DemoRest["IgDemoRestAdapter\n(demo-api.ig.com ONLY)"]
    Stream["Streaming Bridge\n(Lightstreamer-compatible)"] --> Cache["QuoteSnapshotCache\n(UTC Freshness)"]
    Cache --> Offline
    Cache --> DemoRest
```

See [docs/architecture.md](docs/architecture.md), [docs/capabilities_and_errors.md](docs/capabilities_and_errors.md), [docs/implementation_notes.md](docs/implementation_notes.md), and [docs/runbook.md](docs/runbook.md) for full details.

## Quick Start

### Prerequisites
- Node.js `>= 20.0.0`
- npm `>= 10`

### Install

```bash
cd ig-mcp-server
npm install
```

### Run the Offline Portfolio Demo (No Secrets Required)

```bash
npm run demo
```

### Run Automated Tests & Typecheck

```bash
npm run typecheck
npm test
```

### Start the MCP Server over stdio

```bash
npm start
```

## Example Output (`npm run demo`)

Captured on `Node v20.20.2` (`darwin/arm64`), offline synthetic fixture dataset (`configs/default.offline.json`, fixed clock `2026-11-28T10:30:00.000Z`, 14 audit events):

```text
========================================================================
  1. MCP Tool Discovery (Offline Mode — Zero Secrets)
========================================================================
Connected to ig-mcp-server (mode=offline, configVersion=2026.11.1)
Registered tools (7): search_markets, get_market, get_positions, get_sentiment, create_demo_proposal, execute_demo_proposal, get_deal_confirmation

========================================================================
  2. Market Research: FTSE Search, EPIC Details & Sentiment
========================================================================
search_markets("FTSE") -> count=2
  • IX.D.FTSE.DAILY.IP | FTSE 100 Cash (£10) Spread Bet | TRADEABLE | bid=8245.5 offer=8246.5 | freshness=FRESH (1200ms)
  • IX.D.FTSE.CFD.IP | FTSE 100 Cash (£10) CFD | TRADEABLE | bid=8245.5 offer=8246.5 | freshness=FRESH (1500ms)

get_market(IX.D.FTSE.DAILY.IP) -> product=SPREADBET, minSize=0.5, minStop=6pts, marginFactor=0.05
get_sentiment("FTSE") -> available=true | long=61% short=39%
get_sentiment("SHEL-NO-SENTIMENT") -> available=false (Client sentiment is unavailable for this marketId in the current feed.)

========================================================================
  3. Current Demo Positions & Exposure Summary
========================================================================
Account DEMO-UK-001 (GBP): balance=£25000.00, available=£23684.38, P&L=£142.55
Positions=2 | grossExposure=£35518.65 | marginUsed=£1458.17 (5.80%)

========================================================================
  4. Safety & Failure Scenarios (Blocked Before Execution)
========================================================================
[BLOCKED - CLOSED MARKET] isError=true | failed=MARKET_TRADEABLE
[BLOCKED - STALE QUOTE] isError=true | failed=QUOTE_FRESHNESS
[BLOCKED - STOP TOO TIGHT] isError=true | failed=STOP_DISTANCE_BOUNDS

========================================================================
  5. Valid Demo Proposal, Forged Self-Approval Block & Broker Rejection
========================================================================
Proposal prop_13690267-082 -> status=AWAITING_TRUSTED_APPROVAL | entry=8246.5 | stop=8206.5 | limit=8326.5
Sizing: riskPerPt=£2.00 | maxLoss=£80.00 | notional=£16493.00 | margin=£824.65 | R:R=2.00
[BLOCKED - MODEL SELF-APPROVAL] isError=true | errorCode=UNTRUSTED_OR_INVALID_APPROVAL | MODEL_APPROVER_FORBIDDEN: Approver "ai-assistant" is not a permitted human/trusted operator.
[BROKER REJECTED CONFIRM] isError=true | errorCode=DEAL_CONFIRMATION_REJECTED | Demo deal rejected at confirmation (ATTACHED_ORDER_LEVEL_ERROR). No position fill was recorded.

========================================================================
  6. Out-of-Band Human Approval -> Confirmed Demo Execution -> Updated State
========================================================================
[CONFIRMED DEMO FILL] ok=true | dealId=DIAAAA-DEMO-0101 | dealReference=IGDEMOE68FA0228C18 | level=8246.5 | stop=8206.5
Updated Positions=3 (was 2) | grossExposure=£52009.65 | marginUsed=£2282.72 (9.08%)

========================================================================
  7. Audit Trail & Measured Run Summary
========================================================================
Audit events recorded: 14
Wall-clock demo duration: 19.7ms (Node v20.20.2, darwin/arm64)
```

## Documented Failure & Recovery Scenario

When an IG demo order submission (`POST /positions/otc`) experiences an ambiguous network timeout:
1. `DemoProposalService` sets the proposal to `EXECUTION_AMBIGUOUS_RECONCILE_REQUIRED` and does **not** record a fill.
2. Any subsequent execution attempt is immediately blocked with `RECONCILIATION_REQUIRED` to prevent duplicate positions from blind retries.
3. The operator/client calls `get_deal_confirmation({ dealReference })` to query `/confirms/{dealReference}`.
4. Only if the broker confirms `dealStatus: "ACCEPTED"` is the position committed (idempotently); if `REJECTED`, the lock clears with zero state mutation.

## Measured Test & Verification Summary

- **Environment:** Node.js `v20.20.2`, macOS (`darwin/arm64`), offline fixture workload (no network calls).
- **Test suite (`npm test`):** 5 test files, 26 tests passed in `333ms` total (`66ms` test execution), covering exact `BigInt` decimal arithmetic, CFD/Spread Bet sizing, live-endpoint blocking, secret redaction, prompt-injection sanitization, streaming snapshot cache, mocked IG Demo REST session/confirm flows, closed/stale/invalid-stop/over-exposure blocks, rejected deal confirmations, ambiguous timeout reconciliation, and end-to-end MCP adversarial tests.

## Project Layout

```text
ig-mcp-server/
├── configs/
│   ├── default.offline.json
│   └── demo-rest.example.json
├── docs/
│   ├── architecture.md
│   ├── capabilities_and_errors.md
│   ├── implementation_notes.md
│   └── runbook.md
├── fixtures/
│   ├── adversarial.json
│   ├── markets.json
│   ├── positions.json
│   └── sentiment.json
├── scripts/
│   └── demo.ts
├── src/
│   ├── adapters/
│   ├── config/
│   ├── domain/
│   ├── mcp/
│   ├── observability/
│   ├── security/
│   ├── services/
│   ├── index.ts
│   └── runtime.ts
├── tests/
├── package.json
├── plan.md
└── README.md
```

## Limitations

- **Demo/offline prototype only:** Live IG trading is deliberately disabled and must not be enabled without independent regulatory, security, and broker compliance review.
- **Single-currency exposure math:** Current exposure aggregation assumes `GBP`-denominated contracts; cross-currency FX conversion is not yet implemented for multi-currency CFD books.
- **Streaming transport:** Includes a Lightstreamer-compatible snapshot cache and offline replay bridge; wiring a live Lightstreamer demo client requires installing an external Lightstreamer SDK and checking current IG demo streaming quotas/terms.
- **In-memory proposal store:** Proposals and reconciliation locks live in memory for a single server process (audit events are persisted to JSONL). Multi-process deployments would require durable transactional storage.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Capabilities & Error Taxonomy](docs/capabilities_and_errors.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/ig-mcp-server.yml)
