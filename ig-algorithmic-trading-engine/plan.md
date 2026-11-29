# IG Algorithmic Trading Engine — Implementation Plan

**Project:** 03/30 · **Repository:** `trading-uk/ig-algorithmic-trading-engine`  
**Status:** Implemented (Offline Demo Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Create a demo-only algorithmic execution service for IG derivatives, with correct deal confirmation and instrument-specific exposure calculations.

**Suggested stack:** Python, FastAPI, Lightstreamer-compatible client, PostgreSQL, pytest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Session token manager and demo URL allowlist
- EPIC instrument catalogue, market status and dealing rules
- Streaming subscriptions and deal-reference confirmation service
- CFD/spread-bet exposure model, stop/limit validation and risk guard

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
ig-algorithmic-trading-engine/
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
- [x] Build demo authentication and EPIC lookup; capture market metadata and rules as fixtures.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Subscribe to price and account updates; reconnect and reject stale or non-tradeable instruments.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Create a position open/close intent flow with deal-reference confirmation; implement sizing, stops and max exposure checks.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Replay a simple moving-average signal in a local simulator, run demo smoke tests if eligible and publish a deal lifecycle trace.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Rejected confirmation never creates a local position.
- [x] Stop-distance, market status and minimum size checks reject invalid intents.
- [x] Streaming loss blocks new intents; close confirmation reconciles remaining exposure.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replay a GBP/USD or index CFD demo order with a stop and verify confirmation and exposure.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://labs.ig.com/
- https://labs.ig.com/rest-trading-api-guide.html

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
