# Institutional Market Surveillance Engine

**Project 30/30** · Offline-first market surveillance research prototype that replays normalized order lifecycle events, extracts windowed features, detects potentially anomalous order patterns, packages tamper-evident case evidence, and supports human reviewer dispositions — **without classifying alerts as proven market abuse**.

> **Important Disclaimer:** This is an educational institutional prototype built on 100% synthetic offline fixtures. Every alert and case represents an **observable surveillance indicator for human review only** (`indicator_only=True`, `confirmed_misconduct=False`). It is not a production compliance system and does not establish manipulative intent or regulatory breach.

---

## Architecture

```mermaid
flowchart LR
    FIX["Local Synthetic Fixtures<br/>(+ Optional P25 FIX / P27 FCA Adapters)"] --> NORM["Normalization & Policy Guards<br/>(UTC, Decimal GBP, PII Filter)"]
    MKT["Market Context Snapshots<br/>(L1 Bid/Ask, Spread, Vol, State)"] --> CTX["Market Context Index<br/>(Staleness Check)"]
    NORM --> TL["Immutable Event Timeline<br/>(Idempotent Dedupe + Canonical Sort)"]
    TL --> FEAT["Rolling-Window Features<br/>(Cancel/Order, Lifetimes, Imbalance)"]
    TL --> DET["Deterministic Rule Detectors<br/>(IND-UCR-01, IND-PST-02, IND-LAY-03)"]
    FEAT --> DET
    CTX --> DET
    DET --> SCR["Scoring & Deduplication<br/>(Severity, Confidence Penalties)"]
    CTX --> SCR
    SCR --> CASE["Case & Evidence Packager<br/>(Timeline, Context, SHA-256 Digest)"]
    TL --> CASE
    CASE --> STORE["SQLite WAL Store &<br/>Append-Only Audit Trail"]
    STORE --> QUEUE["Reviewer Queue & Dispositions<br/>(CLI / Facade / Optional FastAPI & Streamlit)"]
```

### Repository Layout

```text
institutional-market-surveillance-engine/
├── configs/
│   ├── surveillance_config_v1.json # Versioned thresholds, Decimal/UTC semantics, privacy/retention
│   └── indicator_catalog.json      # Observable signals, benign explanations, limitations
├── docs/
│   ├── architecture.md             # Architecture, dataflow, exact decimal & timestamp semantics
│   ├── indicators_and_limitations.md
│   ├── data_privacy_and_retention.md
│   ├── runbook.md                  # SOP & documented failure/recovery drill
│   └── implementation_notes.md     # Phases 1–4 milestone log
├── fixtures/
│   ├── market_context.json         # Synthetic L1 UK equity context snapshots
│   ├── training_events.jsonl       # Demo stream (normal, benign high-cancel, anomalous, duplicates, out-of-order)
│   ├── heldout_events.jsonl        # Unseen held-out evaluation scenarios
│   ├── failure_recovery_events.jsonl
│   └── ground_truth.json           # Scenario labels for precision/recall & benign FPR evaluation
├── scripts/
│   ├── run_demo.sh                 # One-command offline portfolio demo
│   ├── run_tests.sh                # One-command unit, detector, case & integration test suite
│   └── run_evaluation.sh           # One-command held-out precision/recall evaluation
├── src/surveillance_engine/
│   ├── domain/                     # Pure domain logic (models, lifecycle, features, detectors, scoring, cases, evaluation)
│   ├── ports/                      # Protocol interfaces decoupling domain from transports
│   ├── adapters/                   # Fixture loaders, Project 25/27 normalizers, SQLite WAL store, optional FastAPI & Streamlit
│   ├── application/                # SurveillanceEngine orchestrator
│   ├── fixtures_generator.py       # Deterministic synthetic fixture generator
│   └── cli.py                      # CLI entry point
└── tests/                          # Phase 1–4 automated unittest suite
```

---

## Quickstart (Zero Secrets, Offline-First)

Requires **Python 3.9+** with standard library only (no external packages, paid market data, or API keys required).

### 1. Run the Test Suite

```bash
./scripts/run_tests.sh
```

### 2. Run the Offline Portfolio Demo

```bash
./scripts/run_demo.sh
```

This replays synthetic order events, deduplicates/reorders noisy messages, generates scored cases with SHA-256 evidence digests, records human reviewer dispositions into SQLite (`artifacts/demo/surveillance_store.sqlite3`) and an append-only audit log (`artifacts/demo/audit_trail.jsonl`), evaluates precision/recall on held-out fixtures, and runs the failure/recovery drill.

### 3. Run Held-Out Evaluation

```bash
./scripts/run_evaluation.sh
```

### Optional Extras (FastAPI / Streamlit / Analytics)

```bash
pip install -e ".[api,ui,analytics]"
# Optional Streamlit reviewer dashboard (after running ./scripts/run_demo.sh):
PYTHONPATH=src streamlit run src/surveillance_engine/adapters/dashboard.py -- --db artifacts/demo/surveillance_store.sqlite3
```

---

## Example Measured Output

Measured locally on macOS (Apple Silicon) with Python 3.9.6 running `./scripts/run_demo.sh` against the bundled synthetic fixtures (138 training/demo events, 140 held-out events, 10 failure-drill events, 35 market snapshots):

```text
==============================================================================
INSTITUTIONAL MARKET SURVEILLANCE ENGINE — OFFLINE PORTFOLIO DEMO
==============================================================================
Notice: SURVEILLANCE INDICATOR ONLY — NOT CONFIRMED MISCONDUCT. This record flags an observable order-flow pattern for human compliance review and does not constitute a determination of market abuse, intent, or regulatory breach.
Config Version : 1.0.0
Environment    : Python 3.9.6 | Elapsed: 31.94 ms
------------------------------------------------------------------------------
[1] Demo Stream Replay & Deduplication
    Raw events: 138 | Accepted: 136 | Duplicates dropped: 2 | Reordered: 41
    Alerts generated: 3 | Suppressed duplicate findings: 9 | Benign high-cancel suppressions: 4
    Alerts by indicator: {'IND-LAY-03': 1, 'IND-PST-02': 1, 'IND-UCR-01': 1}
------------------------------------------------------------------------------
[2] Reviewer Queue & Recorded Dispositions
    CASE-30F2517736D4 | IND-PST-02 | HIGH   | score=93.00 | BARC.L | status=IN_REVIEW | disp=NEEDS_ADDITIONAL_CONTEXT | evidence_events=4
    CASE-BFE56F4649BC | IND-LAY-03 | HIGH   | score=85.50 | BP.L   | status=OPEN      | disp=UNREVIEWED | evidence_events=12
    CASE-9751FC52A094 | IND-UCR-01 | HIGH   | score=96.00 | ULVR.L | status=CLOSED    | disp=ESCALATED_FOR_COMPLIANCE_REVIEW | evidence_events=24
------------------------------------------------------------------------------
[3] Held-Out Evaluation (Unseen Fixtures)
    Scenarios: 9 (anomalous=4, benign=5, benign_high_cancel=3)
    Precision: 1.0000 | Recall: 1.0000 | F1: 1.0000 | FPR: 0.0000 | Benign High-Cancel FPR: 0.0000
------------------------------------------------------------------------------
[4] Failure & Recovery Drill (Malformed, PII, GBX, Naive-TS, Duplicates, Out-of-Order)
    Raw: 10 | Accepted: 4 | Rejected malformed: 4 (PII=1) | Duplicates dropped: 2 | Alerts recovered: 1
------------------------------------------------------------------------------
```

*Note on measured metrics:* The 1.0000 precision/recall and 0.0000 benign high-cancel FPR are measured strictly on the 9 synthetic held-out scenarios in `fixtures/heldout_events.jsonl` (numerical tolerance `1e-6`). They verify rule correctness and benign-context suppression logic, not real-market generalization.

---

## Documented Failure & Recovery Scenario

See [docs/runbook.md](docs/runbook.md) for the full operational walkthrough. In brief, `fixtures/failure_recovery_events.jsonl` injects 4 policy/schema violations (unmasked PII `email`, `GBX` minor pence unit, naive non-UTC timestamp, and negative quantity), 2 duplicate retransmissions (exact + delayed-ingest semantic duplicate), and 4 reverse-ordered valid execution events. The engine rejects all 4 invalid records into `rejected_records` without crashing or leaking PII, drops both duplicates idempotently, reorders the valid events canonically, and recovers the single `IND-PST-02` indicator cleanly.

---

## Limitations & Safety Boundaries

- **Indicator vs. Misconduct:** Automated rules cannot determine intent, legitimate economic purpose, or regulatory abuse. Human compliance review is mandatory.
- **Data Completeness:** Missing `account_id`/`trader_id`/`beneficial_owner_id` fields never inflate self-trade alerts; instead they log data-quality observations and reduce confidence.
- **No Consolidated L3 Market Book:** Single-participant synthetic streams cannot prove market-wide price impact.
- **Educational Scope:** See [docs/indicators_and_limitations.md](docs/indicators_and_limitations.md) and [docs/data_privacy_and_retention.md](docs/data_privacy_and_retention.md) for full details.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Data Privacy & Retention](docs/data_privacy_and_retention.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Indicators & Limitations](docs/indicators_and_limitations.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/institutional-market-surveillance-engine.yml)
