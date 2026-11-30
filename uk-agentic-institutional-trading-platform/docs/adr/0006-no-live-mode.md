# ADR 0006 — There Is No Live Mode

**Status:** accepted · **Date:** 2026-11-29

## Decision
`OFFLINE_SIMULATION` is the only value of the `Mode` enum. `Settings` rejects any other value at construction,
every event envelope and proposal carries the mode, and the execution service re-checks it at the final boundary.
No adapter constructs a sibling's demo/live transport; only offline simulators and mock paths are used. There is
no configuration switch, flag or environment variable that enables external execution.

Optional read-only/demo broker connectivity is **not implemented**. If it is ever added it must run as a separate
process with its own environment, host allowlist and credentials, and remain outside the default runtime.

## Consequences
- "Fixture-verified" is the highest integration status this release can report.
- The offline containers run with `network_mode: none`; a test asserts that outbound connections fail.
