# Multi-Broker Agentic Trading Platform

An offline, deterministic engineering prototype for orchestrating investment research, two-broker allocation comparison, independent risk/policy enforcement, human-only cryptographic approval, and simulated paper order execution with an append-only audit trail.

> **Safety notice:** This repository is a reproducible offline engineering prototype operating strictly in **paper/simulation mode** from synthetic fixtures. It does **not** connect to funded brokerage accounts, live market-data subscriptions, or production execution endpoints. Live modes and live broker endpoints are permanently denied by configuration and code.

## Key Capabilities

- **Deterministic workflow state machine:** Enforces `INIT -> RESEARCH -> PROPOSAL -> POLICY -> APPROVAL -> SIMULATED_EXECUTION -> RECONCILE -> COMPLETED` (plus explicit reject/halt states) and blocks illegal state jumps.
- **Read-only mock MCP isolation:** The untrusted `ResearchPlanningAgent` accesses only read-only MCP tools (`market.get_quote`, `market.list_quotes`, `research.list_notes`, `broker.get_account_snapshot`) with provenance and UTC timestamps; execution and approval tools do not exist on its tool surface.
- **Broker capability registry & gateway:** Compares hypothetical allocations across `ig_paper` (`IG-PAPER-UK-001`) and `ibkr_paper` (`DU-PAPER-UK-002`), requiring explicit account selection and rejecting `LIVE` mode.
- **Independent policy & default-deny network engine:** Enforces exact `Decimal` (`ROUND_HALF_EVEN`) risk limits (single-order notional, instrument concentration, per-broker exposure, gross exposure, cash buffer), stale quote/research checks, prompt-injection tamper detection, and default-deny egress.
- **Trusted human approval & loopback UI/API:** Binds approvals via canonical SHA-256 `proposal_hash` and HMAC-SHA256 signatures across exact broker, account, instrument, side, quantity, limit price, and mode; enforces role separation (no self-approval or LLM approval) and UTC expiry.
- **Paper OMS, anti-reroute locks, kill switch & hash-chained audit trail:** Halts safely on broker outage or ambiguous timeout, blocks routing around pending orders to another broker until explicit ledger reconciliation completes, records SHA-256 hash-chained audit events with credential redaction, and exports W3C-shaped trace spans.

## Architecture

```mermaid
flowchart LR
    subgraph Untrusted["Untrusted Research Zone"]
        MCP["ReadOnlyMCPHub"] --> AGENT["ResearchPlanningAgent"]
        AGENT --> EV["EvidenceStore\n(Provenance + Injection Scanner)"]
    end

    subgraph ControlPlane["Deterministic Control & Execution Boundary"]
        SM["WorkflowStateMachine"]
        POL["PolicyRiskEngine\n(Risk, Freshness, Network Policy)"]
        APR["ApprovalService & UI/API\n(Human Role Separation + Hash + TTL)"]
        KS["KillSwitch"]
        OMS["PaperOMS\n(Pending Locks + Reconcile)"]
        GW["BrokerGateway\n(ig_paper & ibkr_paper)"]
        AUD["Append-Only Hash-Chained AuditTrail + Tracer"]
    end

    AGENT -- "Typed PaperOrderIntent" --> SM
    SM --> POL
    KS --> POL
    POL --> APR
    APR --> OMS
    KS --> OMS
    OMS --> GW
    SM --> AUD
    OMS --> AUD
```

See [docs/architecture.md](docs/architecture.md) for the full state transition diagram and invariants, and [docs/runbook.md](docs/runbook.md) for incident recovery and kill-switch procedures.

## Project Layout

```text
multi-broker-agentic-trading-platform/
├── plan.md                      # Milestone checklist and acceptance criteria
├── pyproject.toml               # Package metadata (zero mandatory dependencies)
├── configs/
│   ├── platform_config.json     # Risk caps, freshness limits, approval TTL, default-deny network policy
│   └── broker_registry.json     # Paper broker capabilities and explicit account specs
├── fixtures/
│   └── uk_market_fixture.json   # Synthetic UK LSE quotes, two paper accounts, clean & adversarial notes
├── src/mbatp/                   # Domain logic, state machine, mock MCP, policy, approval, OMS, CLI
├── tests/                       # Phase 1–4 unit, integration, adversarial, outage, and replay tests
├── scripts/
│   ├── run_demo.py              # Single-command offline multi-broker demo
│   └── run_tests.py             # Single-command automated test runner
├── docs/                        # Architecture, implementation notes, and runbook
└── artifacts/demo_run/          # Sample generated report, JSON summary, audit JSONL, traces JSONL
```

## Setup

Requires **Python 3.9+** with no mandatory third-party packages:

```bash
cd multi-broker-agentic-trading-platform
python3 --version
```

Optional extras (`fastapi`, `uvicorn`, `mcp`, `opentelemetry-api`, `pytest`) are listed in `pyproject.toml` for optional adapter integration, but are not required to run the demo or tests.

## Running Tests (Single Command)

```bash
python3 scripts/run_tests.py
```

Measured local test result (`Python 3.9.6`, `macOS-26.5.1-arm64-arm-64bit`, zero external installs):

```text
Ran 22 tests in 0.029s
OK
```

## Running the Offline Demo (Single Command)

```bash
python3 scripts/run_demo.py --output-dir artifacts/demo_run
```

This runs four scenarios plus a deterministic replay verification with zero secrets or external accounts, and writes `demo_summary.json`, `demo_report.md`, `audit_trail.jsonl`, and `traces.jsonl` to `artifacts/demo_run/`.

### Example Output (Measured Local Run)

Measured on `Python 3.9.6` / `macOS-26.5.1-arm64-arm-64bit` with fixed replay clock `2026-11-28T14:30:00Z` across synthetic 2-broker UK equity fixtures (`LSE:ULVR`, 100 shares):

```text
=== Multi-Broker Agentic Trading Platform (Offline Paper Demo) ===
Clock (UTC): 2026-11-28T14:30:00Z  |  Runtime: 6.52 ms

[1] Two-Broker Allocation Comparison (BUY 100 LSE:ULVR):
  - ibkr_paper (DU-PAPER-UK-002): notional=4620.00 GBP, est_cost=3.35 GBP, post_exp=32.61%, post_cash=23378.50 GBP, eligible=True
  - ig_paper   (IG-PAPER-UK-001): notional=4620.00 GBP, est_cost=5.77 GBP, post_exp=29.19%, post_cash=17377.00 GBP, eligible=True

[2] Approved Paper Execution & Reconciliation:
  - State Path    : RESEARCH -> PROPOSAL -> POLICY -> APPROVAL -> SIMULATED_EXECUTION -> RECONCILE -> COMPLETED
  - Selected      : ibkr_paper / DU-PAPER-UK-002
  - Proposal Hash : ff2a1563141276cc379f083a791deccb6ac983b512f6d99f5ddc995855a6d5d8
  - OMS / Broker  : OMS-PAPER-00001 / IBKR_PAPER-PAPER-00001 (FILLED_PAPER)
  - Reconciled    : matched=True (qty=100, cash=23378.50 GBP)
  - Audit Chain   : 15 entries, valid=True, replay_identical=True

[3] Adversarial & Security Controls:
  - MCP execute_order blocked     : True
  - Default-deny live host block  : True
  - Quarantined research notes    : ['ADV-2026-11-901']
  - Self-approval blocked state   : HALTED_SECURITY_VIOLATION
  - Tampered LIVE intent state    : HALTED_SECURITY_VIOLATION

[4] Broker Outage Halt, No-Reroute Lock & Recovery:
  - Outage state                  : AMBIGUOUS_RECONCILIATION_REQUIRED (AMBIGUOUS_TIMEOUT)
  - Reroute to ibkr_paper outcome : HALTED_SECURITY_VIOLATION
  - Post-recovery reconcile       : matched=True, status=RECONCILED_FILLED, locks_remaining=0

[5] Approval Binding & Expiry:
  - Quantity tamper blocked       : True
  - Expired approval blocked      : True
```

### Optional Local Human Approval UI/API

```bash
PYTHONPATH=src python3 -m mbatp.cli serve-ui --host 127.0.0.1 --port 8765
```

Endpoints: `GET /` (HTML approval queue), `GET /health`, `GET /proposals`, `POST /proposals/{intent_id}/approve`, `POST /proposals/{intent_id}/reject`, `POST /kill-switch`, `GET /audit`.

## Documented Failure & Recovery Scenario

1. An approved paper buy order (`100 LSE:ULVR` on `ig_paper`) encounters an ambiguous acknowledgement timeout (`BrokerFaultMode.TIMEOUT_AMBIGUOUS_FILLED`), where the broker filled the order but the reply timed out.
2. `PaperOMS` halts in `AMBIGUOUS_RECONCILIATION_REQUIRED` and keeps the `(LSE:ULVR, BUY)` pending lock active.
3. A subsequent workflow attempting to route around the pending order to `ibkr_paper` is hard-blocked (`HALTED_SECURITY_VIOLATION` / `OMS_REROUTE_BLOCKED_PENDING_ORDER`), preventing duplicate exposure.
4. Once `ig_paper` recovers, `paper_oms.reconcile(oms_order_id)` queries the broker order ledger and account snapshot, verifies `qty=100` and `cash=17377.00 GBP` (`22000.00 - 4620.00 - 3.00`), marks `RECONCILED_FILLED`, logs the event to the hash-chained audit trail, and releases the lock.

## Limitations

- Uses synthetic in-memory fixtures and mock MCP/broker adapters rather than real exchange feeds, PostgreSQL storage, or live broker APIs.
- Approval signing uses an in-process HMAC-SHA256 secret (ephemeral or injected in tests/demo) rather than a hardware security module (HSM) or enterprise SSO/OIDC identity provider.
- Heuristic prompt-injection scanning in `EvidenceStore` is defense-in-depth; the primary security guarantee is architectural separation (read-only MCP tools, independent policy checks, and distinct human-signed approval binding exact order parameters).
- Not investment advice, not FCA-authorised, and not suitable for live trading without full regulatory, security, brokerage, and operational hardening.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/multi-broker-agentic-trading-platform.yml)
