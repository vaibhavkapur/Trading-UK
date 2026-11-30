# ADR 0004 — Event Envelope, Transactional Outbox and Idempotent Consumers

**Status:** accepted · **Date:** 2026-11-29

## Decision
- Every state change appends an `EventEnvelope` (`schema_version`, `event_id`, `event_type`, `aggregate_id`,
  `aggregate_version`, `occurred_at`, `recorded_at`, `correlation_id`, `causation_id`, `mode`, payload) **in the
  same transaction** as the state change and an `outbox` row.
- Ordering is per aggregate (`UNIQUE (aggregate_id, aggregate_version)`); no global order is assumed.
- The dispatcher delivers at least once. Each `(consumer, event)` is handled in one transaction together with an
  `inbox` row, so redelivery is skipped. Consumers also carry natural idempotency keys
  (`journal_entries.posting_id`, `fills.exec_id`, `surveillance_cases (rule_id, evidence_hash)`).

## Consequences
- This is application-level idempotency. It is **not** network-level exactly-once delivery and is never
  described as such.
- A crash between a commit and outbox delivery leaves the event pending; restart drains it (C13).
- A consumer that fails rolls back its own work and leaves the event pending for retry.
