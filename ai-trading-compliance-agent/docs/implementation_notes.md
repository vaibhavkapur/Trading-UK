# Implementation Notes

Progress notes aligned with the four milestones in `plan.md`.

## Phase 1: Foundation and Contracts
- Authored versioned internal policy catalogue (`configs/policy_catalogue.json`, `v2026.1.0`) defining 12 explicit rule IDs (`RULE-EXEC-001`, `RULE-EVID-001`, `RULE-KS-001`, `RULE-GOV-001`, `RULE-RES-001`, `RULE-DATA-001`, `RULE-LIM-001..004`, `RULE-REC-001`, `RULE-AMB-001`).
- Mapped all rules to 5 selected FCA algorithmic-control review themes (`configs/fca_themes.json`: `FCA-ALGO-GOV`, `FCA-ALGO-DEV`, `FCA-ALGO-RISK`, `FCA-ALGO-RES`, `FCA-ALGO-SURV`) with explicit non-certification disclaimers.
- Defined immutable domain models using exact `Decimal` (`ROUND_HALF_EVEN`) and strict timezone-aware `UTC` timestamps, plus synthetic fixtures (`fixtures/strategies.json`, `fixtures/market_data.json`, `fixtures/synthetic_orders.json`, `fixtures/shared_control_events.json`).
- Verified via `tests/test_phase1_policies_and_models.py`.

## Phase 2: Core Implementation
- Implemented `DeterministicControlEngine` enforcing paper/demo-only mode, evidence completeness, global/strategy kill switches, strategy approval/version/expiry checks, restricted instruments, stale market data checks, exact quantity/notional/daily-cap/price-collar limits, and duplicate retry reconciliation.
- Built repository abstraction (`ComplianceStore`) with a zero-config SQLite implementation (`SqliteComplianceStore`), shared DDL (`configs/schema.sql`), and optional PostgreSQL adapter (`PostgresComplianceStore`).
- Added Project 27 compatible shared control event ingestion (`domain/shared_events.py`).
- Verified via `tests/test_phase2_controls_and_persistence.py`.

## Phase 3: Reliability and Domain Controls
- Implemented `EvidenceRetriever` and `CaseSummarizer` with strict architectural isolation: untrusted text is redacted for secrets and wrapped in `<untrusted_data>` tags, and any compromised LLM response attempting to force `PASS` is detected, flagged, and replaced with a safe deterministic template.
- Implemented human reviewer queue (`PENDING`, `UPHELD`, `OVERRIDDEN`, `ESCALATED`, `EVIDENCE_REQUESTED`) rejecting model identities, requiring non-empty justification, blocking overrides on non-overridable hard controls, and enforcing senior-role checks on overridable `BLOCK` overrides and kill-switch clears.
- Verified via `tests/test_phase3_llm_safety_and_reviewer_queue.py`.

## Phase 4: Integration, Reporting and Demo
- Implemented 10-order synthetic replay runner, failure/recovery drill (risk-store outage + kill switch + authorized recovery), Markdown exceptions report renderer, and JSON compliance evidence pack exporter (`services/evidence_pack.py`).
- Added transport-agnostic `ComplianceApiRouter`, built-in zero-dependency HTTP server (`api/http_server.py`), optional FastAPI wrapper (`api/fastapi_app.py`), single-command demo/test scripts (`scripts/run_demo.py`, `scripts/run_tests.py`), and CI workflow (`.github/workflows/ci.yml`).
- Verified via `tests/test_phase4_replay_api_and_evidence_pack.py` and clean offline execution of `python3 scripts/run_tests.py` and `python3 scripts/run_demo.py`.
