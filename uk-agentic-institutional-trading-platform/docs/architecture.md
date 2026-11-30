# Architecture

Project 31 is one Python application that coordinates the 30 Trading-UK sibling projects into a single
research-to-execution workflow. It runs offline on synthetic fixtures; there is no live mode
([ADR 0006](adr/0006-no-live-mode.md)).

## 1. Components and Boundaries

```mermaid
flowchart TD
    UI[Web terminal<br/>React, 14 modules] -->|bearer session, /v1| API[FastAPI application API]
    API --> WF[Workflow orchestrator<br/>deterministic state machine]
    WF --> AG[Agent team<br/>10 bounded roles, typed outputs]
    AG --> TOOLS[Read-only tool registry]
    WF --> BUILD[Proposal builder]
    BUILD --> POLICY[Policy service]
    API --> APPROVAL[Approval service<br/>independent, hash-bound, one-use]
    APPROVAL -->|in-process only| EXEC[Execution service<br/>privileged boundary]
    EXEC --> POLICY
    EXEC --> OMS[Paper OMS]
    OMS --> EVENTS[(events + outbox)]
    EVENTS --> LEDGER[Ledger service]
    EVENTS --> RES[Reservations]
    EVENTS --> TCA[TCA service]
    EVENTS --> SURV[Surveillance service]
    POLICY --> AUDIT[(hash-chained audit)]
    APPROVAL --> AUDIT
    EXEC --> AUDIT
    subgraph Sibling adapters
        A1[Brokers 1-5, gateway 6]
        A2[MCP research 7-11]
        A3[Agentic 12-15]
        A4[Research 16-19, 21]
        A5[Analytics 20, 22, 23]
        A6[Ledger 24, risk 28]
        A7[FIX 25, TCA 26, policy gate 27, router 29, surveillance 30]
    end
    TOOLS --> A2 & A3 & A4 & A5 & A6
    POLICY --> A7
    EXEC --> A1 & A7
    LEDGER --> A6
    TCA --> A7
    SURV --> A7
```

| Package | Owns | Must not |
|---|---|---|
| `domain` | Contracts, errors, units, hashing, calendar | Import anything else in the package |
| `persistence` | Engine, migrations, events + outbox, documents, audit chain | Contain business rules |
| `integrations` | One adapter per sibling; bounded subprocess and MCP stdio clients | Re-implement sibling logic or open network transports |
| `services` | Market data, ledger, policy, approvals, OMS, execution, post-trade, research jobs, security | Call agents |
| `agents` | Read-only tools, ten roles, typed outputs, model-provider validation | Write to ledger, limits, approvals or orders (no such tool exists) |
| `workflows` | Orchestrator, demonstration scenarios, evaluation, benchmarks | Bypass services |
| `api` | HTTP surface, authentication, request validation | Execute orders (no route does) |
| `platform.py` | Composition root: the only place that wires everything | — |

Authoritative state: the **OMS** owns the order lifecycle; the **ledger** (sibling 24 through the adapter, journal
persisted by the flagship) owns accounting; the **policy service** (sibling 27 plus flagship portfolio checks) owns
decisions and reservations; the **orchestrator** owns only workflow records.

## 2. The Execution Path

1. **Proposal.** `ProposalBuilder.build` fixes the legs, snapshot id and hash, policy version, evidence ids,
   estimated costs (from the broker simulator and router) and a routing envelope (eligible venues/brokers, quantity,
   notional, cost and price bounds, expiry). The body is stored once and never updated.
2. **Policy.** `PolicyService.evaluate` lists every rule it evaluated: bindings (mode, expiry, policy version,
   snapshot, envelope), kill switch, valuation completeness, risk inputs, then per leg the sibling control engine's
   rules (state gate, strategy approval, order economics, restricted list, quote freshness, size, notional, price
   collar, message rate, gross exposure) and the flagship's (units, executable product, tick/lot, envelope, broker
   capability, cash buffer or position, concentration), then risk-model coverage. Any failure or error is a DENY.
3. **Approval.** An authenticated human approver who is not the proposer approves the exact hash. A one-use
   nonce is created; it never leaves the server.
4. **Command (one transaction).** Idempotency key → proposal reload and re-hash → mode → kill switch → approval
   verified and nonce consumed → fresh policy evaluation → atomic notional and cash reservations → orders created
   with persistent client order ids → command recorded → events and outbox rows. Any exception rolls all of it back.
5. **Submit.** Kill switch re-checked at the final boundary → router (Rust) plans a route inside the envelope →
   broker chosen from the envelope by capability → send attempt recorded → broker simulator prices the fills and
   fees → FIX simulator carries the order lifecycle → the two must agree → the venue-side record is written →
   reports applied one transaction each.
6. **Post-trade consumers** (outbox, idempotent): ledger posting, reservation consumption/release, TCA,
   surveillance. Then reconciliation compares OMS, venue record and the broker's normalised status.

An error after the send attempt is recorded makes the order `UNKNOWN`: reservations stay, nothing is resent, and
only reconciliation can move it.

## 3. Data Flow and Determinism

- One market snapshot and one scenario clock per run (`fixtures/market-data`, `configs/offline.yaml`).
- Every state change appends an event and an outbox row in the same transaction; consumers are idempotent
  ([ADR 0004](adr/0004-events-outbox-idempotency.md)).
- Identifiers and timestamps come from persisted counters ([ADR 0005](adr/0005-deterministic-clock-and-ids.md)),
  so the golden path replays to identical hashes on a fresh database.

## 4. Deployment Topology

| Profile | Processes | Storage | Network |
|---|---|---|---|
| Default (`make demo`, `make up`) | One Python process; Vite dev server for the terminal; child processes for the Rust tools and MCP servers | SQLite file under `var/` | Loopback only; in-process egress guard |
| Containers (`docker-compose.yml`) | `gateway` (nginx + built terminal), `backend`, `postgres` | PostgreSQL volume | `backend` and `postgres` on an internal-only network; only `gateway` publishes a loopback port |
| CI (`../.github/workflows/uk-agentic-institutional-trading-platform.yml`) | GitHub Actions jobs | PostgreSQL service container | Runner network for installs only |

No message broker, no separate services, no Kubernetes: nothing measured so far needs them
([ADR 0001](adr/0001-modular-monolith.md)).

## 5. Dependency Graph (Runtime)

```text
api ─► workflows ─► agents ─► services ─► integrations ─► sibling packages / Rust CLIs / MCP servers
                         └──► services ─► persistence ─► domain
```

Third-party runtime dependencies: FastAPI, Uvicorn, Pydantic, SQLAlchemy Core, PyYAML, jsonschema, and psycopg for
the PostgreSQL profile. The 24 Python siblings are stdlib-only. Pinned versions are in
`backend/requirements.lock`.

## 6. What Is Deliberately Not Here

- A real model provider. The interface, validation and fallback exist and are tested with scripted outputs.
- Broker, venue or market-data connectivity of any kind.
- Multi-tenant audit scoping: audit records are visible to every authenticated human role in this single-tenant
  demo.
- Derivatives, gilts or FX in the execution path: the sibling ledger and control engine do not model them, so
  they are analysed, not executed.
