# Institutional Market Surveillance Engine — Implementation Plan

**Project:** 30/30 · **Repository:** `trading-uk/institutional-market-surveillance-engine`  
**Status:** Implemented (Offline Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build a surveillance research prototype that flags potentially anomalous order patterns for human review, without classifying alerts as proven market abuse.

**Suggested stack:** Python, Polars, Kafka/Redpanda optional, DuckDB/PostgreSQL, FastAPI, Streamlit.

**Dependencies:** Projects 25–27 optional event sources.

## 2. Scope and architecture

- Normalized order lifecycle and immutable event timeline
- Rule detectors for unusual cancellation ratios, potential self-trading and layering-like patterns
- Alert scoring, case evidence and deduplication
- Reviewer queue, dispositions and precision/recall evaluation

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
institutional-market-surveillance-engine/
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
- [x] Generate labelled synthetic normal and anomalous event sequences; define observable indicators and limitations.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Implement windowed order/cancel/fill features, deterministic rules and self-match checks; account for missing identifiers.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Build alerts with evidence timelines and case management; include market context and human review labels.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Evaluate detection precision/recall and false positives on held-out fixtures; document data privacy, retention and scope.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside Git and logs; use environment-specific configuration and a local mock as the default.
- Treat the system as an educational institutional prototype; real venue connectivity, production control validation and regulatory applicability require separate review.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Benign high-cancel scenarios are included in false-positive tests.
- [x] Out-of-order events and duplicate messages do not inflate alerts.
- [x] Every case contains evidence and explicitly distinguishes indicator from confirmed misconduct.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replay synthetic order events, generate alerts and record a reviewer disposition with supporting timeline.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.fca.org.uk/markets/market-abuse
- https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
