# ADR 0001 — Modular Python Application, Not 30 Services

**Status:** accepted · **Date:** 2026-11-29

## Context
The flagship coordinates 30 sibling projects (24 Python, 4 TypeScript MCP servers, 2 Rust tools). The plan
forbids rewriting them, forcing one language, or deploying 30 microservices, and asks for a message broker or
distributed deployment only when a measured need justifies it.

## Decision
One Python package (`uk_trading`) with explicit internal boundaries:
`domain` (contracts) → `persistence` (durable state) → `services` (ledger, policy, approval, OMS, execution,
post-trade) → `agents`/`workflows` (orchestration) → `api` (FastAPI). Sibling code is reached only through
`integrations/*` adapters. Events are in-process and typed, with a durable transactional outbox for replay.

## Consequences
- The privileged execution boundary is an in-process service, not an HTTP route an agent or browser could reach.
- No fault isolation between subsystems; a crash takes the process down. Recovery is by durable state + replay,
  which is tested (C13).
- If a measured need appears (fan-out, throughput, isolation), the outbox is the seam for an external bus.
