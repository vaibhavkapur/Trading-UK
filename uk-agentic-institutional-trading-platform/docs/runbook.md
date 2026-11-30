# Operational Runbook

For the local, offline simulation only. Nothing here connects to a broker, venue, data vendor or model provider.

## 1. Prerequisites

| Tool | Version used | Needed for |
|---|---|---|
| Python | 3.9+ (developed on 3.9.6) | Backend, the 24 Python siblings |
| Node.js / npm | 20.x / 10.x | Four TypeScript MCP servers, web terminal |
| Rust (cargo) | stable (1.99 used) | Two Rust sibling binaries (only if not already built) |
| Docker | optional | PostgreSQL integration tests, container topology |
| Trading-UK checkout | revision in `reports/baseline.json` | The 30 sibling projects |

`make setup` needs the network once (pip, npm, cargo). After that every command runs offline.

```bash
make setup
```

The siblings are found in the parent directory. Set `TRADING_UK_ROOT=/path/to/Trading-UK` only to run this
directory against a checkout somewhere else.

## 2. Start, Stop, Health

```bash
make up        # backend on 127.0.0.1:8031, terminal on 127.0.0.1:5173
make down
.venv/bin/python -m uk_trading.cli health
```

`GET /v1/health` reports: mode, scenario clock, schema versions, active policy version, kill-switch state, outbox
queue depth and oldest pending event, order counts by status, **unknown orders**, held reservations, rejected
proposals, reconciliation discrepancies, maximum quote age and egress-guard status. `status` is `degraded` when no
policy is active or the kill switch is on.

Logs: `var/backend.log`, `var/frontend.log`. State: `var/uk_trading.sqlite3` (default profile).

## 3. Fixture Reset

```bash
make reset CONFIRM=delete-local-state
```

Deletes only a SQLite file under `var/`. It refuses anything else (a PostgreSQL URL, a path outside `var/`, a
missing confirmation). The next start re-seeds the portfolio and re-activates `configs/policy.example.yaml`.
To regenerate fixtures after editing the generator: `.venv/bin/python scripts/generate_fixtures.py`.

## 4. Inspect a Rejected Order or Proposal

1. Terminal → Compliance Centre → the proposal, or `GET /v1/proposals/{id}`.
2. `policy_decisions[*].findings` lists every rule with `passed`, `reason_code`, `observed` and `limit`. There may
   be two decisions: `proposal` and `pre-submission`.
3. `GET /v1/audit/events?object_id={proposal_id}` shows who did what; `execution.command` with outcome `DENIED`
   carries the reason codes of a refused execution.
4. For an order rejected after acceptance (`REJECTED`, venue `UNROUTED`): the `order.submit` audit event states
   why (kill switch, no eligible route, stale quote). Its reservations are already released.

A denied proposal is final. Fix the cause and create a new proposal; it needs a new approval.

## 5. Reconcile an Unknown Order

An order is `UNKNOWN` when the send attempt was recorded but no acknowledgement came back. Its reservations stay
held and it is never resent automatically.

1. Find it: `GET /v1/health` (`unknown_orders`) or the blotter filter.
2. As the risk administrator: Trading Terminal → order → **Reconcile**, or `POST /v1/orders/{id}/reconcile`.
3. Outcomes:
   - the venue record exists → missing reports are applied idempotently, fills are posted once, reservations are
     consumed/released, the order ends `FILLED`/`CANCELLED`/`REJECTED` and `reconciled`;
   - the venue never received it → the order is closed `REJECTED` ("NOT_RECEIVED_BY_VENUE"), reservations released;
   - the records disagree → `RECONCILIATION_REQUIRED` with both views. **Human intervention is required**; do not
     cancel, resend or reroute until the difference is explained. A `DISCREPANCY` audit event is written.
4. A new order for the same intent needs a new proposal and approval.

Cancelling an `UNKNOWN` order is refused until it is reconciled.

## 6. Halt and Resume

```bash
# risk administrator only; a reason is mandatory and audited
POST /v1/controls/kill-switch  {"active": true,  "reason": "…"}
POST /v1/controls/kill-switch  {"active": false, "reason": "…"}
```

While active: new proposals are denied (`KILL_SWITCH_ACTIVE`), approved proposals cannot be executed, and accepted
orders not yet sent are rejected at the final boundary with reservations released. **Working orders are left
working**; cancel them explicitly from the blotter. Before resuming, check `unknown_orders` is zero and reconcile
anything outstanding. If the kill-switch record is missing or unreadable the platform behaves as if it were
active; repair by setting it explicitly.

## 7. Policy Changes

`configs/policy.example.yaml` is activated at first start. To change limits, activate a new document through
`PolicyService.activate` as the risk administrator (there is deliberately no HTTP route for this in the release).
Every version is stored and audited. Proposals built under an older version fail the pre-submission recheck
(`POLICY_VERSION_CHANGED`) and must be re-proposed.

## 8. Restart and Recovery

The API runs recovery at startup. To run it by hand (for example from a script or a test):

```python
from uk_trading.platform import Platform
p = Platform(); p.bootstrap(); print(p.execution.recover())
```

`recover()` drains the outbox (commits that had not reached their consumers), submits orders that were accepted
but never sent, and marks orders whose send attempt was recorded without any report as `UNKNOWN`. It is
idempotent. It never resends an order that may have reached the venue. Then reconcile unknown orders as above.

## 9. Restore a Test Database

- SQLite: stop the platform and copy a saved `var/uk_trading.sqlite3` back (with its `-wal`/`-shm` files if
  present), then start. `GET /v1/audit/verify` should report a valid chain whose head matches the checkpoint you
  kept.
- PostgreSQL (container profile): `docker compose exec postgres pg_dump -U ukt ukt > backup.sql` and restore with
  `psql`. No backup schedule is implemented; this is a test database with synthetic data.

## 10. Replay a Scenario

```bash
make demo                                     # golden path on a fresh database
.venv/bin/python -m uk_trading.cli scenarios --only DEMO-B10,DEMO-C
make scenarios
```

Each scenario builds its own database, so replays never touch `var/`. Two runs of `make demo` must produce the
same `canonical_result_hash` in `reports/demo-report.json`.

## 11. Inspect the Audit Chain

- Terminal → Audit, or `GET /v1/audit/events` (filters: `correlation_id`, `object_type`, `object_id`, `action`,
  `after`, `limit`).
- `GET /v1/audit/verify` recomputes the chain and returns the head checkpoint. Store that checkpoint somewhere
  outside the database if you want truncation or a recomputed chain to be detectable.
- `GET /v1/workflows/{id}/evidence-package` links research, proposal, policy decisions, approval, route, FIX
  messages, fills, journal postings, TCA, risk and the audit timeline for one workflow.

## 12. Rotate Demo Credentials

There are no real credentials. Dev session tokens are signed with a secret generated at process start; restarting
the backend invalidates every session. To pin a secret across restarts set `UKT_DEV_AUTH_SECRET`; to rotate it,
change the value and restart. Demo identities are edited in `configs/dev-identities.yaml`.

## 13. Report a Failure and Export Evidence

1. `make report` (integration report) and `.venv/bin/python scripts/verification_report.py` (all gates).
2. Attach `reports/verification-report.json`, the relevant scenario entry from `reports/scenario-report.json`, and
   the evidence package of the affected workflow. Audit payloads are already redacted for credential-like keys,
   and the approval nonce never appears in any export.
3. State the Trading-UK revision (`reports/baseline.json`) and whether the PostgreSQL gate ran.

## 14. When Recovery Needs a Human

- `RECONCILIATION_REQUIRED` with a discrepancy between the order and the venue record.
- Any `UNKNOWN` order (always reconciled by the risk administrator, never automatically).
- A multi-leg proposal with one leg filled and another unknown or rejected: decide whether to re-propose the
  missing leg.
- `STORE_UNAVAILABLE` from the policy store, or an invalid audit chain.
- A sibling adapter reporting `blocked` in `make report`.

## 15. Container Profile

```bash
docker compose build
docker compose up -d      # terminal at http://127.0.0.1:8080
docker compose down
```

The backend sits on an internal-only Docker network with no route out; only the gateway publishes a loopback
port. Verify a running stack with:

```bash
UI_PORT=8080 .venv/bin/python scripts/verify_containers.py
```

It checks that the backend container cannot open outbound connections or resolve external names, that it reaches
PostgreSQL, that the backend port is not published, that the API answers through the gateway on the PostgreSQL
profile, and that the golden path, MCP adapters and Rust tools pass inside the container. The last recorded
result is `reports/container-verification.json`.

If port 8080 is taken, set `UI_PORT`. Base images are pinned by tag; pin by digest before publishing an image.
