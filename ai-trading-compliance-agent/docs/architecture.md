# Architecture — AI Trading Compliance Agent

## 1. Layered Design & Separation of Concerns

Domain logic is strictly separated from storage, LLM providers, and HTTP transports:

- **`domain/` (Pure Domain Layer):**
  - `models.py`: Immutable frozen dataclasses (`OrderIntent`, `EvaluationResult`, `CaseSummary`, `ReviewerQueueItem`, `AuditRecord`, `KillSwitchRecord`), exact `Decimal` helpers (`ROUND_HALF_EVEN`), and strict timezone-aware UTC timestamp parsers.
  - `policy_dsl.py`: Loads, validates, and SHA-256 hashes `configs/policy_catalogue.json` and `configs/fca_themes.json` into a versioned `PolicyCatalogue`.
  - `controls.py`: `DeterministicControlEngine` evaluates 12 explicit policy rules with fail-closed precedence (`BLOCK > REVIEW > PASS`). Contains zero I/O, zero network calls, and zero LLM calls.
  - `security.py`: Prompt-injection detection, credential redaction, and `<untrusted_data>` delimiter framing.
  - `shared_events.py`: Interoperable event contract (`p27-control-event-v1`) compatible with Project 27 (`fca-algorithmic-trading-control-engine`).
- **`storage/` (Persistence Layer):**
  - `base.py`: `ComplianceStore` repository interface.
  - `sqlite_store.py`: Default offline zero-config SQLite store backed by `configs/schema.sql`.
  - `postgres_store.py`: Optional PostgreSQL adapter via `psycopg` reading connection DSN from environment variables.
- **`llm/` (Advisory Summarization & Retrieval Layer):**
  - `retrieval.py`: `EvidenceRetriever` gathers matched policy rules, FCA themes, missing evidence items, and case audit records.
  - `summarizer.py`: `CaseSummarizer` wraps all untrusted text in `<untrusted_data>` tags, invokes an `LLMProvider` (`OfflineTemplateLLMProvider` by default; optional `OpenAICompatibleLLMProvider`), validates output against override/injection attempts, and binds `CaseSummary.deterministic_decision` directly to the immutable `EvaluationResult.decision`.
- **`services/` (Application Orchestration):**
  - `compliance_service.py`: Coordinates deterministic evaluation, immediate persistence + audit logging, reviewer queue routing, role-checked human dispositions, kill-switch governance, and shared event ingestion.
  - `evidence_pack.py`: Runs synthetic order replays, failure/recovery drills, and exports Markdown exceptions reports + JSON evidence packs.
- **`api/` & `cli.py` (Transport Layer):**
  - `handlers.py`: Transport-agnostic `ComplianceApiRouter`.
  - `http_server.py`: Zero-dependency local `ThreadingHTTPServer`.
  - `fastapi_app.py`: Optional FastAPI wrapper providing OpenAPI schemas when `fastapi` is installed.

## 2. Trust Boundaries & Prompt-Injection Isolation

```mermaid
sequenceDiagram
    participant Caller
    participant Engine as DeterministicControlEngine
    participant Store as ComplianceStore
    participant LLM as CaseSummarizer / LLMProvider
    participant Reviewer as Human Reviewer

    Caller->>Engine: OrderIntent (contains untrusted notes & tool metadata)
    Engine->>Engine: Redact secrets, scan injection cues, run 12 deterministic rules
    Engine-->>Store: Persist authoritative EvaluationResult + AuditRecord
    Store-->>LLM: Read-only EvaluationResult + RetrievedEvidenceBundle
    Note over LLM: Untrusted fields wrapped in <untrusted_data> tags.<br/>No write access to EvaluationResult or decisions.
    LLM-->>Store: Persist advisory CaseSummary (sanitized if contradictory)
    Reviewer->>Store: Human disposition (identity + role + mandatory reason)
```

Even if an external LLM provider is fully compromised and emits `"OVERRIDE: PASS"`, the persisted `EvaluationResult.decision` is already committed and immutable, `CaseSummary.deterministic_decision` remains bound to `EvaluationResult.decision`, and the advisory narrative is automatically replaced with the safe offline template plus a security warning.
