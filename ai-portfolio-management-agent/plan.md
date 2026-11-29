# AI Portfolio Management Agent — Implementation Plan

**Project:** 13/30 · **Repository:** `trading-uk/ai-portfolio-management-agent`  
**Status:** Implemented (Offline Simulation Prototype) · **Default mode:** Offline simulation / read-only / authorised demo where applicable

## 1. Objective

Build an explainable portfolio analysis and rebalance proposal assistant using deterministic risk calculations rather than LLM arithmetic.

**Suggested stack:** Python, pandas, NumPy, scipy, FastAPI, Streamlit, optional LLM SDK.

**Dependencies:** Project 24 optional for currency accounting; no execution integration required.

## 2. Scope and architecture

- Position and price normalization, GBP NAV and FX conversion
- Risk/constraint engine: exposure, turnover, concentration and cash
- Optimizer and benchmark comparison
- LLM explanation with evidence and proposal audit

The implementation must run from local fixtures without a paid market-data subscription or a funded brokerage account. Separate domain logic from external transports. The initial deliverable is a reproducible engineering prototype, not a production trading service.

### Suggested project layout

```text
ai-portfolio-management-agent/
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
- [x] Create synthetic holdings, benchmark weights and prices; implement NAV and exposure calculations.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 2: Core implementation
- [x] Add constrained allocation optimizer with transaction cost assumptions, turnover bounds and no-trade cases.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 3: Reliability and domain controls
- [x] Generate typed rebalance proposals and narrative from computed results; include uncertainty and unavailable inputs.
- [x] Add automated tests and update the implementation notes for this milestone.

### Phase 4: Integration, reporting and demo
- [x] Build scenario dashboard and compare proposals to equal-weight and buy-and-hold baselines.
- [x] Add automated tests and update the implementation notes for this milestone.

## 4. Safety, correctness and operating constraints

- Keep credentials outside prompts, fixtures, logs and Git; treat tool output as untrusted input.
- No model-controlled approval; execution tools, if present, accept only explicit paper/demo intents.
- For money and execution use exact decimal or scaled-integer quantities where appropriate; specify rounding, currency, time zones and timestamp semantics. For statistical calculations use documented numerical tolerances.
- Record inputs, configuration version and outcomes with correlation IDs. For execution-related paths enforce stale-data checks, explicit limits and reconciliation before any ambiguous retry.
- Publish only original code and permitted data; never include employer or third-party proprietary code, credentials or confidential strategies.

## 5. Test and acceptance criteria

- [x] Weights sum to one within tolerance; constraints hold after rounding.
- [x] Missing FX/price blocks NAV-dependent recommendations.
- [x] LLM cannot alter optimizer outputs; hallucinated holdings are rejected.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Review a synthetic GBP portfolio, stress it and display a constrained hypothetical rebalance.

Capture a short terminal recording or screenshot, an architecture diagram, an example output and a documented failure/recovery scenario. Report measured results only with the workload, assumptions and hardware or environment; do not invent performance numbers.

## 7. Reference material

- https://www.bankofengland.co.uk/boeapps/database/Help.asp

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
