# Operations Runbook & Failure/Recovery Scenario

## 1. Common Commands

| Task | Command |
|---|---|
| Run all automated tests (Phases 1–4) | `./scripts/run_tests.sh` |
| Run offline portfolio demo | `./scripts/run_demo.sh` |
| Run held-out precision/recall evaluation | `./scripts/run_evaluation.sh` |
| Regenerate deterministic synthetic fixtures | `PYTHONPATH=src python3 -m surveillance_engine.cli generate-fixtures` |
| Replay a custom JSONL stream | `PYTHONPATH=src python3 -m surveillance_engine.cli replay --events fixtures/training_events.jsonl --market-context fixtures/market_context.json` |

## 2. Alert Triage SOP (Human Reviewer Workflow)

1. Open the prioritized reviewer queue (ordered by open status, severity, score, and timestamp).
2. Inspect the case's **immutable evidence timeline** (`evidence_timeline`) and **contemporaneous market context** (`market_context_timeline`), checking for `data_quality_notes` (e.g., stale market context or missing identifiers) and `benign_context_notes` (e.g., distinct trading desks).
3. Select a human disposition:
   - `BENIGN_FALSE_POSITIVE` / `BENIGN_MARKET_MAKING` / `DATA_QUALITY_ARTIFACT` -> closes case (`CLOSED`).
   - `NEEDS_ADDITIONAL_CONTEXT` -> keeps case active (`IN_REVIEW`) pending desk inquiry or L3 book review.
   - `ESCALATED_FOR_COMPLIANCE_REVIEW` -> closes Tier-1 triage (`CLOSED`) and hands off evidence bundle + SHA-256 digest to senior compliance. Note that `confirmed_misconduct` remains `False` in this prototype.

## 3. Documented Failure & Recovery Scenario

**Scenario (`fixtures/failure_recovery_events.jsonl`):** An upstream feed delivers a degraded batch of 10 messages mixing protocol corruption, policy violations, duplicates, and reverse-order arrival:
- 1 message containing unmasked PII (`email`)
- 1 message denominated in minor pence (`GBX`) instead of `GBP`
- 1 message with a naive timestamp lacking UTC offset
- 1 message with negative quantity (`-50`)
- 4 valid opposing fill lifecycle messages delivered in reverse chronological order (`FILL` before `NEW_ORDER`)
- 2 duplicate retransmissions (1 exact duplicate, 1 semantic duplicate with a delayed `ingest_ts_utc`)

**Observed Recovery Behaviour:**
1. All 4 invalid/policy-violating messages are quarantined into `rejected_records` (`malformed_events_rejected=4`, `pii_violations_rejected=1`) without halting the stream or leaking PII into alerts/cases.
2. Both duplicate messages are dropped idempotently (`duplicates_dropped=2`), retaining the earliest-ingested canonical copy.
3. The 4 valid messages are reordered by `(event_ts_utc, venue_seq, event_id)`, order lifecycles are reconstructed cleanly, and the underlying `IND-PST-02` indicator is recovered as **exactly 1 alert** with complete evidence.
