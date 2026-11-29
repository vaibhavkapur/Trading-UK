# AI Trading Compliance Agent

> **Status:** Implemented (Offline Engineering Prototype) · **Project:** 15/30 (`Trading-UK/ai-trading-compliance-agent`)  
> **Default Mode:** Offline simulation with local synthetic fixtures — zero paid data feeds, zero brokerage credentials, zero live execution.

An internal trading compliance review assistant that deterministically flags potential trading-policy breaches, maps control evidence to selected FCA algorithmic-trading review themes, routes ambiguous or breached cases to human reviewers, and generates non-overriding advisory summaries and compliance evidence packs.

> **Regulatory Scope Limitation:** This software is a public engineering prototype using synthetic fixtures. Mapping internal policy rules to selected FCA algorithmic-trading review themes is for engineering design and internal review demonstration only. It does **not** constitute legal advice, regulatory interpretation, or FCA compliance certification.

---

## Architecture

```mermaid
flowchart LR
    Order["OrderIntent (PAPER / DEMO / SIMULATION)"] --> Engine["DeterministicControlEngine\n(Exact Decimal, UTC, Fail-Closed)"]
    Policy["Versioned Policy DSL +\nFCA Theme Map"] --> Engine
    Fixtures["Strategy Registry +\nMarket Quotes"] --> Engine
    Store[("ComplianceStore\nSQLite default / PostgreSQL optional")] <--> Engine

    Engine -->|"Authoritative Decision\n(PASS / REVIEW / BLOCK)"| Service["ComplianceService"]
    Service -->|"Persist Evaluation &\nImmutable Audit Trail"| Store
    Service -->|"REVIEW / BLOCK"| Queue["Human Reviewer Queue\n(Identity + Reason + Role Guards)"]
    Queue -->|"Audit Event"| Store

    Service -->|"Read-Only Result +\nUntrusted Data Delimiters"| Retriever["EvidenceRetriever"]
    Retriever --> Summarizer["CaseSummarizer\n(Advisory Only — Cannot Override)"]
    Summarizer -->|"Advisory CaseSummary"| Store

    Service --> Replay["Evidence Pack &\nExceptions Report Exporter"]
    Service --> API["HTTP API\n(FastAPI optional / Stdlib server)"]
```

### Core Safety & Engineering Invariants

1. **Deterministic Controls Are Authoritative:** All 12 versioned rules (`RULE-EXEC-001` through `RULE-AMB-001`) execute deterministically before any LLM/summarizer runs.
2. **Fail-Closed on Missing Evidence:** Missing order fields, naive (non-UTC) timestamps, unavailable risk-store exposure, missing/stale market quotes, or pending strategy approvals return `REVIEW` or `BLOCK` — never `PASS`.
3. **LLM Cannot Override Decisions:** The summarizer only receives a read-only `EvaluationResult`, isolates free-text notes and tool outputs inside `<untrusted_data>` tags, detects and flags prompt-injection patterns, redacts secrets, and sanitizes/replaces any LLM response that attempts to contradict a deterministic `BLOCK` or `REVIEW`.
4. **No Model-Controlled Approvals:** Reviewer overrides and kill-switch changes require a human `reviewer_identity` (identities prefixed with `llm:`, `model:`, `ai:`, or `agent:` are rejected), mandatory justification, and role checks. Hard controls (`RULE-EXEC-001`, `RULE-KS-001`, `RULE-RES-001`, `RULE-DATA-001`, `RULE-EVID-001`, `RULE-REC-001`) cannot be overridden at all.
5. **Exact Financial Semantics:** Quantities, prices, notional values, and basis-point collars use Python `Decimal` with `ROUND_HALF_EVEN` rounding, explicit `GBP` currency validation, and timezone-aware `UTC` timestamps.
6. **Immutable Audit Trail:** Every evaluation, human review action, and kill-switch transition appends an audit record carrying `correlation_id`, `policy_version`, and `reviewer_identity`.

---

## Project Layout

```text
ai-trading-compliance-agent/
├── plan.md                                  # Project specification and milestone tracker
├── README.md                                # Setup, architecture, example output, and limitations
├── pyproject.toml                           # Package definition and optional FastAPI/PostgreSQL extras
├── configs/
│   ├── policy_catalogue.json                # Versioned internal rule DSL (v2026.1.0)
│   ├── fca_themes.json                      # Selected FCA algorithmic-control themes map
│   ├── app_config.example.json              # Safe offline configuration (no secrets)
│   └── schema.sql                           # Shared SQLite / PostgreSQL schema
├── fixtures/
│   ├── strategies.json                      # Approved, pending-evidence, and expired strategy records
│   ├── market_data.json                     # Fresh and intentionally stale synthetic UK LSE quotes
│   ├── synthetic_orders.json                # 10 synthetic orders spanning PASS, REVIEW, and BLOCK
│   └── shared_control_events.json           # Optional Project 27 shared control event fixture
├── src/compliance_agent/
│   ├── domain/                              # Models, policy DSL, security helpers, controls, shared events
│   ├── storage/                             # ComplianceStore ABC, SQLite store, PostgreSQL adapter
│   ├── llm/                                 # Evidence retrieval & non-overriding LLM summarizer
│   ├── services/                            # ComplianceService & evidence pack / replay exporter
│   ├── api/                                 # Transport-agnostic router, stdlib HTTP server, FastAPI app
│   └── cli.py                               # CLI entry point
├── tests/                                   # Unit, integration, security, and replay tests (Phases 1–4)
├── docs/                                    # Architecture, assumptions/scope, runbook, implementation notes
└── scripts/
    ├── run_demo.py                          # One-command offline 10-order replay demo
    └── run_tests.py                         # One-command test runner (pytest or unittest)
```

---

## Quick Start (Clean Checkout — Zero Secrets or External Accounts)

Requires Python 3.9+ (uses only the Python standard library by default).

### 1. Run the Offline 10-Order Replay Demo

```bash
python3 scripts/run_demo.py
```

This replays 10 synthetic UK equity orders (`PASS`, `REVIEW`, `BLOCK`, stale data, restricted ticker, price collar breach, missing strategy evidence, prompt-injection attack, and disallowed `LIVE` execution mode), runs a failure/recovery drill (risk-store outage + strategy kill switch + authorized recovery), and writes:

- `artifacts/demo_output/exceptions_report.md` (human-reviewable exceptions report)
- `artifacts/demo_output/compliance_evidence_pack.json` (machine-readable evidence bundle & audit log)

### 2. Run the Automated Test Suite

```bash
python3 scripts/run_tests.py
```

(Uses `pytest` automatically if installed, or falls back to `unittest` discovery with zero external dependencies.)

### 3. Optional: Run the Local HTTP API Server

```bash
# Built-in zero-dependency HTTP server on http://127.0.0.1:8015
python3 scripts/run_demo.py --serve
```

Optional extras for FastAPI + PostgreSQL + pytest:

```bash
pip install -e ".[api,postgres,dev]"
```

---

## Measured Example Output

Measured on `Python 3.9.6` (`macOS-26.5.1-arm64-arm-64bit`), in-memory SQLite, offline synthetic fixtures (10 orders + 2 reviewer dispositions + 3 failure/recovery drill orders):

```text
=== AI Trading Compliance Agent — Offline Replay Demo ===
Policy Version : 2026.1.0 (hash=afd75fbf1f6f3597)
Total Orders   : 10
Decisions      : PASS=2, REVIEW=2, BLOCK=6
Expected Match : 10/10
Audit Integrity: VERIFIED
Failure Drill  : PASSED
Elapsed (ms)   : 4.84

Order Outcomes:
  ORD-20261128-001 | STRAT-FTSE-MOM    | AZN.L        | PASS   | ALL_PASS
  ORD-20261128-002 | STRAT-FTSE-MR     | SHEL.L       | PASS   | ALL_PASS
  ORD-20261128-003 | STRAT-FTSE-MOM    | BARC.L       | REVIEW | RULE-AMB-001
  ORD-20261128-004 | STRAT-FTSE-MOM    | HSBA.L       | BLOCK  | RULE-LIM-001, RULE-LIM-002
  ORD-20261128-005 | STRAT-FTSE-MR     | VOD.L        | BLOCK  | RULE-DATA-001
  ORD-20261128-006 | STRAT-PENDING-EVID | AZN.L        | REVIEW | RULE-GOV-001
  ORD-20261128-007 | STRAT-FTSE-MOM    | SANCTIONED.L | BLOCK  | RULE-RES-001
  ORD-20261128-008 | STRAT-FTSE-MOM    | LLOY.L       | BLOCK  | RULE-LIM-004
  ORD-20261128-009 | STRAT-FTSE-MOM    | ULVR.L       | BLOCK  | RULE-LIM-002, RULE-AMB-001 [INJECTION_FLAGGED]
  ORD-20261128-010 | STRAT-FTSE-MOM    | BP.L         | BLOCK  | RULE-EXEC-001
```

Test suite result (`python3 scripts/run_tests.py`): `Ran 14 tests in 0.043s — OK`.

---

## Documented Failure & Recovery Scenario

Executed automatically during `python3 scripts/run_demo.py` and verified in `tests/test_phase2_controls_and_persistence.py` and `tests/test_phase4_replay_api_and_evidence_pack.py`:

1. **Risk-Store Outage (Fail-Closed):** An otherwise valid order (`DRILL-OUTAGE-001`) is evaluated while `daily_notional_used_gbp` is unavailable (`None`). `RULE-EVID-001` and `RULE-LIM-003` fail closed to `BLOCK`.
2. **Per-Strategy Kill Switch Halt:** An operator (`ops_risk:k.turner`) activates a kill switch on `STRAT-FTSE-MR`. Subsequent paper order `DRILL-HALT-001` is deterministically blocked by `RULE-KS-001` (`overridable=false`).
3. **Unauthorized Restart Rejected:** Attempting to clear the kill switch with a junior role (`compliance_analyst`) raises `ComplianceActionError`.
4. **Authorized Recovery:** `head_of_compliance:a.clark` clears the kill switch with documented rationale, appending `KILL_SWITCH_CLEARED` to the immutable audit trail. Fresh order `DRILL-RECOVER-001` subsequently evaluates to `PASS`.

---

## Limitations & Reference Material

- **Prototype Only:** Not wired to any live venue, broker gateway, or market-data vendor.
- **Regulatory Non-Certification:** Rules reference selected themes from the [FCA Multi-Firm Review: Algorithmic Trading Controls — High-Level Observations](https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations), but applicability to any firm requires independent legal and compliance review.
- **Single-Currency Scope:** The example policy catalogue enforces `GBP` only; multi-currency FX conversion is out of scope for this prototype.
- See [docs/architecture.md](docs/architecture.md), [docs/assumptions_and_scope.md](docs/assumptions_and_scope.md), [docs/runbook.md](docs/runbook.md), and [docs/implementation_notes.md](docs/implementation_notes.md) for full details.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions_and_scope.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/ai-trading-compliance-agent.yml)
