# Architecture — Multi-Agent Investment Research System

## 1. System Overview

The system separates UK equity research into five isolated stages so that untrusted source text, deterministic financial arithmetic, adversarial challenge, claim verification, and report composition never share mutable state or bypass safety controls.

```mermaid
flowchart LR
    FIX["Permitted / Synthetic Fixtures<br/>(RNS Announcements, IFRS Statements,<br/>Market Snapshots)"] --> STORE["Immutable Evidence Store<br/>(SQLite + Triggers / Optional DuckDB<br/>SHA-256 + Strict as_of_utc Filter)"]
    STORE -->|"Point-in-Time Docs"| SAN["PromptInjectionScanner &<br/>DocumentSanitizer"]
    SAN --> RES["Research Agent<br/>(TF-IDF Retrieval + Qualitative Claims)"]
    STORE -->|"Point-in-Time Statements<br/>& Market Close"| FIN["Financial Analysis Agent<br/>(Exact Decimal Ratios +<br/>Fact/Assumption Split + Numeric Conflicts)"]
    RES --> SCP["Sceptic Agent<br/>(Qualitative & Numeric Conflicts,<br/>Non-GAAP Audit, Security Check)"]
    FIN --> SCP
    RES --> VAL["ClaimValidator Gate<br/>(Source Grounding, As-Of Re-Check,<br/>Uncertainty & Policy Verification)"]
    FIN --> VAL
    SCP --> VAL
    VAL --> CMP["ReportComposer & SecretRedactor<br/>(Markdown, HTML, JSON + Audit JSONL)"]
    CMP --> EVAL["Evaluation Rubric Harness<br/>(6 Dimensions × 4 Scenarios)"]
```

## 2. Core Engineering Invariants

### 2.1 Immutable Point-in-Time Evidence Store (`evidence_store.py`)
- **Append-Only Persistence:** Stored in SQLite (with optional DuckDB mirror when `duckdb` is installed). Database triggers (`BEFORE UPDATE` and `BEFORE DELETE`) raise `ABORT` on any mutation attempt.
- **Content Hashing:** Every ingested `SourceDocument`, `FinancialStatement`, and `MarketSnapshot` is canonically serialized (`sort_keys=True`) and hashed with SHA-256. Re-inserting an existing ID with altered content raises `EvidenceImmutabilityError`. Every read re-computes and verifies the SHA-256 hash to detect tampering.
- **Anti-Lookahead (`as_of_utc`):** All queries filter strictly on `published_at_utc <= as_of_utc` in SQL and re-verify on parsed timezone-aware UTC `datetime` objects in Python. Future document contents are never returned; only an integer `excluded_future_documents_count` is exposed for audit telemetry.
- **Zero-Dependency Vector Retrieval:** Pure-Python TF-IDF cosine similarity ranks visible point-in-time documents without requiring external embedding APIs.

### 2.2 Exact Financial Arithmetic & Fact/Assumption Separation (`financials.py`)
- **Currency & Units:** UK equities trade on LSE in pence (`GBX`) while reporting accounts in millions of pounds sterling (`GBP_m`). `gbx_to_gbp` performs exact `Decimal("0.01")` scaling.
- **Rounding & Tolerances:** All monetary values and ratios use `decimal.Decimal` with explicit `ROUND_HALF_EVEN` (bankers' rounding). Documented tolerances live in `configs/default_config.json` (`currency_gbp = 0.01`, `percentage_points = 0.01`, `ratio_decimal = 0.0001`, `conflict_rel_threshold = 0.005`).
- **Segregation:**
  - `ReportedFact`: Directly traced to a point-in-time `source_id` (`IFRS_STATUTORY`, `ADJUSTED_NON_GAAP`, or `MARKET_DATA`).
  - `ExplicitAssumption`: Modelling inputs (e.g., UK risk-free rate, ERP, beta, terminal growth) stored separately with `ASSUMP-*` IDs and sensitivity notes.
  - `DerivedMetric`: Carries `source_fact_ids`, `assumption_ids`, `formula`, `tolerance`, and `uses_assumptions: bool`. Fact-only ratios never depend on assumptions.

### 2.3 Multi-Agent Separation (`agents.py`)
1. **ResearchAgent:** Consumes only sanitized point-in-time documents, extracts corporate events, risk disclosures, and management guidance as structured `Claim` objects.
2. **FinancialAnalysisAgent:** Computes deterministic ratios from point-in-time IFRS statements and market snapshots, flags numeric discrepancies across sources (>0.5% relative variance), and emits data-freshness warnings instead of fabricating ratios when statements are missing.
3. **ScepticAgent:** Challenges bullish narratives against cautious RNS disclosures, flags qualitative outlook contradictions, audits Non-GAAP add-back inflation (>=10% of statutory EBIT), checks cash conversion (<80%) and leverage trends, and audits prompt-injection alerts.

### 2.4 Claim-to-Source Validation & Security Boundaries (`validator.py`, `security.py`)
- **ClaimValidator:** Independently checks every claim across all agents:
  - Factual / derived / guidance claims MUST cite at least one visible point-in-time `source_id`.
  - Uncertain / assumption claims MUST include a non-empty `uncertainty_reason`.
  - Citations to future documents are rejected as `REJECTED_FUTURE_SOURCE`.
  - Claims containing secrets or unauthorized execution directives (`EXECUTE_ORDER`, `allow_broker_execution=true`) are rejected as `REJECTED_POLICY_VIOLATION`.
- **Untrusted Input Handling:** `PromptInjectionScanner` scans document titles and body lines for instruction overrides, policy tampering, secret exfiltration, and execution directives, quarantining offending lines before downstream claim extraction.
- **Secret Protection:** `SecretRedactor` scrubs both explicitly registered secrets and sensitive environment variable values (`*SECRET*`, `*API_KEY*`, `*TOKEN*`, etc.) from Markdown, HTML, JSON reports, and JSONL audit logs.
- **Execution Prohibition:** `SafetyPolicy` rejects `allow_broker_execution=True` (`ExecutionForbiddenError`) and `allow_model_approval=True` (`PolicyViolationError`) at construction time. HTTP endpoints reject `POST /api/v1/execute` with HTTP `403`.

## 3. Telemetry & Auditability (`telemetry.py`, `composer.py`)
- Every stage is measured via `time.perf_counter_ns()` and tracks estimated input/output tokens, actual local cost (`£0.000000`), and simulated LLM cost (`Decimal`).
- Every run records `correlation_id`, `report_id`, `config_version`, `config_sha256`, `input_snapshot_sha256`, and validation metrics to an append-only `audit_log.jsonl`.
