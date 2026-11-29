# Saxo Multi-Asset Trading Engine — Implementation Plan

**Project:** 04/30 · **Repository:** `trading-uk/saxo-multi-asset-trading-engine`  
**Status:** Implemented (Offline SIM Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build a Saxo OpenAPI SIM adapter that models multiple asset classes without assuming all products or market data are enabled.

**Suggested stack:** Python, httpx, WebSockets, FastAPI, PostgreSQL, Docker.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- OAuth token lifecycle; SIM-only endpoint configuration
- UIC plus AssetType instrument key and account/client identifiers
- Reference data and streaming subscription manager
- Order preview/validation, OMS and account/position reconciliation

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
saxo-multi-asset-trading-engine/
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
- [x] Implement SIM token management and discover account and instrument identifiers.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Build REST snapshots and WebSocket updates with subscription reset and reconnect logic; fall back to labelled fixtures for unavailable SIM data.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Map supported equity and FX order intents, reject unsupported asset/account combinations and reconcile broker order states.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Add a second asset class only where SIM supports it; document differences between SIM and live and produce a portfolio report.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Expired token and invalid UIC/AssetType are handled deterministically.
- [x] Snapshot plus delta stream reconstructs a correct book after reset.
- [x] Unsupported asset/order combinations fail before sending.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Run a simulated equity/FX workflow, show account-level balances and a stream-recovery trace.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://developer.saxobank.com/openapi/learn/environments

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
