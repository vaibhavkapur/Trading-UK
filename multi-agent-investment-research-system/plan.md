# Multi-Agent Investment Research System — Implementation Plan

**Project:** 14/30 · **Repository:** `trading-uk/multi-agent-investment-research-system`  
**Status:** Implemented · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Create a research workflow for UK-listed companies that separates source retrieval, numerical analysis, challenge and synthesis.

**Suggested stack:** Python, FastAPI, Pydantic, DuckDB, vector search optional, pytest.

**Dependencies:** None; standalone with fixtures.

## 2. Scope and architecture

- Source ingestion and immutable evidence store with publication timestamps
- Research, financial analysis and sceptic agents with structured outputs
- Claim-to-source validation and as-of-date filters
- Report composer, evaluation dataset and cost/latency tracking

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
multi-agent-investment-research-system/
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
- [x] Ingest permitted company announcements and synthetic financial statements; store source metadata and dates.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Implement extraction of financial figures and deterministic ratios; separate reported facts from assumptions.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Orchestrate specialist agents and require a source or explicit uncertainty for every factual claim.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Build reproducible reports, evaluation rubrics and adversarial document tests; no broker execution.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Future announcements excluded from historical research runs.
- [x] Conflicting sources flagged rather than silently resolved.
- [x] Prompt injection in documents cannot access secrets or change workflow policy.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Produce a timestamped research brief on a UK equity from permitted or synthetic documents.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.londonstockexchange.com/news
- https://www.fca.org.uk/markets/primary-markets

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
