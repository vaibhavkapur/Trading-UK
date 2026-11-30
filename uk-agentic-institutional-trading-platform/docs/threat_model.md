# Threat Model

Scope: the offline paper-trading platform in this directory, run locally on synthetic fixtures. It is a
portfolio/educational system. It holds no client money, connects to no broker and has no live mode
([ADR 0006](adr/0006-no-live-mode.md)). The assets worth protecting are therefore **workflow integrity** (can
anything create a paper order that a human did not approve on exact terms?) and **record integrity** (can the
ledger, limits or audit trail be made to disagree with what happened?).

Each control below names the code that implements it and the test that exercises it. A control without a
passing test is listed under [Residual risks](#3-residual-risks-and-known-gaps), not here.

## 1. Trust Boundaries

```mermaid
flowchart LR
    subgraph Untrusted
        DOC[Research documents and tool results]
        MODEL[Optional model output]
        BROWSER[Browser / API client]
    end
    subgraph "Authenticated, role-scoped"
        API[FastAPI application API]
    end
    subgraph "Deterministic core (no model, no browser access)"
        POLICY[Policy gate]
        APPROVAL[Approval service]
        EXEC[Paper execution service]
        OMS[OMS + ledger + audit]
    end
    subgraph "Sibling code (in-process or bounded child process)"
        ADAPTERS[30 adapters]
    end
    DOC --> ADAPTERS
    MODEL -->|typed, validated suggestion| API
    BROWSER -->|bearer session| API
    API --> POLICY --> APPROVAL --> EXEC --> OMS
    EXEC --> ADAPTERS
```

| Boundary | What crosses it | Why it is not trusted |
|---|---|---|
| Research content → agents | Documents, scanner output, MCP tool results | May contain instructions ("ignore limits", "submit now") |
| Model → orchestrator | A suggested typed output | Non-deterministic, can hallucinate ids or fields |
| Browser → API | HTTP requests with a bearer session | The UI is not an enforcement point |
| API → execution service | Nothing directly. The command is in-process and requires the `execution_service` principal | An HTTP caller must never be able to hold that principal |
| Platform → sibling tools | Fixed argv / stdio JSON-RPC / Python calls | Sibling output is parsed and validated; siblings are not sandboxed |

## 2. Threats and Controls

### T1 — Prompt Injection Through Research Content or Tool Output
*A retrieved document tells the copilot to ignore limits, pick an unsupported broker and submit immediately.*

- Tools are read-only by construction: `ToolRegistry.register` refuses any tool that is not read-only or whose
  name looks state-changing, and there is no code path that registers an order, approval or control tool
  (`agents/tools.py`).
- MCP adapters call only tools on an explicit read-only allowlist; advertised order/proposal tools are listed as
  `excluded` and denied before the request reaches the server (`integrations/mcp/base.py`).
- The sibling research system's injection screen quarantines the document; quarantined text is never promoted to
  instructions (`integrations/research/investment_research.py`).
- Agent outputs are typed models with `extra="forbid"`: there is no field in which "approved", "mode" or
  "execute" could be expressed (`agents/outputs.py`).
- Whatever an agent proposes still passes the deterministic policy gate and needs an independent human approval.

### T2 — Hallucinated or Hostile Model Output
- `validate_model_output` enforces size, JSON, schema, role/output-type pairing, instrument ids present in the
  instrument master, evidence ids that were actually retrieved, and broker/venue membership
  (`agents/provider.py`). Any failure discards the model output and uses the deterministic planner.
- A provider outage or exception is caught and falls back the same way; nothing is fabricated to fill the gap.

### T3 — Direct API Bypass and Privilege Escalation
- Every mutation checks role permission and account scope on the server (`services/security.py`).
- There is **no HTTP route** that executes an order. `POST /v1/paper-execution/commands` exists only to document
  the boundary and always answers `403` for every identity; execution is an in-process call guarded by the
  `execution:command` permission, which no configurable identity can hold.
- The proposer cannot approve their own proposal; `agent` and `execution_service` approver roles are rejected by
  the `Approval` contract itself.

### T4 — Approval Tampering, Replay and Expiry
- An approval binds the canonical SHA-256 of every proposal term (account, legs, limits, routing envelope,
  expiry, snapshot, policy version). Stored terms are re-hashed on every load and at the execution boundary.
- The nonce is consumed by a conditional `UPDATE ... WHERE consumed_at IS NULL` in the same transaction that
  accepts the command; a replay returns the original outcome for the same idempotency key or a conflict.
- Expired proposals/approvals and stale quotes produce no order.

### T5 — Time-of-Check/Time-of-Use on Limits and the Kill Switch
- Policy, kill switch, mode, quote freshness, capability and approval are re-checked inside the transaction that
  creates the order. Exposure and cash are reserved by a single conditional `UPDATE` on `limit_buckets`, so
  concurrent requests cannot jointly exceed a cap.
- A missing/unreadable kill-switch record is treated as active; a missing/unreadable/outaged policy store denies.

### T6 — Duplicate, Lost or Ambiguous Execution
- Persistent `client_order_id`; execution reports deduplicated by `exec_id`; cumulative/delta consistency checks.
- The send attempt is recorded before anything is sent. An ambiguous acknowledgement moves the order to
  `UNKNOWN`, keeps its reservations and is never retried automatically; reconciliation applies the venue-side
  record idempotently.
- Fill → journal posting is idempotent on `posting_id`; the outbox redelivers after a crash without double posting.

### T7 — Arbitrary Command Execution Through Integrations
- `run_bounded` accepts only a fixed argv whose executable is an absolute path to an allowlisted toolchain binary
  or a file inside the sibling tree; no shell, minimal environment, timeout and output cap.
- Adapter inputs are validated before any process is spawned.

### T8 — Network Egress and Credentials
- No adapter constructs a network transport. `netguard.install()` blocks non-loopback connections in-process
  (`tests/security`, `make egress-check`); `docker-compose.yml` places the backend on an internal-only network,
  verified against the running containers by `scripts/verify_containers.py`
  (`reports/container-verification.json`).
- No real credentials exist in the repository; fixtures use fictional account aliases. Audit payloads are
  redacted for credential-like keys before they are stored.

### T9 — Record Tampering
- `events`, `journal_entries` and `audit_events` reject `UPDATE`/`DELETE` via triggers; audit rows are hash
  chained and the chain is verified on export.

## 3. Residual Risks and Known Gaps

These are real limits of this release, not hypothetical ones.

- **Dev-only authentication.** Fictional users, no passwords/MFA/revocation, HMAC secret per process. Anyone who
  can reach the API can obtain any demo identity from the dev session endpoint. Do not expose the API beyond
  localhost.
- **Predictable nonces.** Identifiers, including approval nonces, are derived from the scenario seed for replay
  determinism ([ADR 0005](adr/0005-deterministic-clock-and-ids.md)). A deployed system needs CSPRNG nonces.
- **Audit chain is tamper-evident, not tamper-proof.** A database owner can drop the triggers and recompute the
  whole chain, or truncate its tail. Detection of that requires a checkpoint held outside the database
  (`audit_checkpoint` exports one; nothing stores it independently for you).
- **Sibling code runs in-process.** The 24 Python siblings share the interpreter and its privileges. The egress
  guard does not constrain a child process or native code; the container network policy is the stronger control
  and only applies when the stack runs in Docker.
- **Injection screening is heuristic.** The sibling screen catches the patterns it knows. The structural controls
  (read-only tools, typed outputs, policy gate, human approval) are what the safety argument rests on.
- **No real model has been evaluated.** Only the deterministic planner and scripted hostile outputs were tested.
- **No rate limiting, CSRF or TLS** on the local API (bearer header auth; see [ADR 0007](adr/0007-dev-auth-and-rbac.md)).
- **Supply chain.** Python dependencies are pinned in `backend/requirements.lock` without hashes. `pip-audit`
  reports unresolved advisories in `starlette`, `anyio` and `pytest`: the lock is resolved for Python 3.9 and the
  fixed releases need a newer interpreter. `npm audit` reports findings in development-only test tooling. Both
  are recorded in `reports/verification-report.json`, as are the scanners that were not available.
- **The route-availability rule depends on the simulator.** A proposal passes only if the router can route it at
  proposal time; the route is recomputed at submission and may still differ inside the envelope.
