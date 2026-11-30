# UK Agentic & Institutional Trading Platform

The flagship integration of the thirty [Trading-UK](../README.md) projects (Project 31): one offline, approval-gated paper-trading workflow that takes a research request through market intelligence, quantitative research, portfolio construction, deterministic policy checks, **independent human approval**, simulated routing and execution, GBP-base accounting, reconciliation, transaction cost analysis, surveillance, and a hash-chained audit trail, with a 14-module web terminal. It calls the thirty sibling projects through adapters; it does not copy or rewrite them.

> **Safety notice:** Offline simulation only. Synthetic market data, a fictional GBP 10m portfolio, and simulated brokers and venues. The only mode is `OFFLINE_SIMULATION`; there is no live mode, no switch for one, and no broker or market-data connectivity. "Fixture-verified" means real sibling code ran on synthetic fixtures and the required proof held; it never means connectivity. Not investment advice, not regulatory certification, no performance claims. An independent educational project containing no employer code, data, or research.

## Key Capabilities

- **Thirty sibling integrations through adapters:** 24 Python projects by import, 2 Rust binaries as bounded subprocesses, and 4 TypeScript MCP servers over read-only stdio clients, each with a self-check and contract tests against the real sibling code.
- **Ten bounded agent roles with read-only tools:** 20 read-only tools, typed outputs that have no field for "approved" or "execute", a deterministic planner, and a validated model-provider interface that falls back to the planner on any hostile or malformed output.
- **Deterministic policy gate:** 28 rules per proposal, combining the sibling pre-trade control engine with flagship portfolio, risk-coverage, and route-availability checks; a fail-closed kill switch and policy store.
- **Hash-bound independent approval:** an approval binds the canonical SHA-256 of every proposal term, is one-use, expires, and cannot come from the proposer, an agent, or the execution service.
- **In-process execution boundary:** no HTTP route executes an order. Execution re-checks policy, reserves exposure and cash atomically, routes through the Rust smart order router, and simulates the broker and FIX 4.4 lifecycle, including partial fills.
- **Post-trade record:** double-entry GBP-base ledger, reservations release, reconciliation, historical VaR and stress, implementation-shortfall TCA, surveillance cases, and an append-only hash-chained audit trail fed by a transactional outbox with idempotent consumers.
- **Deterministic replay:** a scenario clock and seeded identifiers make two fresh runs produce identical hashes.
- **Web terminal:** 14 modules plus an audit view over the same API the tests use, each labelled with the simulation indicator, data timestamps, and units.

## Architecture

```mermaid
flowchart LR
    subgraph Untrusted["Untrusted Zone"]
        DOC["Research documents\nand tool results"]
        UI["Web terminal / API client"]
    end

    subgraph Agents["Bounded Agent Layer"]
        ROLES["10 agent roles\n(20 read-only tools, typed outputs)"]
    end

    subgraph Core["Deterministic Core (no model, no browser access)"]
        PROP["Immutable OrderProposal\n(canonical SHA-256)"]
        POL["Policy gate (28 rules)\n+ kill switch"]
        APR["Independent approval\n(hash-bound, one-use nonce)"]
        EXE["Paper execution service\n(recheck, reserve, route, simulate)"]
        OMS["OMS + events/outbox"]
        POST["Ledger · reservations · TCA\nsurveillance · reconciliation"]
        AUD["Append-only hash-chained audit"]
    end

    subgraph Siblings["30 Sibling Projects (adapters)"]
        PY["24 Python imports"]
        RS["2 Rust subprocesses"]
        MCP["4 read-only MCP stdio clients"]
    end

    DOC --> ROLES
    UI -- "bearer session, RBAC" --> PROP
    ROLES -- "typed suggestion" --> PROP
    PROP --> POL --> APR --> EXE --> OMS --> POST
    OMS --> AUD
    ROLES --> PY
    ROLES --> MCP
    POL --> PY
    EXE --> RS
    EXE --> PY
    POST --> PY
```

See [docs/architecture.md](docs/architecture.md) for the components, execution path, and deployment topology, [docs/threat_model.md](docs/threat_model.md) for trust boundaries and residual risks, and [docs/adr/](docs/adr/) for the design decisions.

## Project Layout

```text
uk-agentic-institutional-trading-platform/
├── plan.md                      # Implementation plan, milestone checklist, and acceptance criteria
├── Makefile                     # setup, test, integration-test, demo, scenarios, eval, benchmark, report, lint, ci, up, down
├── docker-compose.yml           # Optional container profile (PostgreSQL, backend on an internal-only network)
├── backend/
│   ├── pyproject.toml           # Package metadata; dependencies pinned in requirements.lock
│   ├── migrations/              # Portable SQL (SQLite and PostgreSQL), append-only triggers
│   └── src/uk_trading/          # domain · persistence · integrations (30 adapters) · services · agents · workflows · api
├── frontend/                    # React + TypeScript terminal, component tests, Playwright end-to-end flow
├── contracts/                   # JSON Schemas and shared valid/invalid examples
├── configs/                     # Offline profile, illustrative policy, capability registry, dev identities
├── fixtures/                    # Generated instruments, market snapshot, seed portfolio, scenarios
├── tests/                       # unit · contract · integration · scenarios · security · replay
├── scripts/
│   ├── run_demo.sh              # Single-command offline golden-path demo
│   └── run_tests.sh             # Single-command automated test runner
├── benchmarks/                  # Local measurement method and scope
├── infrastructure/              # Container build files
├── reports/                     # Machine-readable evidence: baseline, integration, scenarios, demo, eval, benchmark, verification
└── docs/                        # Architecture, implementation notes, runbook, contracts, assumptions, threat model, control mapping, ADRs
```

## Quick Start (Offline, No Secrets or Accounts)

Requires **Python 3.9+** and **Node 20**, plus a Rust toolchain only if the two sibling Rust binaries are not already built. The first command installs the locked dependencies and builds the sibling artefacts, which needs the network once; everything after that runs offline with no account, API key, paid data, or model subscription.

### 1. Run the Offline Demo (One Command)

```bash
cd uk-agentic-institutional-trading-platform
./scripts/run_demo.sh
```

Runs the golden path on a fresh database, prints the evidence, and writes `reports/demo-report.json`.

### 2. Run Automated Tests (One Command)

```bash
./scripts/run_tests.sh
```

Runs the schema drift check and the unit, sibling contract, integration, scenario, security, and replay tests, then the terminal's tests. Add `--postgres` to start a throwaway PostgreSQL container for the seven concurrency tests; without it they are reported as skipped.

### 3. Run the Web Terminal

```bash
make up
```

Starts the backend on `http://127.0.0.1:8031` and the terminal on `http://127.0.0.1:5173`; `make down` stops both. [docs/demo.md](docs/demo.md) walks through the golden path, the rejected workflows, and each scenario.

### 4. Other Commands

| Command | What it does |
|---|---|
| `make setup` | Install locked dependencies, editable-install the Python siblings, build the Rust and TypeScript siblings |
| `make scenarios` | All 12 demonstration scenarios (golden path, DEMO-B1 to B10, adversarial safety demo) |
| `make eval` | Agent and policy evaluation (13 agent cases, 16 policy cases) |
| `make report` | Run every adapter's self-check against sibling code and write the integration report and inventory |
| `make benchmark` | Local measurements with correctness checks (machine-specific) |
| `make lint` · `make ci` | Ruff, mypy, drift checks · every supported gate |
| `make verify POSTGRES=1` | Run every gate (after `make postgres-up`) and write `reports/verification-report.json` |
| `make reset CONFIRM=delete-local-state` | Delete local simulation state |

The siblings are found in the parent directory. Set `TRADING_UK_ROOT` only to run this directory against a Trading-UK checkout somewhere else.

## Example Output (Measured Local Run)

Measured on `Python 3.9.6` / `macOS-26.5.1-arm64-arm-64bit` with the scenario clock fixed at `2026-11-30T09:30:00Z`. Every figure is a simulation output on synthetic fixtures: not market data, not performance, not advice.

```text
Golden path: research -> proposal -> policy -> independent approval -> paper execution -> reconciliation
  request handled by 9 agent roles, 24 read-only tool calls, 25 evidence items
  proposal prop-177259ca19386d1e  hash 7233a0ca83f0ca20...  policy pol-03c75212a9b27e1f (28 rules, PASS)
  order    BUY 1200 EQ.AZN.XLON limit 10420 GBX via ibkr on TRQX -> FILLED
    fill      480 @ 10414 GBX = GBP 49987.2  fee GBP 274.93
    fill      720 @ 10414 GBX = GBP 74980.8  fee GBP 412.39
  ledger   NAV GBP 10000000 -> 9999288.68; GBP cash 1796854.29 -> 1671198.97; trial balance {'EUR': '0', 'GBP': '0.00', 'USD': '0'}
  risk     99% 1-day VaR GBP 196261.11 (complete=True)
  TCA      shortfall 1.9209 bps, fees GBP 687.320000, total cost GBP 711.320000
  states   RESEARCHING->PROPOSED PROPOSED->AWAITING_APPROVAL AWAITING_APPROVAL->APPROVED APPROVED->SUBMITTED SUBMITTED->PARTIALLY_FILLED PARTIALLY_FILLED->FILLED FILLED->RECONCILED
  audit    chain valid=True records=18
  checks   23/23 passed
  report   reports/demo-report.json
```

GBP cash falls by exactly gross plus fees. NAV falls by the fees (GBP 687.32) plus the two-pence-per-share difference between the fill price and the valuation mid (1,200 × GBP 0.02 = GBP 24.00): GBP 711.32, the same number TCA reports.

![Trading Terminal: a paper order with its partial fill, fills, reservations and route plan](docs/screenshots/05-trading-terminal-order.png)

_Synthetic data. More screenshots: [sign-in](docs/screenshots/01-sign-in.png) · [market](docs/screenshots/02-market-overview.png) · [copilot](docs/screenshots/03-ai-copilot.png) · [proposal review](docs/screenshots/04-proposal-review.png) · [portfolio](docs/screenshots/06-portfolio-manager.png) · [risk](docs/screenshots/07-risk-dashboard.png) · [execution analytics](docs/screenshots/08-execution-analytics.png) · [audit](docs/screenshots/09-audit-trail.png)._

### Measured Verification Results

Status below is what the recorded reports show, generated on the build machine by `make verify POSTGRES=1`, plus the CI and clean-checkout runs noted in the table.

| Area | Status | Evidence |
|---|---|---|
| 30 sibling integrations | **30/30 fixture-verified**; each exercised by at least one passing scenario; sibling test suites re-run: 636 passed, 0 failed | [Integration inventory](docs/integration_inventory.md), `reports/integration-report.json`, `reports/baseline.json` |
| Five broker families + gateway | Fixture-verified simulators (IBKR, Trading 212, IG, Saxo, OANDA); explicit unsupported lists | `tests/contract/test_01…06`, DEMO-B1/B2/B3 |
| Five MCP integrations | Read-only stdio clients with allowlists; every write tool excluded and denied | `tests/contract/test_07…11`, DEMO-B4 |
| Research and analytics | FTSE 100, FTSE 250 pairs, scanner, cross-venue simulation, gilts, GBP FX, options, metals; look-ahead and training-only proofs | `tests/contract/test_16…23`, DEMO-B5…B8 |
| Ledger, risk, policy | Double-entry GBP-base ledger (sibling 24), historical VaR and stress (28), deterministic pre-trade gate (27) plus flagship portfolio checks | `tests/integration/test_ledger_accounting.py`, `tests/security`, policy cases PO-01…16 |
| Approval and execution boundary | Hash-bound, one-use, independent approval; atomic reservations; kill switch; no HTTP execution route | `tests/security/test_critical_controls.py`, `test_gate_mutations.py` |
| Execution and post-trade | Rust smart router, FIX 4.4 simulation, partial fills, unknown-order reconciliation, TCA, surveillance cases | DEMO-A, DEMO-B9, DEMO-B10, `tests/replay` |
| Agent layer | Ten bounded roles, 20 read-only tools, typed outputs, deterministic planner, validated model-provider interface | `reports/eval-report.json` (13 agent + 16 policy cases) |
| Scenarios | 12/12 pass: golden path, DEMO-B1…B10, adversarial safety demo; the golden path replays to identical hashes | `reports/scenario-report.json`, `reports/demo-report.json`, `tests/replay` |
| Web terminal | 14 modules plus audit view on real API data; 102 component, formatter and contract tests; Playwright end-to-end flow passes on a fresh database | [frontend/README.md](frontend/README.md), `frontend/e2e/golden.spec.ts` |
| Containers | Backend and gateway images build; backend has no outbound route (internal-only network), runs on PostgreSQL, and the golden path, MCP adapters and Rust tools pass inside the container | `reports/container-verification.json` |
| CI and clean checkout | The GitHub Actions workflow passes on `ubuntu-24.04` with Python 3.9: lint, types, unit tests, sibling integrations with a PostgreSQL service, scenarios, terminal checks and a gitleaks secret scan. A fresh clone of the first pushed commit (`862a5aa`) ran `make setup`, `run_demo.sh` (same proposal hash, 23/23 checks), `run_tests.sh` and `make up`/`make down`. In that clone the PostgreSQL tests were skipped and the Playwright and container gates were not re-run | [CI workflow](../.github/workflows/uk-agentic-institutional-trading-platform.yml) |
| Backend verification | 832 backend tests pass (unit 95, contract 618, security 39, replay 8, scenarios 45, integration 20, PostgreSQL 7); ruff and mypy clean; schema, fixture and inventory drift checks; release-bundle scan; egress guard | `reports/verification-report.json` |

All 28 critical acceptance tests in the plan (C01–C28) map to passing tests, from offline start and egress (C01) through approval tampering, replay and expiry (C04–C06), concurrent limits on SQLite and PostgreSQL (C08), ambiguous acknowledgement (C11), crash and outbox replay (C13), replay determinism (C23), and multi-leg partial execution (C28). Eight mutation tests show that removing a gate (kill switch, policy recheck, nonce consumption, hash binding, atomic reservation, independence) makes the unsafe outcome happen.

## Documented Failure & Recovery Scenario

Scenario `DEMO-B10` (`make scenarios`, 12/12 checks) loses a broker acknowledgement during paper execution:

1. An approved order is sent and the acknowledgement is lost. The order moves to `UNKNOWN`; no fill or ledger posting is assumed.
2. Its exposure and cash reservations stay held while the outcome is uncertain, and restart recovery does not resend it.
3. Cancelling it is refused with `RECONCILIATION_REQUIRED`, and a trader who tries to reconcile it is refused with `FORBIDDEN` (the role lacks `order:reconcile`).
4. An authorised reconciliation applies the venue-side record: the order becomes `FILLED`, both fills are posted exactly once, and the reservations are released only after the verified outcome.
5. A second order hits an outage before the venue saw it. It is also `UNKNOWN` to the platform; reconciliation proves the venue never received it and closes it as `REJECTED` without a resend, releasing its reservations.

The operator procedure is in [docs/runbook.md](docs/runbook.md).

## Limitations

- **Synthetic everything.** Prices, fundamentals, fees, calendars, and risk history are invented or come from the siblings' synthetic fixtures. See [docs/assumptions.md](docs/assumptions.md).
- **No shared fixture clock across siblings.** Execution, ledger, policy, TCA, and surveillance run on the flagship snapshot. Research and analytics run on each sibling's own dated fixtures and are labelled as dated context.
- **Executable universe is narrow.** GBP-settled LSE equities and ETFs with limit orders. Gilts, FX, options, metals, CFDs, and spread bets are analysed (and simulated at adapter level) but cannot be executed or posted to the ledger, because the sibling ledger and control engine do not model them.
- **No language model.** Agents are deterministic code. The provider interface and its validation are tested with scripted hostile outputs; no real model has been evaluated.
- **Dev-only authentication.** Fictional identities and locally signed sessions. Do not expose the API beyond localhost. The [threat model](docs/threat_model.md) lists residual risks, including predictable identifiers and a tamper-evident (not tamper-proof) audit chain.
- **Dependency advisories.** `pip-audit` reports 8 unresolved advisories across `starlette`, `anyio`, and `pytest`. The lock file is resolved for Python 3.9 (the only interpreter on the build machine) and the fixed releases need a newer Python; re-resolve on Python 3.10+ to clear them. `npm audit` reports high/critical findings in development-only test tooling (vitest) and 2 moderate findings in shipped dependencies.
- **Type checking** covers the flagship core; eight adapter modules at the untyped sibling boundary are excluded (listed in `backend/mypy.ini` and the verification report).
- **Licensing.** Sixteen sibling projects declare no licence. That question is open before any redistribution.
- **Not done:** demo video; real-model evaluation; PostgreSQL benchmarks; `cargo-audit` (not installed on the build machine or in CI). The dependency audits in CI are report-only: they write the known findings to the job summary and do not fail the job.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Demonstration Guide](docs/demo.md)
- [Shared Contracts](docs/contracts.md)
- [Integration Inventory](docs/integration_inventory.md)
- [Assumptions](docs/assumptions.md)
- [Threat Model](docs/threat_model.md)
- [FCA-Oriented Control Mapping](docs/control_mapping.md)
- [Adapter Authoring Guide](docs/adapter_authoring.md)
- [Architecture Decision Records](docs/adr/)
- [Terminal README](frontend/README.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/uk-agentic-institutional-trading-platform.yml)
