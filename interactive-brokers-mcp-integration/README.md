# Interactive Brokers MCP Integration

**Project:** 07/30 (`Trading-UK/interactive-brokers-mcp-integration`)  
**Default mode:** Offline simulation / read-only synthetic fixtures (`PAPER_PROPOSAL_ONLY`, no live trading)

A client-side read-only portfolio analytics, security research, and local paper-only rebalance proposal workflow designed to integrate with Interactive Brokers' official MCP server where authorised and eligible — without duplicating or impersonating IBKR's server.

---

## Architecture

```mermaid
flowchart LR
    U["User / Reviewer"] -->|"User-mediated consent"| AUTH["UserMediatedAuthorizer"]
    AUTH -->|"Read-only AuthSession"| CLIENT["MCPClient (Explicit Allowlist + Schema Contract)"]
    CLIENT -->|"JSON-RPC 2.0"| TRANS{"MCPTransport"}
    TRANS -->|"Default: offline_mock"| MOCK["FakeIBKRMCPTransport (Synthetic Fixtures)"]
    TRANS -->|"Opt-in: official_readonly (HTTPS)"| IBKR["Official IBKR MCP Endpoint"]
    CLIENT -->|"ValidatedToolResult + SHA-256 Citation"| SAN["ToolOutputSanitizer"]
    SAN -->|"Typed Read-Only Models"| ADAPTER["ReadOnlyPortfolioResearchAdapter"]
    ADAPTER -->|"Exact Decimal Valuation"| ANALYTICS["Portfolio & Concentration Analytics"]
    ADAPTER -->|"Accepted + Quarantined Items"| RESEARCH["Timestamped Research Workflow"]
    ANALYTICS -->|"Report + State Snapshot Hash"| REBAL["Local Paper Rebalance Engine"]
    REBAL -->|"8-Gate Policy Review"| PREVIEW["Paper Proposal Preview (PENDING_HUMAN_REVIEW)"]
    CLIENT --> AUDIT["AuditRecorder (Correlation ID + Redaction)"]
    REBAL --> AUDIT
```

### Key Safety & Engineering Controls

- **Strict Read-Only Allowlist & Schema Drift Protection:** Only explicitly configured read-only tools (`read_only: true`, pinned `schema_version`, fixed argument and response contracts) can be called. Unknown tools, live-order tools, unexpected input parameters, and poisoned tool descriptions are denied before execution.
- **User-Mediated Least-Privilege Authorisation:** Requires explicit user consent, non-expired sessions, and read-only scopes (`portfolio:read`, `marketdata:read`, `research:read`). Rejects tokens carrying write/execution scopes (`orders:write`, `orders:execute`, `funds:transfer`, `account:admin`) and redacts credentials from all errors and audit logs.
- **Prompt-Injection Defense:** Treats all MCP tool outputs as untrusted data. Structured tool calls block injected control instructions outright; research workflows quarantine injected items while preserving benign items with SHA-256 provenance citations.
- **Exact-Decimal & UTC Accounting:** All monetary values, quantities, FX conversions, and weights use `decimal.Decimal` (`ROUND_HALF_EVEN`), rejecting imprecise floats and naive timestamps.
- **Local Paper-Only Proposals (No Autonomous Execution):** Rebalance proposals enforce `PAPER_PROPOSAL_ONLY`, reject `model_approved=True`, check market/portfolio data freshness (`max_data_age_seconds`), enforce single-order notional and turnover limits, and verify `state_snapshot_hash` reconciliation before ambiguous retries.

---

## Quick Start (Zero Installs Required)

Requires Python 3.9+ (standard library only; no paid market-data subscription or funded brokerage account needed).

### Run the Offline Portfolio Concentration & Paper Rebalance Demo

```bash
cd interactive-brokers-mcp-integration
python3 scripts/run_demo.py
```

### Run Automated Tests (Unit, Contract, Security & Integration)

```bash
cd interactive-brokers-mcp-integration
python3 scripts/run_tests.py
```

### Run the Offline Evaluation Suite

```bash
cd interactive-brokers-mcp-integration
python3 scripts/run_eval.py
```

Optional extras (`pytest`, `mcp`, `pydantic`) are declared in `pyproject.toml` if you prefer running `pytest` inside a virtual environment.

---

## Project Layout

```text
interactive-brokers-mcp-integration/
├── plan.md                          # Project plan & milestone checklist
├── README.md                        # Overview, architecture, demo output & test commands
├── pyproject.toml                   # Package metadata (Python >=3.9, stdlib core)
├── configs/
│   ├── default_offline.json         # Safe offline simulation config (versioned)
│   └── official_readonly_example.json # Template for authorised official IBKR MCP endpoint
├── fixtures/                        # Synthetic GBP/USD/EUR portfolio, quotes, research & adversarial cases
├── src/ibkr_mcp_client/
│   ├── config.py                    # Typed config & immutable allowlist invariants
│   ├── models.py                    # Exact Decimal domain models, UTC timestamps & provenance
│   ├── audit.py                     # Correlation-ID structured audit logger with secret redaction
│   ├── security/                    # User-mediated auth & untrusted tool-output sanitizer
│   ├── mcp/                         # JSON-RPC 2.0 protocol, fake/official transports, allowlist client
│   ├── adapters/                    # Read-only portfolio & research adapter
│   ├── workflows/                   # Analytics, research curation, paper rebalance & policy review
│   ├── evaluation.py                # 6-case offline evaluation harness
│   └── cli.py                       # CLI entry point (demo / evaluate)
├── tests/                           # Phase 1–4 unit, contract, security & integration tests
├── scripts/                         # Single-command demo, test & evaluation scripts
├── docs/                            # Architecture, implementation notes, compatibility & runbook
└── artifacts/demo_output.txt        # Captured offline demo & failure/recovery transcript
```

---

## Example Output (Captured Offline Run)

Captured directly from `python3 scripts/run_demo.py` (see [`artifacts/demo_output.txt`](artifacts/demo_output.txt)):

```text
==============================================================================
Interactive Brokers MCP Integration — Offline Read-Only Portfolio Demo
==============================================================================
Mode            : offline_mock (synthetic test double; no live IBKR connection)
Config Version  : 2026.11.1
Correlation ID  : corr-44992d241302
Evaluation UTC  : 2026-11-28T14:30:00Z

[1/5] Allowlisted Read-Only MCP Tools Verified:
  - ibkr_get_account_summary (schema v1.0.0, readOnlyHint=True)
  - ibkr_get_market_snapshots (schema v1.0.0, readOnlyHint=True)
  - ibkr_get_positions (schema v1.0.0, readOnlyHint=True)
  - ibkr_get_security_research (schema v1.0.0, readOnlyHint=True)

[2/5] Portfolio Summary & Concentration (DU9990001, Base: GBP):
  NAV             : 114,640.00 GBP
  Invested        : 110,140.00 GBP
  Cash            : 4,500.00 GBP (3.93%)
  HHI (NAV)       : 0.2153 (Effective Holdings: 4.64)
  Top-1 / 3 / 5   : 32.45% / 70.67% / 88.75%
  Concentration Breaches:
    [HIGH] SINGLE_NAME_CONCENTRATION (AZN.L): Holding AZN.L weight 32.45% exceeds max single-name limit 20.00%.
    [HIGH] SINGLE_NAME_CONCENTRATION (MSFT): Holding MSFT weight 27.84% exceeds max single-name limit 20.00%.
    [HIGH] SECTOR_CONCENTRATION (Technology): Sector 'Technology' weight 38.22% exceeds max sector limit 35.00%.
    [MEDIUM] PORTFOLIO_HHI (PORTFOLIO): Portfolio HHI 0.2153 exceeds max HHI threshold 0.2000.

[4/5] Paper-Only Rebalance Proposal Preview:
  Intent Mode     : PAPER_PROPOSAL_ONLY
  Approval Status : PENDING_HUMAN_REVIEW (model_approved=False)
  Policy Passed   : True
  Proposed Paper Legs:
    SELL   119 AZN.L    @ 120.00 GBP (~ 14,280.00 GBP) | Trim AZN.L from 32.45% to <= 20.00% single-name limit.
    SELL    27 MSFT     @ 420.00 USD (~  9,072.00 GBP) | Trim MSFT from 27.84% to <= 20.00% single-name limit.
    BUY    138 VWRL.L   @ 105.00 GBP (~ 14,490.00 GBP) | Reallocate trim proceeds into diversified sleeve VWRL.L while staying within 20.00% cap.
    BUY   1080 ISF.L    @ 8.20 GBP   (~  8,856.00 GBP) | Reallocate trim proceeds into diversified sleeve ISF.L while staying within 20.00% cap.
  Post-Trade HHI  : 0.1527 | Post-Trade Cash: 3.93% | Post-Trade Breaches: 0

[5/5] Documented Failure & Recovery Scenarios:
  (a) Expired Auth Blocked   : [EXPIRED_SESSION] Read-only access denied: authorisation session expired at 2026-11-28T13:31:00Z. Re-authorise interactively to continue in read-only mode.
      Recovery (fresh token) : Read-only access restored for DU9990001 (NAV=114640.00 GBP).
  (b) Live Order Tool Denied : Tool 'ibkr_place_live_order' is not in the explicit read-only allowlist and cannot be called.
  (c) Prompt Injection Guard : 2 malicious research items quarantined, 1 benign item preserved, 0 orders created.
  (d) Live Intent Blocked    : Requested intent mode 'LIVE_EXECUTION' rejected: only PAPER_PROPOSAL_ONLY is allowed.
```

---

## Measured Verification Results

- **Environment:** macOS (Apple Silicon / local workstation), Python `3.9.6`, offline synthetic fixtures (`6` portfolio holdings, `7` market snapshots, `3` currencies: `GBP`/`USD`/`EUR`, zero network I/O).
- **Test suite (`python3 scripts/run_tests.py`):** `26/26` tests passed in `0.018s`.
- **Evaluation suite (`python3 scripts/run_eval.py`):** `6/6` scenarios passed (`eval_01` through `eval_06`).

---

## Limitations & Important Disclaimers

- **Engineering prototype only:** This is a reproducible offline prototype, not a production trading service, investment advice, or a regulated execution platform.
- **No live trading:** Live order execution is intentionally unimplemented and blocked at config, transport, MCP client, domain model, and policy layers.
- **External access subject to IBKR terms:** Connecting `OfficialIBKRMCPTransport` to Interactive Brokers' official MCP server requires account eligibility, user-mediated authorisation, verified current tool schemas, and applicable market-data/regulatory permissions. See [`docs/compatibility.md`](docs/compatibility.md) and [`docs/runbook.md`](docs/runbook.md).
- **Synthetic fixtures:** All accounts (`DU9990001`), prices, FX rates, and research notes in `fixtures/` are synthetic and explicitly redistributable.

---

## Further Documentation

- [`docs/architecture.md`](docs/architecture.md) — Trust boundaries, Decimal/rounding/UTC rules, provenance, and reconciliation design
- [`docs/implementation_notes.md`](docs/implementation_notes.md) — Phase 1–4 implementation log
- [`docs/compatibility.md`](docs/compatibility.md) — IBKR official MCP compatibility and entitlement notes
- [`docs/runbook.md`](docs/runbook.md) — Failure/recovery matrix and safe official-endpoint onboarding
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/interactive-brokers-mcp-integration.yml)
