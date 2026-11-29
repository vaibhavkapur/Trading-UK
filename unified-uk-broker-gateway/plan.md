# Unified UK Broker Gateway — Implementation Plan

**Project:** 06/30 · **Repository:** `trading-uk/unified-uk-broker-gateway`  
**Status:** Implemented (Offline Simulation Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Expose one consistent trading interface across IBKR, Trading 212, IG, Saxo and OANDA without hiding product or execution differences.

**Suggested stack:** Python, FastAPI, Pydantic, PostgreSQL, Redis optional, OpenAPI.

**Dependencies:** Projects 1–5 are optional adapter implementations; begin with local doubles.

## 2. Scope and architecture

- Canonical instrument/order/fill schema with broker-native identifiers
- Capability registry: asset class, account, order type and data freshness
- Adapter interface, outbox, idempotency ledger and per-broker circuit breaker
- Portfolio aggregation and broker reconciliation worker

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
unified-uk-broker-gateway/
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
- [x] Define Decimal money/quantity contracts, currency codes and order lifecycle; distinguish cash equities from CFDs and FX.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Build five fixture adapters and contract test suite; integrate eligible demo adapters progressively.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Add routing by explicit broker choice, capability validation, audit logging and account reconciliation; never silently fail over a submitted order.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Provide OpenAPI examples, dashboard and fault-injection runbook; optionally reuse broker engine modules.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Same client request cannot create two orders on replay.
- [x] Unsupported capabilities and stale credentials fail closed.
- [x] Ambiguous submission remains UNKNOWN until resolved; no automatic cross-broker retry.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Send identical order-intent requests to different mock brokers and compare supported capabilities and state transitions.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.interactivebrokers.com/docs/
- https://www.interactivebrokers.com/support/faq/content/get-api-access-629299016
- https://docs.trading212.com/api
- https://labs.ig.com/
- https://labs.ig.com/rest-trading-api-guide.html
- https://developer.saxobank.com/openapi/learn/environments
- https://developer.oanda.com/rest-live-v20/development-guide/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
