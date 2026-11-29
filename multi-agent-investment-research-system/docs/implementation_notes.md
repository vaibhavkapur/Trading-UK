# Implementation Notes

## Phase 1: Foundation and Contracts
- Implemented frozen domain dataclasses, strict UTC ISO-8601 parsing/formatting, canonical JSON hashing (`SHA-256`), and exact `Decimal` rounding helpers in `src/investment_research/models.py`.
- Built `ImmutableEvidenceStore` in `src/investment_research/evidence_store.py` backed by SQLite (with optional DuckDB mirror) enforcing append-only storage via `BEFORE UPDATE` and `BEFORE DELETE` SQL triggers, hash-verified reads, strict `published_at_utc <= as_of_utc` point-in-time filtering, and pure-Python TF-IDF cosine search.
- Authored synthetic redistributable UK fixtures (`fixtures/albion_documents.json`, `fixtures/albion_financials.json`, `fixtures/adversarial_documents.json`, `fixtures/evaluation_dataset.json`) and versioned configuration (`configs/default_config.json`).
- Verified via `tests/test_evidence_store.py` (5 tests).

## Phase 2: Core Financial Implementation
- Implemented deterministic `Decimal` extraction (`extract_reported_facts`), explicit modelling assumptions (`build_explicit_assumptions`), exact `GBX -> GBP` conversion, and ratio computation (`compute_deterministic_metrics`) in `src/investment_research/financials.py`.
- Added cross-source numeric conflict detection (`detect_numeric_conflicts`) and staleness/missing-statement checks (`check_data_freshness`).
- Strictly segregated fact-based derived metrics (`uses_assumptions=False`) from assumption-based outputs (`uses_assumptions=True`).
- Verified via `tests/test_financials.py` (4 tests).

## Phase 3: Reliability and Domain Controls
- Implemented three independent specialist agents in `src/investment_research/agents.py` (`ResearchAgent`, `FinancialAnalysisAgent`, `ScepticAgent`) with structured `Claim`, `SourceConflict`, and `ScepticChallenge` contracts.
- Implemented `PromptInjectionScanner`, `SecretRedactor`, and `PolicyGuard` in `src/investment_research/security.py` to quarantine untrusted document directives, block secret leaks, and prohibit broker execution or model-controlled approval.
- Built `ClaimValidator` in `src/investment_research/validator.py` enforcing source-or-uncertainty grounding, point-in-time re-verification, and policy checks across every claim.
- Verified via `tests/test_agents_and_validation.py` (3 tests).

## Phase 4: Integration, Reporting, Evaluation, and Demo
- Implemented `TelemetryTracker` (`src/investment_research/telemetry.py`), `ReportComposer` + `AuditLogger` (`src/investment_research/composer.py`) producing Markdown, standalone HTML, JSON reports, and append-only JSONL audit trails.
- Implemented `ResearchWorkflow` (`src/investment_research/workflow.py`), 6-dimension `ResearchEvaluator` (`src/investment_research/evaluator.py`), optional FastAPI + zero-dependency stdlib read-only HTTP API (`src/investment_research/api.py`), CLI (`src/investment_research/cli.py`), and single-command scripts (`scripts/run_demo.py`, `scripts/run_tests.py`).
- Added GitHub Actions CI workflow (`.github/workflows/ci.yml`) running tests and demo smoke checks across Python 3.9, 3.11, and 3.12.
- Verified via `tests/test_security_eval_and_e2e.py` (7 tests) — total **19/19 passing tests** and **4/4 evaluation rubric cases (100%)**.
