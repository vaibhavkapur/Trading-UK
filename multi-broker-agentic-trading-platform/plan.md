# Multi-Broker Agentic Trading Platform — Implementation Plan

**Project:** 12/30 · **Repository:** `trading-uk/multi-broker-agentic-trading-platform`  
**Status:** Implemented (Offline Simulation Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Orchestrate research, portfolio analysis and paper order proposals across brokers with a deterministic execution boundary.

**Suggested stack:** Python, LangGraph or explicit state machine, MCP SDK, FastAPI, PostgreSQL, OpenTelemetry.

**Dependencies:** Projects 6–11 optional; use fake tools for standalone development.

## 2. Scope and architecture

- Research/planning agent, evidence store and typed intent schema
- Broker capability registry and gateway
- Independent risk engine and human approval UI/API
- Paper OMS, append-only audit trail and kill switch

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
multi-broker-agentic-trading-platform/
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
- [x] Create deterministic workflow states: research, proposal, policy, approval, simulated execution, reconcile.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Integrate mock MCP and gateway adapters; require provenance, timestamps and explicit account selection.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Implement policy checks, proposal hashing, trusted approval, role separation, exposure caps and default-deny network policy.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Evaluate adversarial prompts and broker failures; instrument traces and produce a replayable multi-broker demonstration.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- External demo access is optional and subject to account, jurisdiction and broker permissions; do not enable live endpoints. Recheck current API schemas, auth, order support, quotas and terms before integration.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Untrusted research cannot call execution or approve itself.
- [x] Broker outage causes safe halt; no routing around a pending order.
- [x] Approval binds exact broker/account/instrument/side/size and expires.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Compare hypothetical allocations across two brokers and execute one approved paper intent with an audit trace.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://modelcontextprotocol.io/
- https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
