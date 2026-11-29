# FCA-Oriented Algorithmic Trading Control Engine — Implementation Plan

**Project:** 27/30 · **Repository:** `trading-uk/fca-algorithmic-trading-control-engine`  
**Status:** Implemented (Offline Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Prototype deterministic pre-trade controls and operational evidence aligned with selected FCA algorithmic-trading review themes, not a certified compliance product.

**Suggested stack:** Java or Python, FastAPI/Spring Boot, PostgreSQL, Redis optional, OpenTelemetry.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Versioned limits and strategy approval registry
- Pre-trade checks: size, notional, price collars, message rate and restricted instruments
- Kill switch, exposure reservation and fail-closed state machine
- Change approvals, test evidence and audit export

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
fca-algorithmic-trading-control-engine/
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
- [x] Map selected FCA review themes to control IDs, owners and evidence; document applicability assumptions and scope.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Implement deterministic checks and atomic exposure reservation/release across concurrent intents.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Add per-strategy and global halt, alerting, controlled restart and fault-injection tests.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Build evidence pack with policy versions, approvals, incident drill and reproducible test results.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Treat the system as an educational institutional prototype; real venue connectivity, production control validation and regulatory applicability require separate review.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Concurrent orders cannot bypass aggregate caps.
- [x] Stale prices or unavailable risk store block new risk-increasing intents.
- [x] Kill switch prevents further simulated submissions; restart requires authorised action.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replay valid, oversized and rapid-fire synthetic orders; trigger a halt and export the evidence trail.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
