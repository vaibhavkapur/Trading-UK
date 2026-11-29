# FIX Protocol Order Execution Gateway — Implementation Plan

**Project:** 25/30 · **Repository:** `trading-uk/fix-protocol-order-execution-gateway`  
**Status:** Implemented (Offline Simulation Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build a simulated institutional FIX 4.4 gateway with persistent session state and a mock counterparty for order lifecycle and recovery testing.

**Suggested stack:** Java, QuickFIX/J, PostgreSQL, Docker, JUnit.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- FIX initiator/acceptor and persistent sequence store
- Order mapping for NewOrderSingle, ExecutionReport and CancelRequest
- OMS state machine, ClOrdID/OrigClOrdID and ExecID dedupe
- Session recovery, replay and monitoring

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
fix-protocol-order-execution-gateway/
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
- [x] Configure local initiator and acceptor with data dictionary validation; support logon, heartbeat and logout.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Implement order and cancel lifecycle, partial fills and reject mapping; persist correlation identifiers.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Implement resend requests, sequence gaps, PossDup handling and restart recovery; test application-level idempotency.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Add TLS configuration example, metrics and protocol trace with synthetic data; document venue certification as out of scope.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Treat the system as an educational institutional prototype; real venue connectivity, production control validation and regulatory applicability require separate review.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Sequence gap and resend restore ordered state.
- [x] Duplicate ExecutionReport does not double-count fills.
- [x] Cancel rejection, partial fill and out-of-order events preserve valid state.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Run two local FIX sessions, place and cancel a paper order, restart one endpoint and recover.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.fixtrading.org/standards/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
