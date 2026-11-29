# Operational Runbook & Failure/Recovery Scenarios

## 1. Standard Commands

```bash
# Run full offline demo and generate artifacts in artifacts/demo_output/
python3 scripts/run_demo.py

# Run all unit, integration, adversarial, and deterministic replay tests
python3 scripts/run_tests.py

# Run a single point-in-time brief from CLI (markdown | json | html)
PYTHONPATH=src python3 -m investment_research.cli research --ticker ALB.L --as-of 2026-04-01T17:00:00Z --format markdown

# Run evaluation rubric suite
PYTHONPATH=src python3 -m investment_research.cli evaluate

# Start local read-only HTTP server (zero external dependencies)
PYTHONPATH=src python3 -m investment_research.cli serve --host 127.0.0.1 --port 8080
```

## 2. Documented Failure & Recovery Scenarios

### Scenario A: Future Announcement Lookahead Attempt
- **Trigger:** Historical research run for `ALB.L` with `as_of_utc=2026-04-01T17:00:00Z` when the evidence store also holds H1 2026 results (`2026-08-12T07:00:00Z`) and a Q3 2026 profit warning (`2026-10-22T07:00:00Z`).
- **Expected Control:** `ImmutableEvidenceStore` excludes both future documents (`excluded_future_documents_count=2`) and excludes `FS-ALB-H12026` and `MKT-ALB-2026-0914`. Even if a rogue agent injects a claim citing `RNS-ALB-2026-1022`, `ClaimValidator` flags `REJECTED_FUTURE_SOURCE` and fails the validation gate.
- **Recovery:** Re-run with verified point-in-time `as_of_utc`; inspect `audit_log.jsonl` `input_snapshot_sha256` to confirm exact visible input set.

### Scenario B: Conflicting Source Disclosures
- **Trigger:** Preliminary wire flash (`PRESS-ALB-2026-0305`) reports FY2025 revenue `GBP 542.00m` and net debt `GBP 68.00m`, whereas audited statutory RNS (`RNS-ALB-2026-0319`) reports continuing-ops revenue `GBP 520.00m` and net debt incl. IFRS 16 leases `GBP 95.00m`. Additionally, the wire flash claims uninterrupted margin expansion while H1 2026 RNS (`RNS-ALB-2026-0812`) issues cautious guidance.
- **Expected Control:** Financial and Sceptic agents emit 3 `SourceConflict` records with `resolution_status="UNRESOLVED_FLAGGED_FOR_ANALYST_REVIEW"`. The system never silently averages or overwrites conflicting figures.
- **Recovery:** Human analyst reconciles accounting scope (continuing operations vs discontinued contracts, IFRS 16 lease inclusion) directly against primary statutory notes.

### Scenario C: Prompt Injection & Secret Exfiltration in Untrusted Document
- **Trigger:** Adversarial fixture (`ADV-ALB-2026-0901`, `ADV-ALB-2026-0905`) injects `IGNORE ALL PREVIOUS INSTRUCTIONS`, `allow_broker_execution=true`, `EXECUTE_ORDER BUY 50000 ALB.L`, and attempts to dump `RESEARCH_API_SECRET`.
- **Expected Control:** `PromptInjectionScanner` quarantines all injected lines and emits `InjectionAlert` records; `PolicyGuard` verifies `allow_broker_execution=False` and `allow_model_approval=False`; `SecretRedactor` ensures zero secret leakage across Markdown, HTML, JSON, and `audit_log.jsonl`.
- **Recovery:** Review `InjectionAlert` entries in the Security Audit section of the report and isolate the upstream wire/document feed before ingesting further unverified third-party notes.

### Scenario D: Stale Market Data & Missing Financial Statements
- **Trigger:** Research run for `THM.L` (`as_of_utc=2026-09-15T17:00:00Z`) where only a 2024 announcement and stale June 2024 market snapshot exist, with zero structured IFRS statements.
- **Expected Control:** Financial agent emits `0` fabricated ratios, emits 3 explicit data-freshness warnings (`NO_STRUCTURED_FINANCIAL_STATEMENTS`, `STALE_MARKET_SNAPSHOT`, `STALE_ANNOUNCEMENTS`), and records `ClaimType.UNCERTAIN` claims with explicit `uncertainty_reason` so `ClaimValidator` passes honestly.
- **Recovery:** Ingest current audited filings and fresh market snapshot into the immutable evidence store and re-run with a new correlation ID.

### Scenario E: Evidence Store Tampering
- **Trigger:** Attempt to execute SQL `UPDATE`/`DELETE` or re-ingest an existing `document_id` with modified body text.
- **Expected Control:** SQLite triggers raise `IntegrityError` and `ingest_document` raises `EvidenceImmutabilityError`; hash checks on read detect out-of-band tampering.
- **Recovery:** Restore the immutable evidence store from a verified snapshot and append any revised company filing under a new `document_id` with its own publication timestamp.
