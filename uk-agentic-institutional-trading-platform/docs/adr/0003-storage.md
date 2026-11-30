# ADR 0003 — Durable Storage: SQLite by Default, PostgreSQL for Transactional Proof

**Status:** accepted · **Date:** 2026-11-29

## Context
The plan calls for PostgreSQL with migrations and a transactional outbox, "lightweight test storage where
semantics allow", a clean-checkout offline demo with no services, and says an in-memory database must not be
used to prove transactional guarantees.

## Decision
- One portable SQL schema (`backend/migrations/*.sql`) executed through SQLAlchemy Core.
- **Default profile:** a file-backed SQLite database (WAL, `synchronous=FULL`, `BEGIN IMMEDIATE` write
  transactions). It needs no service, is durable across restarts and has real transactions.
- **PostgreSQL profile:** same schema and code via `UKT_DATABASE_URL`; `make integration-test` starts a pinned
  PostgreSQL container and runs the concurrency/transaction tests against it.
- Amounts that must be compared atomically inside SQL (limit reservations) are stored as `BIGINT` pence so the
  arithmetic is exact in both engines. All other amounts are decimal strings.
- Dialect-specific migration files (`NNNN_name.<dialect>.sql`) add append-only triggers for `events`,
  `journal_entries` and `audit_events`.

## Consequences
- SQLite serialises writers; it proves atomicity and idempotency but not row-level concurrency behaviour.
  Concurrency claims are therefore made only for tests that ran on PostgreSQL, and the verification report
  records whether they ran.
- Append-only triggers are defence in depth, not tamper-proof storage: a database owner can remove them.
