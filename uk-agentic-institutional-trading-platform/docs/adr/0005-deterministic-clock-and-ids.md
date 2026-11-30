# ADR 0005 — Scenario Clock and Seeded Identifiers

**Status:** accepted · **Date:** 2026-11-29

## Decision
Timestamps recorded by the platform come from a scenario clock (start time from `configs/offline.yaml`, advanced
in fixed 250 ms ticks) and identifiers are `sha256(seed | kind | counter)` prefixes. Both counters live in the
`counters` table, so they survive restarts and advance inside the transaction that uses them.

## Consequences
- Running the same scenario on a fresh database yields byte-identical events, hashes and reports (C23).
- Approval nonces are therefore predictable from the seed. That is acceptable for an offline simulation whose
  threat model is workflow integrity, and unacceptable for any deployed system; see `docs/threat_model.md`.
- Wall-clock time is used only for dev session expiry and benchmark timing, never in canonical records.
