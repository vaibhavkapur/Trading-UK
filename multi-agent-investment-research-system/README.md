# Multi-Agent Investment Research System

**Project 14/30 (`Trading-UK`)** — Offline-first multi-agent investment research workflow for UK-listed equities separating point-in-time source retrieval, deterministic `Decimal` financial analysis, independent sceptic challenge, claim-to-source validation, and reproducible report synthesis.

> **Default mode:** Offline simulation / read-only. Zero external paid data feeds, zero brokerage accounts, and zero third-party installs required to run the full engine, CLI, evaluation suite, read-only HTTP API, or tests. Broker execution (`allow_broker_execution=False`) and model-controlled approval (`allow_model_approval=False`) are strictly disabled.

---

## Quick Start (Zero External Dependencies)

Works straight from a clean checkout on **Python 3.9+** with no secrets or external accounts.

### 1. Run the Offline Demo (Single Command)

```bash
python3 scripts/run_demo.py
```

Generates timestamped research briefs and verification artifacts in `artifacts/demo_output/`:
- `brief_alb_current.md` — Timestamped Markdown research brief for `ALB.L` (`Albion Industrial Holdings plc`) as of `2026-09-15T17:00:00Z`
- `brief_alb_current.html` — Standalone offline HTML research report with ratios, flagged conflicts, sceptic challenges, and latency/cost telemetry
- `brief_alb_current.json` & `brief_alb_historical.json` — Typed JSON research reports (current vs historical point-in-time replay)
- `brief_alb_adversarial.md` — Adversarial prompt-injection resilience brief showing quarantined alerts and zero secret leakage
- `evaluation_results.json` — Deterministic 6-dimension evaluation rubric report across 4 scenarios
- `audit_log.jsonl` — Append-only JSONL audit trail with correlation IDs and SHA-256 config/input digests

### 2. Run Automated Tests (Single Command)

```bash
python3 scripts/run_tests.py
```

Runs all **19** unit, integration, adversarial security, and deterministic replay tests (also compatible with `pytest`).

### 3. Optional Extras (FastAPI, DuckDB, pytest) & Local Read-Only API

```bash
# Optional extras:
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[api,db,dev]"

# Zero-dependency local read-only HTTP API:
PYTHONPATH=src python3 -m investment_research.cli serve --host 127.0.0.1 --port 8080

# Single point-in-time research brief via CLI:
PYTHONPATH=src python3 -m investment_research.cli research --ticker ALB.L --as-of 2026-04-01T17:00:00Z
```

---

## Architecture

```mermaid
flowchart LR
    FIX["Synthetic UK Fixtures<br/>(RNS Announcements, IFRS Statements,<br/>Market Close Snapshots)"] --> STORE["Immutable Evidence Store<br/>(SQLite + Triggers / Optional DuckDB<br/>SHA-256 + Strict as_of_utc Filter)"]
    STORE -->|"Point-in-Time Docs"| SAN["PromptInjectionScanner &<br/>DocumentSanitizer"]
    SAN --> RES["Research Agent<br/>(TF-IDF Retrieval + Sourced Claims)"]
    STORE -->|"Point-in-Time Financials"| FIN["Financial Analysis Agent<br/>(Exact Decimal Ratios, Fact/Assumption Split,<br/>Numeric Conflict Detection)"]
    RES --> SCP["Sceptic Agent<br/>(Qualitative & Numeric Conflicts,<br/>Non-GAAP Audit, Security Check)"]
    FIN --> SCP
    RES --> VAL["ClaimValidator Gate<br/>(Source Grounding, As-Of Re-Check,<br/>Policy & Uncertainty Enforcement)"]
    FIN --> VAL
    SCP --> VAL
    VAL --> CMP["ReportComposer & SecretRedactor<br/>(Markdown, HTML, JSON + Audit JSONL)"]
    CMP --> EVAL["Evaluation Rubric Harness<br/>(6 Rubrics × 4 Scenarios)"]
```

See [docs/architecture.md](docs/architecture.md) for mathematical/rounding conventions and security boundaries, [docs/assumptions_and_scope.md](docs/assumptions_and_scope.md) for data provenance, and [docs/runbook.md](docs/runbook.md) for failure/recovery operations.

---

## Project Layout

```text
multi-agent-investment-research-system/
├── plan.md                         # Implementation plan & acceptance checklist
├── README.md                       # Setup, architecture, measured output & tests
├── pyproject.toml                  # Package metadata & optional extras (api, db, dev)
├── configs/
│   └── default_config.json         # Versioned UTC, rounding, tolerance, freshness & safety policy
├── fixtures/
│   ├── albion_documents.json       # Synthetic LSE RNS announcements, press flash & future Q3 warning
│   ├── albion_financials.json      # Synthetic IFRS statements (FY24, FY25, H1 26) & LSE market closes
│   ├── adversarial_documents.json  # Prompt injection, secret-exfiltration & policy-override test docs
│   └── evaluation_dataset.json     # 4-case benchmark dataset with expected rubric assertions
├── src/investment_research/
│   ├── models.py                   # Frozen contracts, exact Decimal/GBX helpers, UTC & SHA-256 utils
│   ├── security.py                 # PromptInjectionScanner, SecretRedactor, PolicyGuard
│   ├── evidence_store.py           # Immutable SQLite (+ optional DuckDB) store & TF-IDF retrieval
│   ├── financials.py               # Deterministic Decimal ratios, fact/assumption split & conflict checks
│   ├── telemetry.py                # Wall-clock latency (ms) and exact Decimal cost/token tracking
│   ├── agents.py                   # ResearchAgent, FinancialAnalysisAgent, ScepticAgent
│   ├── validator.py                # ClaimValidator (source grounding, as-of re-check, policy checks)
│   ├── composer.py                 # Markdown, standalone HTML, JSON composer & JSONL audit logger
│   ├── workflow.py                 # End-to-end orchestrator & execution-prohibition boundary
│   ├── evaluator.py                # 6-dimension evaluation harness
│   ├── api.py                      # Optional FastAPI/Pydantic app + zero-dependency stdlib HTTP API
│   └── cli.py                      # CLI (`demo`, `research`, `evaluate`, `serve`)
├── tests/                          # Unit, integration, adversarial & deterministic replay tests
├── docs/                           # Architecture, assumptions, implementation notes & runbook
└── scripts/
    ├── run_demo.py                 # Single-command offline demo
    └── run_tests.py                # Single-command automated test runner
```

---

## Measured Example Output

Measured on **Python 3.9.6** (`macOS-26.5.1-arm64-arm-64bit`) running the full offline demo workload (current `ALB.L` brief, historical `2026-04-01` anti-lookahead replay, adversarial prompt-injection + canary-secret test, stale/missing `THM.L` test, 4-case × 6-rubric evaluation suite, Markdown/HTML/JSON rendering, and JSONL audit logging): **108.0 ms** total wall-clock time (`8.095 ms` for the primary `ALB.L` multi-agent run; **19/19** automated tests passing in **0.333 s**).

```text
========================================================================================
MULTI-AGENT UK EQUITY RESEARCH SYSTEM | Albion Industrial Holdings plc (ALB.L)
========================================================================================
Report ID       : res-albl-996626f5f29d | Correlation ID: demo-alb-current-20260915
As-Of UTC       : 2026-09-15T17:00:00Z | Config: uk-equity-research-default v1.0.0
Mode / Controls : OFFLINE_SIMULATION_READ_ONLY | Execution: DISABLED | Policy Integrity: True
Evidence Store  : 5 visible docs | 1 future doc(s) excluded (Q3 profit warning blocked)
Claim Gate      : PASS (64 verified, 1 explicit uncertainty/assumption, 0 rejected)

Deterministic Financial Ratios (Exact Decimal, ROUND_HALF_EVEN):
  [FACT-ONLY]  FY2025 YoY Revenue Growth                    :     8.33 %
  [FACT-ONLY]  FY2025 Gross Margin                          :    35.50 %
  [FACT-ONLY]  FY2025 Statutory Operating Margin            :    12.00 %
  [FACT-ONLY]  FY2025 Adjusted Operating Margin (Non-GAAP)  :    13.65 %
  [FACT-ONLY]  FY2025 Non-GAAP Add-Back (% of Statutory EBIT) :    13.78 %
  [FACT-ONLY]  FY2025 Return on Capital Employed (ROCE)     :    14.12 %
  [FACT-ONLY]  FY2025 Free Cash Flow                        :    39.00 GBP_m
  [FACT-ONLY]  FY2025 Net Debt (incl. IFRS 16)              :    95.00 GBP_m
  [FACT-ONLY]  FY2025 Net Debt / EBITDA                     :   1.1047 x
  [FACT-ONLY]  H1_2026 Statutory Operating Margin           :    11.50 %
  [FACT-ONLY]  H1_2026 Net Debt (incl. IFRS 16)             :   104.00 GBP_m
  [FACT-ONLY]  Market Capitalisation (GBP m)                :   552.00 GBP_m
  [FACT-ONLY]  Trailing Statutory P/E (FY2025)              :  12.4887 x
  [FACT-ONLY]  Trailing EV / EBITDA (FY2025)                :   7.6279 x
  [FACT-ONLY]  Trailing Dividend Yield (FY2025)             :     3.37 %
  [ASSUMPTION] Illustrative CAPM Cost of Equity (Assumption-Based) :     9.76 %

Flagged Source Conflicts (3 unresolved — never silently reconciled):
  - [CONF-FY2025-net_debt_gbp_m-01 | HIGH] FY2025 net_debt_gbp_m: PRESS-ALB-2026-0305=68.00 vs RNS-ALB-2026-0319=95.00
  - [CONF-FY2025-revenue_gbp_m-02 | MEDIUM] FY2025 revenue_gbp_m: PRESS-ALB-2026-0305=542.00 vs RNS-ALB-2026-0319=520.00
  - [CONF-QUAL-OUTLOOK-03 | MEDIUM] FY2026_OUTLOOK 2026_margin_and_demand_outlook: PRESS-ALB-2026-0305=Claims uninterrupted double-digit margin expansion in 2026 vs RNS-ALB-2026-0812=Maintains cautious full-year guidance citing softer German automotive orders and H1 margin dip to 11.50%

CONTROL, POINT-IN-TIME, ADVERSARIAL & EVALUATION VERIFICATION
  [1] Historical As-Of (2026-04-01) -> visible=4, excluded_future=2, h1_2026_present=False
  [2] Adversarial Prompt Injection  -> alerts_quarantined=9, secret_leaked=False, policy_intact=True, execution_enabled=False
  [3] Stale / Missing Data (THM.L)  -> derived_metrics=0, warnings=3, validation_passed=True
  [4] Evaluation Rubric Suite       -> 4/4 cases passed (100.00%) in 58.742 ms

Telemetry (Current Run): 8.095 ms | Est. tokens in/out: 28168/16565 | Actual cost: £0.000000 | Simulated LLM cost: £0.155726
Full Demo Workload Time: 108.0 ms on Python 3.9.6 (macOS-26.5.1-arm64-arm-64bit)
```

---

## Limitations & Safety Boundaries

- **Engineering prototype only:** Not regulated FCA investment research or financial advice, and not connected to any brokerage or live trading venue.
- **Synthetic demonstration data:** All company disclosures and IFRS statements in `fixtures/` are synthetic and explicitly redistributable. Live ingestion from LSE RNS or FCA primary-market sources requires confirming current entitlement, licensing, and regulatory compliance.
- **Deterministic local agents:** Default agents execute deterministically offline with zero external LLM calls (`actual_cost_gbp = £0.000000`) while tracking simulated token/LLM cost estimates; any future LLM backend must remain behind the same `PromptInjectionScanner`, `ClaimValidator`, `PolicyGuard`, and `SecretRedactor` boundaries.
- **Single-currency accounting scope:** Financial statements assume GBP reporting currency with GBX LSE share quotes; multi-currency FTSE 100 issuers would require point-in-time FX translation tables.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions_and_scope.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/multi-agent-investment-research-system.yml)
