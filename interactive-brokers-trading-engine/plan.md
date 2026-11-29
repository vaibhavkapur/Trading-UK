# Interactive Brokers Trading Engine — Implementation Plan

**Project:** 01/30 · **Repository:** `trading-uk/interactive-brokers-trading-engine`  
**Status:** Implemented · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build an event-driven multi-asset execution adapter for IBKR, starting with UK equities and a paper account or local exchange simulator.

**Suggested stack:** Python, official TWS API, asyncio, FastAPI, PostgreSQL, Docker.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- IB Gateway/TWS session and callback bridge; track client ID and order ID lifecycle
- Contract resolver: conId, exchange, currency, tick size and permissions
- Market-data subscription manager and stale-quote gate
- OMS, execution journal, commissions and portfolio reconciliation

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
interactive-brokers-trading-engine/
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
- [x] Implement a fixture-driven broker interface, contract cache and quote normalizer; create a session state machine.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Integrate TWS callbacks for open orders, order status, executions and positions; handle reconnect and pacing limits.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Implement limit/market order intents, pre-trade risk checks, cancel workflow and execution deduplication; reconcile uncertain submissions before retrying.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Add a paper portfolio, audit dashboard, recorded replay and integration runbook; optional authorised IBKR paper connection.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Reconnect while an order is pending; no duplicate execution or submission.
- [x] Partial fill followed by cancellation yields correct remaining quantity and cash.
- [x] Contract ambiguity, stale quotes and missing data permissions block execution.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Resolve a UK-listed instrument, submit a simulated limit order, replay partial fills and reconcile local versus broker positions.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.interactivebrokers.com/docs/
- https://www.interactivebrokers.com/support/faq/content/get-api-access-629299016

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
