# Implementation Notes (Milestones 1–4)

## Phase 1: Foundation and Contracts
- Defined immutable domain models (`src/surveillance_engine/domain/models.py`) enforcing `decimal.Decimal` (`ROUND_HALF_EVEN`), major currency units (`GBP`; `GBX` rejected), explicit UTC timestamps, and an ingestion-time unmasked PII filter.
- Authored versioned configuration (`configs/surveillance_config_v1.json`) and indicator catalog (`configs/indicator_catalog.json`) mapping observable signals, benign explanations, and analytical limitations.
- Built deterministic synthetic fixture generator (`src/surveillance_engine/fixtures_generator.py`) producing labelled training, held-out, market-context, and failure/recovery fixtures with explicit benign high-cancel scenarios.
- Automated verification: `tests/test_phase1_foundation.py` (6 tests).

## Phase 2: Core Implementation
- Built `ImmutableEventTimeline` and order lifecycle state machine (`src/surveillance_engine/domain/lifecycle.py`) with earliest-ingest deterministic deduplication and canonical sorting by `(event_ts_utc, venue_seq, event_id)`.
- Implemented rolling-window feature extraction (`src/surveillance_engine/domain/features.py`) computing exact cancel-to-order ratios, fill ratios, short-lifetime cancel shares, median lifetimes, side imbalance, and missing-identifier ratios.
- Implemented three deterministic indicator rules (`src/surveillance_engine/domain/detectors.py`):
  - `IND-UCR-01` (Unusual Cancellation Ratio) with market-maker, high-volatility, auction/halt, and kill-switch mitigations.
  - `IND-PST-02` (Potential Self-Trading) with missing-identifier non-inflation guardrail and distinct-desk dampening.
  - `IND-LAY-03` (Layering-Like Pattern) with symmetric market-maker ladder mitigation.
- Automated verification: `tests/test_phase2_detectors.py` (5 tests, including randomized shuffle + duplicate invariance and benign high-cancel tests).

## Phase 3: Reliability and Domain Controls
- Implemented alert scoring, confidence penalties (missing identifiers / stale market context), and window deduplication (`src/surveillance_engine/domain/scoring.py`).
- Implemented case packaging (`src/surveillance_engine/domain/cases.py`) requiring non-empty evidence timelines, contemporaneous market context snapshots, SHA-256 evidence digests, and explicit `indicator_only=True` / `confirmed_misconduct=False` boundaries.
- Added SQLite WAL persistence (`src/surveillance_engine/adapters/sqlite_store.py`), append-only JSONL audit sink, transport-agnostic `SurveillanceServiceFacade`, and optional FastAPI/Streamlit adapters (`api.py`, `dashboard.py`).
- Automated verification: `tests/test_phase3_cases.py` (5 tests, including failure/recovery drill).

## Phase 4: Integration, Reporting and Demo
- Implemented precision, recall, F1, FPR, and benign high-cancel FPR evaluation (`src/surveillance_engine/domain/evaluation.py`).
- Added optional Project 25 (FIX gateway) and Project 27 (FCA control engine) event-source normalizers (`src/surveillance_engine/adapters/fixtures_loader.py`).
- Built CLI (`src/surveillance_engine/cli.py`), one-command scripts (`scripts/run_demo.sh`, `scripts/run_tests.sh`, `scripts/run_evaluation.sh`), GitHub Actions CI workflow (`.github/workflows/ci.yml`), and full documentation.
- Automated verification: `tests/test_phase4_evaluation.py` (3 tests, including clean-room offline CLI execution).
