# AI Trading Compliance Agent — Implementation Plan

**Project:** 15/30 · **Repository:** `trading-uk/ai-trading-compliance-agent`  
**Status:** Implemented (Offline Engineering Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build an internal review assistant that flags potential trading-policy breaches and maps evidence to selected FCA algorithmic-control themes without offering legal certification.

**Suggested stack:** Python, FastAPI, PostgreSQL, policy DSL or OPA, optional LLM, pytest.

**Dependencies:** Project 27 optional for shared control events.

## 2. Scope and architecture

- Versioned internal rule catalogue and regulatory reference map
- Deterministic order/strategy control checks
- LLM case summarizer and evidence retrieval
- Reviewer queue, override reason and audit history

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
ai-trading-compliance-agent/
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
- [x] Translate a small set of internal policies into explicit rule IDs and test fixtures; map relevant FCA review themes.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Implement controls for limits, approvals, stale data and kill switches; persist evidence and decisions.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Add an LLM summarizer that cannot override controls; route ambiguous cases to human reviewers.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Create a compliance evidence pack and replay both allowed and rejected orders; label regulatory scope limitations.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Missing control evidence returns REVIEW or BLOCK, not PASS.
- [x] Policy version and reviewer identity are present in every audit record.
- [x] LLM instruction injection cannot override deterministic decisions.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replay ten synthetic orders and generate a human-reviewable exceptions report.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
