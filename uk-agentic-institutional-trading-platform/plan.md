# UK Agentic & Institutional Trading Platform — Implementation Plan

**Project:** 31 — Flagship integration project  
**Repository:** [Trading-UK](https://github.com/vaibhavkapur/Trading-UK)  
**Target directory:** `uk-agentic-institutional-trading-platform/`  
**Status:** Implemented (Offline Simulation Prototype) on 29 November 2026 — 30/30 integrations fixture-verified; partial items are marked below and in `README.md`  
**Default execution mode:** Offline paper trading on synthetic market data  
**Base currency:** GBP; native instrument and settlement currencies retained  
**Planning date:** 29 November 2026

---

## 1. Mission and intended outcome

Build a unified, institutional-style, AI-powered multi-asset trading platform by integrating the 30 existing Trading-UK projects. The platform should support the complete research-to-execution lifecycle: market intelligence, quantitative research, portfolio construction, risk and policy validation, human approval, simulated order execution, reconciliation, transaction cost analysis (TCA), market surveillance and audit reporting.

This is the flagship portfolio project for Trading-UK, not a 31st isolated trading algorithm. Its purpose is to show how separate quantitative, AI and execution components can operate together as a coherent financial system. Retain the existing projects as independently runnable modules and reuse their verified capabilities through adapters, rather than copy their implementations into the flagship.

### Target users

- Quantitative researchers testing strategies against reproducible datasets.
- Portfolio managers evaluating multi-asset allocations and risk.
- Traders comparing eligible simulated execution routes and monitoring orders.
- Risk and compliance reviewers approving or rejecting proposals and investigating alerts.
- Engineers inspecting integration contracts, event flows, benchmarks and recovery behaviour.

### Success criteria

- All 30 existing projects are represented in a documented capability registry and exercised by meaningful integration scenarios; simply importing a module or displaying its name does not count.
- A clean checkout runs an end-to-end offline demo without a funded broker account, API key, paid market data or LLM subscription.
- One consistent GBP-base portfolio connects research, approvals, fills, cash, positions, P&L, risk, TCA and surveillance records.
- Every proposed trade has evidence, a deterministic policy decision, an independent human approval and an immutable audit trail.
- The five broker families are represented through mock adapters, with optional read-only or authorised demo integrations kept separate from the default runtime.
- A web terminal and machine-readable reports expose the same backend state and demonstrate both successful and rejected workflows.
- CI verifies contract compatibility, replay determinism, accounting invariants and critical security controls.

### Explicit non-goals

- Real-money trading, autonomous live execution, custody, leverage funding, client onboarding, investment advice or regulatory certification.
- Claiming exchange membership, institutional FIX connectivity, actual broker access, live market coverage or a production-ready hedge fund platform.
- Rewriting all 30 projects, forcing them into a single language, or deploying 30 microservices.
- Claiming profitability, predictive alpha, low-latency performance or model accuracy without measured evidence.
- Using SAAT code, data, confidential research or employer IP. This is an independent educational portfolio project.

## 2. Baseline and implementation decisions

The repository listing and root README previously reviewed describe 30 standalone offline prototypes written in Python, TypeScript and Rust. The existing `multi-broker-agentic-trading-platform` already models a research → proposal → policy → approval → simulated execution → reconciliation workflow. Use it as the starting point for orchestration. The prior review did not establish that every project has compatible public interfaces or that their test suites currently pass.

Before coding, inspect each sibling project's README, plan, build configuration, licence, entry points, fixtures, tests and numerical assumptions. Run its documented demo and test commands. Record results and the baseline Git commit in `docs/integration_inventory.md` and `reports/baseline.json`. Mark unverified or incompatible components explicitly; do not silently treat a stub as an integrated capability.

**Architecture decision:** Begin with a modular Python application, a React terminal and isolated adapters to the existing TypeScript MCP servers and Rust executables/libraries. Use durable storage for approval, execution and ledger state. Introduce an external message broker, separate services and distributed deployment only when a measured need or demonstrable fault-isolation requirement justifies them.

**Integration priority:** Contracts and safety-critical vertical slices first; AI and dashboard enhancements second; advanced markets and optional infrastructure last. Checkboxes below were ticked on 29 November 2026 only where the evidence in `reports/` supports them; unticked items carry a note saying what is missing.

## 3. Target architecture

```mermaid
flowchart TD
    UI[Institutional Trading Terminal] --> API[FastAPI Application API]
    UI --> APPROVAL[Authenticated Human Approval]
    API --> WF[Deterministic Workflow Orchestrator]
    WF --> AGENTS[AI Research and Planning Agents]
    AGENTS --> TOOLS[Read-only Tool Registry and MCP Clients]
    TOOLS --> MD[Market Data and Evidence Store]
    TOOLS --> QUANT[Quantitative Research and Pricing]
    TOOLS --> BOOK[Portfolio and GBP Ledger Read Models]
    QUANT --> PROPOSAL[Typed Immutable Trade Proposal]
    WF --> PROPOSAL
    PROPOSAL --> RISK[Independent Risk and Policy Gate]
    RISK --> APPROVAL
    APPROVAL --> OMS[Paper Order Management System]
    OMS --> ROUTER[Smart Order Router and FIX Simulator]
    ROUTER --> GATEWAY[Unified Broker Gateway]
    GATEWAY --> VENUES[Simulated Brokers and Venues]
    VENUES --> OMS
    OMS --> EVENTS[Durable Order and Fill Events]
    EVENTS --> BOOK
    EVENTS --> TCA[Transaction Cost Analysis]
    EVENTS --> SURV[Market Surveillance]
    EVENTS --> AUDIT[Audit and Replay]
    RISK --> AUDIT
    APPROVAL --> AUDIT
    WF --> AUDIT
    BOOK --> RISK
```

The diagram represents logical relationships, not a mandate to deploy each box independently. The UI and LLM layer must not have credentials, network routes or permissions that allow direct execution. Execution is performed exclusively by a deterministic paper OMS after a fresh policy decision and approval check. Agent explanations are advisory; the policy gate is authoritative.

### Logical subsystems

| Subsystem | Responsibilities | Authoritative state |
|---|---|---|
| Market data and reference data | Instruments, calendars, quotes, FX, datasets, provenance | Versioned reference records and snapshots |
| Broker and MCP connectivity | Normalised read tools, broker capability discovery, simulated execution | Broker adapter observations; OMS owns order lifecycle |
| Quantitative research and pricing | Screens, backtests, pairs, FX, options, gilts, metals, arbitrage simulations | Immutable experiment results |
| Portfolio and accounting | Holdings, lots, cash, valuation, FX, P&L, reconciliation | Double-entry journal and derived balances |
| Risk and regulatory controls | Risk estimates, reservations, order limits, kill switch, policy versions | Risk/policy decisions and exposure reservations |
| Institutional execution and post-trade | OMS, router, FIX simulation, fills, TCA, surveillance | Durable orders and fill journal; derived post-trade reports |
| Agentic orchestration and terminal | Research, intent, proposals, approvals, dashboards, reports | Workflow records; no direct control of ledger or risk state |

## 4. Integrate all 30 existing projects

Paths below are relative to `Trading-UK/`. Confirm actual module names, entry points and signatures during Phase 0. The interface names are proposed flagship contracts, not claims that these interfaces already exist.

| # | Existing project directory | Integration responsibility | Proposed adapter capability / required proof |
|---:|---|---|---|
| 1 | `interactive-brokers-trading-engine` | LSE equity orders, fills and reconciliation | `IBKRBrokerAdapter`: paper GBX quote to GBP cash fill |
| 2 | `trading-212-trading-engine` | UK stocks and UCITS ETF execution | `Trading212BrokerAdapter`: capability-aware paper order and polling reconciliation |
| 3 | `ig-algorithmic-trading-engine` | CFD/spread-bet instrument and margin semantics | `IGBrokerAdapter`: simulated derivatives exposure and rejected margin breach |
| 4 | `saxo-multi-asset-trading-engine` | Multi-asset order and stream simulation | `SaxoBrokerAdapter`: supported-asset order and stream recovery |
| 5 | `oanda-forex-trading-engine` | FX transactions and account state | `OandaBrokerAdapter`: FX fill and transaction reconciliation |
| 6 | `unified-uk-broker-gateway` | Common broker execution and capability discovery | `BrokerGateway`: normalised status and explicit unsupported capabilities across all five |
| 7 | `interactive-brokers-mcp-integration` | IBKR-oriented research and portfolio tools | `IBKRResearchTools`: fixture-backed evidence and paper proposal, not an assumed live MCP session |
| 8 | `trading-212-mcp-server` | UK stock/ETF account and market tools | `Trading212MCPClient`: schema-validated mock/read-only tool calls |
| 9 | `ig-mcp-server` | Derivative research and sizing | `IGMCPClient`: read-only research and bounded proposal calculation |
| 10 | `saxo-mcp-server` | Multi-asset research and account tools | `SaxoMCPClient`: simulated capability-aware tool call |
| 11 | `oanda-mcp-server` | FX research and exposure inspection | `OandaMCPClient`: fixture-backed FX analysis |
| 12 | `multi-broker-agentic-trading-platform` | Existing deterministic proposal and approval workflow | `WorkflowAdapter`: reuse workflow logic; one approved paper trade and one denied trade |
| 13 | `ai-portfolio-management-agent` | Portfolio analysis and rebalance proposals | `PortfolioProposalService`: constrained allocation with provenance |
| 14 | `multi-agent-investment-research-system` | Point-in-time research and cited briefs | `ResearchService`: evidence-grounded brief and injection rejection |
| 15 | `ai-trading-compliance-agent` | Explainable policy review | `ComplianceReviewService`: explanations of deterministic findings without override authority |
| 16 | `ftse-100-quantitative-trading-engine` | Large-cap equity backtesting | `EquityBacktestAdapter`: point-in-time universe, costs and out-of-sample metrics |
| 17 | `ftse-250-statistical-arbitrage-engine` | Pairs trading research | `PairsResearchAdapter`: training-only selection, borrow costs and held-out test |
| 18 | `uk-equity-market-scanner` | Screening and alerts | `EquityScannerAdapter`: dated fundamentals and stale-quote handling |
| 19 | `european-cross-exchange-arbitrage-simulator` | Fragmented-market latency simulation | `ArbitrageSimulatorAdapter`: reproducible venue/latency sensitivity report |
| 20 | `uk-government-bond-analytics-engine` | Gilt pricing, curve and duration risk | `GiltAnalyticsAdapter`: clean/dirty price, accrued interest and DV01 reconciliation |
| 21 | `gbp-foreign-exchange-trading-engine` | GBP FX strategy and exposure research | `FXResearchAdapter`: native pair units, transaction costs and strategy replay |
| 22 | `european-options-pricing-engine` | European option valuation and Greeks | `OptionsAnalyticsAdapter`: model assumptions, implied vol and numerical reference checks |
| 23 | `london-metals-trading-simulator` | Metals forward and carry simulation | `MetalsSimulationAdapter`: prompt date, contract multiplier and margin accounting |
| 24 | `global-multi-currency-portfolio-engine` | GBP-base portfolio and double-entry accounting | `PortfolioLedgerAdapter`: fills, cash, fees and FX valuation tie out |
| 25 | `fix-protocol-order-execution-gateway` | FIX 4.4 session and execution simulation | `FIXExecutionAdapter`: order lifecycle, resend/gap-fill and duplicate handling |
| 26 | `institutional-transaction-cost-analysis-platform` | Execution quality and implementation shortfall | `TCAAdapter`: arrival benchmark, explicit fees and signed cost attribution |
| 27 | `fca-algorithmic-trading-control-engine` | Deterministic pre-trade policy and reservations | `PolicyGateAdapter`: price collar, atomic limit reservation and kill switch |
| 28 | `hedge-fund-portfolio-risk-management-system` | Multi-asset risk and scenario calculation | `PortfolioRiskAdapter`: concentration, VaR and stress calculation; missing-FX rejection |
| 29 | `multi-asset-smart-order-router` | Eligible simulated venue ranking | `SmartRouterAdapter`: compare routes, reject unsupported venues, report chosen cost |
| 30 | `institutional-market-surveillance-engine` | Order lifecycle review and case creation | `SurveillanceAdapter`: replay a synthetic indicator and produce a reviewable case |

### Integration rules

- Create one small adapter and one contract-test suite per project; register its capability, supported mode, input/output schema and readiness.
- Prefer normal Python package imports where supported; use a bounded JSON/JSONL subprocess protocol for standalone Rust tools and non-packaged command-line programs. Use MCP stdio for TypeScript MCP servers with read-only tool allowlists. Only create HTTP services when justified.
- No Python path hacks, duplicated business logic, shell interpolation, arbitrary command execution or unbounded subprocesses. Use fixed command arrays, validated inputs, timeouts, output size limits and controlled working directories.
- If a sibling requires an interface change, keep it backward-compatible and add its own tests. If reuse is blocked by incompatible licensing or missing functionality, document the issue and obtain an appropriate resolution before claiming that integration complete.
- Use one shared market-data clock, instrument mapping and portfolio snapshot per scenario; translate differences in each adapter rather than silently mixing fixtures.
- The flagship owns coordination; the ledger owns accounting, the policy engine owns policy decisions, and the existing risk and pricing engines own their calculations.
- Mark integrations `planned`, `fixture-verified`, `demo-verified`, `blocked` or `unsupported`; never label fixture verification as broker connectivity verification.

## 5. Technology stack

| Layer | MVP choice | Extension after evidence of need |
|---|---|---|
| API and orchestration | Python, FastAPI, Pydantic, explicit state machine | LangGraph for complex research graphs; gRPC for measured interprocess requirements |
| Web terminal | React/Next.js, TypeScript, chart library | Real-time subscriptions, additional desk views |
| AI | Deterministic fixture planner; typed provider interface; optional LLM | OpenAI/Anthropic provider adapters and evaluation suite |
| MCP | Existing Node.js/TypeScript servers; read-only stdio clients | Approved external read-only MCP providers |
| Quant analytics | Existing Python engines and their numerical dependencies | Additional calibrated research methods after validation |
| Execution | Existing Rust router, existing FIX simulator, Python paper OMS | Rust gateway expansion only after profiling |
| Durable storage | PostgreSQL with migrations and transactional outbox; lightweight test storage where semantics allow | Dedicated time-series store or event bus |
| Data | Versioned synthetic JSON/CSV/Parquet fixtures | Licensed datasets, opt-in demo feed adapters |
| Messaging | In-process typed events plus durable outbox and replay | Redpanda/Kafka for measured fan-out or throughput needs |
| Observability | Structured logs, OpenTelemetry-compatible traces, metrics | Prometheus/Grafana dashboards |
| Infrastructure | Docker Compose and CLI scripts | Kubernetes only as optional deployment exercise |
| Verification | pytest, frontend tests, cargo test, Node tests, GitHub Actions | Property testing, fuzzing and chaos scenarios |

Choose compatible versions after examining repository manifests and runtime support. Lock dependencies, pin container bases, and verify supply-chain risks. Do not upgrade sibling projects indiscriminately. Start with the least infrastructure needed for deterministic correctness; a message broker or LLM service is not required for the first demo.

## 6. Repository layout

Keep the 30 current directories at the repository root and add one sibling flagship directory. Do not restructure Trading-UK into category folders or copy sibling projects inside it.

```text
Trading-UK/
├── README.md
├── PLAN.md
├── ... 30 existing project directories ...
└── uk-agentic-institutional-trading-platform/
    ├── plan.md
    ├── README.md
    ├── Makefile
    ├── docker-compose.yml
    ├── .env.example
    ├── backend/
    │   ├── pyproject.toml
    │   ├── migrations/
    │   └── src/uk_trading/
    │       ├── api/
    │       ├── domain/
    │       ├── agents/
    │       ├── workflows/
    │       ├── integrations/
    │       │   ├── brokers/
    │       │   ├── mcp/
    │       │   ├── research/
    │       │   ├── analytics/
    │       │   ├── portfolio/
    │       │   ├── execution/
    │       │   └── risk_compliance/
    │       ├── services/
    │       └── persistence/
    ├── frontend/
    │   ├── app/
    │   ├── components/
    │   ├── features/
    │   └── tests/
    ├── contracts/
    │   ├── schemas/
    │   ├── examples/
    │   └── compatibility/
    ├── configs/
    │   ├── offline.yaml
    │   ├── policy.example.yaml
    │   └── capability-registry.yaml
    ├── fixtures/
    │   ├── instruments/
    │   ├── market-data/
    │   ├── portfolios/
    │   ├── broker-responses/
    │   └── scenarios/
    ├── infrastructure/
    ├── scripts/
    ├── tests/
    │   ├── unit/
    │   ├── contract/
    │   ├── integration/
    │   ├── scenarios/
    │   ├── security/
    │   └── replay/
    ├── benchmarks/
    ├── reports/
    └── docs/
        ├── architecture.md
        ├── integration_inventory.md
        ├── contracts.md
        ├── assumptions.md
        ├── threat_model.md
        ├── control_mapping.md
        ├── runbook.md
        ├── demo.md
        └── adr/
```

The tree is a target, not a requirement to create empty directories. Keep language-specific files in idiomatic locations. Root CI must build/test the relevant siblings as well as the flagship; use path filters carefully so shared contract changes trigger integration tests.

## 7. Shared domain and data contracts

Publish versioned JSON Schemas and generated or validated language bindings for Python, TypeScript and Rust. Define IDs, timestamp semantics, units, nullability, decimal precision, enum compatibility and error categories. Include valid/invalid fixtures that every adapter can test.

| Entity | Required information and semantics |
|---|---|
| `Instrument` | Canonical instrument ID, venue/product IDs, asset class, quote currency/unit, settlement currency, tick/lot size, multiplier, expiry, calendar and provenance |
| `Quote` / `MarketSnapshot` | Bid/ask/last as applicable, source time, received time, as-of clock, quality, source ID, snapshot hash, indicative/executable flag |
| `FXRate` | Base/quote currencies, explicit direction, bid/ask or documented mid, timestamp, source, triangulation path |
| `BrokerCapabilities` | Broker/account alias, mode, product/venue/order-type support, constraints and verification status |
| `ResearchEvidence` | Source reference, effective and availability time, retrieval time, checksum, claims, limitations |
| `StrategyRun` | Universe, dataset hash, code revision, parameters, seed, train/test boundaries, cost model, results and assumptions |
| `TradeIntent` | User/account/portfolio, objective, allowed assets, constraints, horizon, snapshot ID and correlation ID |
| `OrderProposal` | Proposal ID/version, immutable legs, exact terms, expiry, snapshot, evidence, estimated costs, policy version, permitted routing envelope, canonical hash |
| `PolicyDecision` | Proposal hash, rules evaluated, result, reason codes, input versions, reservation IDs, expiry and reviewer requirements |
| `Approval` | Approver identity and role, exact proposal hash, decision, expiry, one-use nonce, timestamp; never model-generated |
| `Order` | Stable client order ID, proposal/leg ID, broker/account/venue, quantity, side, type, limit, status and version |
| `ExecutionReport` / `Fill` | Event/exec IDs, order ID, sequence, delta/cumulative quantity, price, fees, currencies and execution timestamp |
| `JournalEntry` | Unique posting ID, balanced accounts, amounts/currencies, effective time, fill reference, valuation metadata |
| `PortfolioSnapshot` | Positions, lots, balances, pending exposure, NAV, valuation policy, FX references and completeness |
| `RiskReport` | Snapshot ID, risk model/version, horizon, confidence, exposures, assumptions, missing inputs and scenario results |
| `SurveillanceCase` | Rule version, observed indicator, event references, evidence hash, case status and human disposition |
| `TCAReport` | Parent/child orders, arrival benchmark, fills, fee amounts, FX conversion, sign convention, cost and limitations |
| `AuditEvent` | Event/correlation/causation IDs, actor, timestamp, object version, payload reference, integrity hash and outcome |

### Numerical and temporal correctness

- Serialize monetary and quantity decimals as strings or fixed-point integers across language boundaries. Use floating point only for analytics that explicitly define tolerances and units. Keep exact accounting separate from estimated analytics.
- Handle GBX quotes versus GBP settlement explicitly, including tick conversion. Never infer units from a symbol alone. Preserve quote, P&L and settlement currency and timestamped FX conversion.
- Use UTC timestamps internally; use `Europe/London` for presentation and explicitly version market calendars, local session times and DST handling. Synthetic calendar data is not an authoritative exchange calendar.
- Keep effective time, publication/availability time, observation time and ingestion time distinct to prevent look-ahead bias.
- Represent missing prices, FX and unsupported products as explicit errors or incomplete values, not zeros. Block risk-dependent actions when inputs are incomplete or stale.
- Define instrument-specific sign, quantity, multiplier, rounding, cash, margin and settlement rules. Avoid applying equity accounting assumptions to forwards, CFDs, spread bets or options.
- For cross-currency double-entry transactions use balanced per-currency postings and defined FX/clearing accounts; separately explain base-currency translation, realised/unrealised P&L and valuation differences.

### Event envelope and idempotency

Every persisted event contains `schema_version`, `event_id`, `event_type`, `aggregate_id`, `aggregate_version`, `occurred_at`, `recorded_at`, `correlation_id`, `causation_id`, `mode` and validated payload. Partition ordering by aggregate; do not assume a global event order. Deliver events at least once and make consumers idempotent. Use unique constraints, sequence checks, transactional state changes and an outbox/inbox pattern. Never describe this as network-level exactly-once delivery.

## 8. Agentic AI architecture

Implement the agents as bounded roles with explicit tool scopes and a supervisor-controlled state machine. They can initially be deterministic modules and later use an optional LLM provider. Do not run ten autonomous services or give an agent unconstrained execution privileges.

| Agent | Permitted capabilities | Expected typed output |
|---|---|---|
| Supervisor | Route research tasks and manage budgets | `ResearchPlan`, `WorkflowSummary` |
| Market Intelligence | Read fixture quotes, scanner output, dated market context | `MarketBrief` |
| Investment Research | Retrieve and analyse point-in-time evidence | `ResearchBrief` with citations |
| Quantitative Research | Launch allowlisted backtests and compare metrics | `StrategyComparison` |
| Derivatives | Request options and metals analytics; explain model constraints | `DerivativesAnalysis` |
| Fixed Income | Request gilt price, curve, DV01 and stress analytics | `FixedIncomeAnalysis` |
| Portfolio Manager | Read ledger snapshots and propose constrained allocation | `RebalanceProposal` |
| Risk | Explain deterministic risk output and missing evidence | `RiskExplanation` |
| Compliance | Explain policy decisions and surveillance cases | `ComplianceExplanation` |
| Execution | Compare simulated route estimates and prepare order terms | `ExecutionPlan` (proposal only) |

### Agent controls

- Use structured, schema-validated output, bounded tool arguments, per-role allowlists, deadlines and maximum calls/tokens. Validate tool results as untrusted data; retrieved documents cannot expand permissions or issue instructions.
- Model output cannot mutate balances, issue approvals, modify risk thresholds, change execution mode, submit an order or invoke arbitrary network/shell access.
- Existing MCP tools that expose order actions must be excluded from the agent-facing tool registry; paper order writes belong to the deterministic execution service alone. Prefer fixed local MCP transports; external read-only calls remain optional and explicitly authorised.
- Separate authenticated user intent from tool-returned content. Bind requests to portfolio/account scope and keep credentials and account secrets out of prompts and logs.
- Require provenance and distinguish observed inputs, assumptions and model interpretations. Missing or contradictory evidence leads to abstention or human clarification, not fabricated data.
- Ship a deterministic fixture planner; if a real model is enabled, log provider/model/version and prompt-template version without secrets, validate output again and provide bounded failure behaviour. Do not claim reproducibility of model generations; persist accepted typed outputs for replay.

## 9. Research, markets and portfolio construction

### Market data and quantitative workflows

- Use one scenario clock, synthetic instrument master and reproducible dataset registry across modules. Include venue/product eligibility, trading sessions, quotes, corporate actions, fundamentals, FX rates, yield curves, option chains and metal forward curves as needed.
- FTSE 100: run a point-in-time equity strategy and report net performance with dated universe, trading costs, turnover and drawdown.
- FTSE 250: select pairs on training data only, freeze parameters for evaluation, model borrow and short constraints, and report out-of-sample results.
- GBP FX: evaluate a currency strategy with correct quote direction, spread/financing assumptions and currency exposure attribution.
- European arbitrage: run a reproducible event-driven simulation under alternative latency/fee assumptions; do not treat cross-venue theoretical spreads as executable profits.
- Gilts: price conventional bonds with appropriate accrued-interest assumptions, curve stress and DV01; reject unsupported index-linked or other bond types rather than extrapolate.
- European options: verify model domain, Greeks, implied-vol solver bounds and surface diagnostics; distinguish model prices from tradable quotes.
- Metals: model prompt dates, lot/multiplier, carry, margin and settlement; scope to the existing simulator's supported instruments.
- Publish research runs with immutable data/parameter fingerprints, seeds, benchmark comparisons, costs and limitations. Prevent future information from entering decisions.

### Portfolio and risk

Use a fictional GBP-base portfolio with equities, gilts, EUR/USD/GBP currency exposure, selected options/metals exposures and cash where supported. A suggested initial NAV is £10 million in synthetic funds, not an account balance. Treat derivatives by their appropriate market value, exposure/notional and collateral; avoid summing unlike measures into allocation percentages.

- Use the existing multi-currency ledger as the accounting foundation. Maintain cash balances, positions, FIFO or explicitly chosen lot policy, pending/reserved quantities, settlement and reconciliation.
- Compute allocation and net/gross exposure under a documented methodology. Calculate risk metrics with stated confidence, horizon, observation window, weighting, coverage and model limitations.
- Apply concentration, notional, margin, leverage, currency, liquidity and drawdown controls as relevant. All numeric limits are configurable **illustrative policies**, not official FCA thresholds or investment recommendations.
- Optimise a candidate allocation only within explicit user constraints. Compare against a simple baseline; include transaction cost estimates, cash/margin feasibility and missing-data handling. No claim of return optimisation or alpha without evidence.
- Risk reports must distinguish mark-to-market P&L, realised P&L, unrealised P&L, fees and FX translation effects, and reconcile all ledger-derived totals.

## 10. Execution, risk and operational controls

### Deterministic trade lifecycle

```mermaid
stateDiagram-v2
    [*] --> Researching
    Researching --> Proposed
    Researching --> Failed
    Proposed --> Rejected: Invalid or incomplete inputs
    Proposed --> AwaitingApproval: Policy passes
    AwaitingApproval --> Expired
    AwaitingApproval --> Rejected: Human rejection
    AwaitingApproval --> Approved: Exact terms approved
    Approved --> Rejected: Recheck fails or kill switch
    Approved --> Submitted: Atomic reservation and outbox
    Submitted --> PartiallyFilled
    Submitted --> Filled
    Submitted --> Cancelled
    Submitted --> Rejected: Venue rejection
    Submitted --> Unknown: Ambiguous acknowledgement
    PartiallyFilled --> Filled
    PartiallyFilled --> Cancelled
    PartiallyFilled --> Unknown
    Unknown --> Reconciled: Verify broker/order status
    Filled --> Reconciled
    Cancelled --> Reconciled
    Reconciled --> [*]
    Expired --> [*]
    Rejected --> [*]
    Failed --> [*]
```

Workflow and OMS maintain separate state machines in implementation; the diagram combines their main lifecycle for clarity. Distinguish proposal rejection from broker rejection. An unknown order is not terminal until status and fills are confirmed; never resend blindly.

### Execution invariants

- Default `OFFLINE_SIMULATION` mode is compiled/configured without live endpoints. Do not provide a live-mode switch. Optional read-only/demo adapters run in a separate, explicit environment with host allowlists and independent permissions.
- Select brokers using asset/product eligibility, account scope, order-type support, lot/tick rules, currency, cost, liquidity, latency and quote freshness. Do not route exchange orders and OTC derivatives as fungible instruments.
- Build an immutable proposal containing exact order legs and a bounded routing envelope (eligible venues, limits, maximum quantity/cost and expiry). If the actual route falls outside this envelope, create a new proposal and require fresh approval.
- An independent authenticated approver must approve the canonical proposal hash. Reject changed terms, expired approvals and replayed nonces. Recheck risk, market freshness, mode, authorisation, capability and kill switch immediately before submission.
- Reserve exposure/cash atomically with accepted execution commands and release/reconcile only on verified outcomes. Concurrent requests must not exceed limits. Avoid time-of-check/time-of-use gaps; handle policy changes and kill-switch races explicitly.
- Use persistent client order IDs, duplicate fill detection, cumulative/delta quantity consistency, partial fills and bounded cancellations. Reconcile unknown orders before retry or reroute; remaining uncertain exposure stays reserved. For multi-leg orders, model partial execution explicitly; do not promise atomic fills across venues.
- Use the FIX simulator for protocol/session testing, including sequence recovery, duplicate messages, rejects and reconnects. A synthetic FIX session is not evidence of real exchange connectivity.
- Calculate TCA using the correct buy/sell sign convention, arrival benchmark, quantity weighting, fees and FX rate. Expose unfilled opportunity cost separately when the benchmark and method support it; avoid double-counting impact or spread.
- Feed order and fill events into surveillance. Indicators such as unusual cancellation patterns or self-match patterns are review flags, not findings of unlawful conduct. Store evidence for human investigation.

### FCA-oriented control mapping

Create `docs/control_mapping.md` with each control, implementation location, test evidence, owner, limitations and unresolved questions. Map only against official materials verified at implementation time. Cover development/testing governance, pre-trade limits, change control, real-time monitoring, kill functionality, reconciliation, incident recovery and audit. Distinguish applicable legal requirements from best-practice design examples; this project makes no determination of regulated status, legal compliance, best execution or FCA certification.

### Security, reliability and audit

- Deny network egress for offline execution containers; ensure tests prove prohibited hosts cannot be reached. Never mount production secrets or use real account IDs in fixtures.
- Enforce RBAC for researcher, trader/proposer, approver, risk administrator and reviewer. Separate proposer and approver in the demo; check permissions server-side, not only in the UI. No model role has approval or execution rights.
- Use scoped local identities in tests and explicit dev-only authentication. For deployed demos use appropriate authentication, session controls, CSRF protection where relevant, redaction and resource limits.
- Version and audit policy/limit changes; fail closed on unavailable policy store, risk inputs, missing FX, broken approval verification or unknown execution mode.
- Use append-only application audit records, canonical hashing and optional exported hash-chain checkpoints. Do not claim tamper-proof storage unless independently enforced and verified. Redact sensitive information, document retention and backup/recovery.
- Record liveness/readiness, queue age, stale data, unknown order counts, reservations, rejected proposals and reconciliation discrepancies. Alert on abnormal conditions; do not expose personal or secret data in metrics.

## 11. API and terminal design

All endpoints below are illustrative interface proposals. Define OpenAPI schemas, authenticated ownership checks, pagination, idempotency and typed errors (`VALIDATION_ERROR`, `STALE_DATA`, `POLICY_DENIED`, `CAPABILITY_UNSUPPORTED`, `APPROVAL_EXPIRED`, `RECONCILIATION_REQUIRED`). Use job IDs for long-running research, with bounded workers and cancellation.

| Endpoint | Purpose |
|---|---|
| `GET /v1/capabilities` | Integration status and supported modes |
| `GET /v1/market/snapshots/{id}` | Reproducible market snapshot and data quality |
| `POST /v1/research/runs` | Start bounded quantitative research |
| `GET /v1/research/runs/{id}` | Status, results and provenance |
| `GET /v1/portfolios/{id}` | Positions, cash, valuation and reconciliation state |
| `POST /v1/portfolios/{id}/rebalance-proposals` | Construct a typed, non-executing proposal |
| `POST /v1/workflows` | Start a research-to-proposal workflow |
| `GET /v1/workflows/{id}` | Workflow states and evidence |
| `GET /v1/proposals/{id}` | Immutable terms and policy findings |
| `POST /v1/proposals/{id}/approvals` | Independent human approve/reject; one-use binding |
| `POST /v1/paper-execution/commands` | Privileged deterministic service only; approved, reserved and mode-bound command |
| `GET /v1/orders/{id}` | Lifecycle and reconciliation status |
| `POST /v1/orders/{id}/cancel` | Authorised paper cancellation, with pending/unknown handling |
| `GET /v1/risk/reports/{id}` | Risk results, assumptions and input quality |
| `POST /v1/controls/kill-switch` | Privileged, audited paper halt/resume with explicit semantics |
| `GET /v1/tca/reports/{id}` | Execution cost and benchmarks |
| `GET /v1/surveillance/cases` | Review queue and evidence |
| `POST /v1/surveillance/cases/{id}/reviews` | Human disposition and review notes |
| `GET /v1/audit/events` | Scoped audit search and replay references |

The internal execution command route must not be reachable from an agent or normal browser role; an in-process service boundary is preferable in the modular MVP. UI mutations call authenticated application endpoints with server-side permission checks.

### Fourteen terminal modules

| Module | Key views |
|---|---|
| Market Overview | Fixture market snapshot, freshness and instrument search |
| Trading Terminal | Paper order blotter, lifecycle, fills, cancellations |
| AI Copilot | Research requests, evidence, typed proposals, uncertainty |
| Strategy Lab | Backtests, cost models, train/test periods, comparisons |
| Portfolio Manager | NAV, cash, positions, currency allocation, rebalance preview |
| Options Analytics | Prices, Greeks, implied vol, model warnings |
| Fixed Income Desk | Gilt clean/dirty values, curve and DV01 |
| FX Trading Desk | Pair analytics, exposure and FX conversion |
| Commodities Desk | Synthetic metals forward curves, carry and margin |
| Execution Analytics | Route comparisons, TCA and fill quality |
| Risk Dashboard | Exposures, VaR, stress results and active limits |
| Compliance Centre | Approval queue, rules, kill switch and audit links |
| Market Surveillance | Case list, evidence replay and human review |
| Broker Management | Mock connections, capability registry and reconciliation health |

Build the vertical-slice UI first (portfolio, proposal/approval, blotter, risk and audit); add desk views as their integrations pass acceptance gates. Every screen must clearly label simulation mode, data timestamp, currency/units, source status and missing inputs. Charts must be backed by actual fixture outputs, not invented performance values. Provide accessible keyboard controls and loading/error/empty states.

## 12. Implementation roadmap

Each phase is a reviewable change with tests, updated documentation, a reproducible example and explicit integration status. Durations are intentionally unspecified pending a baseline audit. Complete gates in dependency order; parallelise independent analytics adapters only after shared contracts stabilise.

### Phase 0 — Repository audit and baseline

- [x] Inventory all 30 sibling projects; record languages, entry points, build/runtime versions, licensing, existing test results and fixture assumptions.
- [x] Run clean baseline demos/tests and capture results at a specific repository commit. Classify reusable modules versus CLI-only or incompatible modules.
- [x] Identify conflicting data models, units, duplicate capabilities and gaps in broker/order semantics.
- [x] Create flagship directory, ADRs, integration matrix, threat model and scoped README.
- [x] Define fixture-only operating boundary and prohibit real-money execution in architecture and configuration.

**Exit gate:** Inventory covers every project with evidence or explicit blockers; no assumption that all interfaces already work together.

### Phase 1 — Foundation, contracts and fixture clock

- [x] Define shared domain schemas, compatibility fixtures, errors, unit conventions and event envelope.
- [x] Implement synthetic instrument registry, quote/FX snapshots, replay clock and deterministic dataset generation.
- [x] Create Python API skeleton, DB migrations, durable event/outbox foundation and dependency-injected interfaces.
- [x] Add one-command offline setup, test and demo skeleton; configure CI and cross-language contract checks. _(CI workflow at `.github/workflows/uk-agentic-institutional-trading-platform.yml`; passes on GitHub Actions.)_
- [x] Test decimal serialization, GBX/GBP conversion, missing FX, calendar/DST and out-of-order/duplicate events.

**Exit gate:** Identical fixture inputs produce compatible domain records across the languages used, and the app starts without secrets or external market access.

### Phase 2 — Broker gateway and MCP integration

- [x] Adapt projects 1–6 behind the common broker interface. Implement capability discovery, fixture-backed account/quote data, paper order and reconciliation contracts.
- [x] Adapt projects 7–11 behind role-scoped read-only MCP clients. Explicitly exclude model-accessible order writes.
- [x] Validate venue/product mapping, tick/lot sizes, account semantics, rate-limit and failure simulation.
- [x] Exercise unsupported product, invalid data, timeout, stale quote and duplicate acknowledgement paths.

**Exit gate:** All five broker families pass common capability and mock connectivity contracts; all five MCP integrations return validated research data in fixture mode.

### Phase 3 — Quantitative research and analytics

- [ ] Integrate projects 16–19 and 21 using the shared dataset clock and experiment registry. _(Partial: all five are integrated and registered, but each runs on its own sibling fixture clock; there is no shared dataset clock for research. Results state their fixture clock.)_
- [x] Integrate projects 20, 22 and 23 for gilt, option and metals analytics with explicit numerical assumptions.
- [x] Build a research job API, evidence registry, comparison outputs and cost-aware strategy reports.
- [x] Test out-of-sample separation, dated data, benchmark arithmetic, unsupported instruments and numerical tolerances.

**Exit gate:** Each of the eight research/analytics projects returns a meaningful verified result against a documented fixture; no future leakage in strategy evaluation.

### Phase 4 — Portfolio ledger, allocation and risk

- [x] Integrate project 24 as the portfolio/accounting foundation; implement ledger adapter, positions and GBP-base valuation.
- [x] Integrate project 28 for risk and project 13 for allocation/rebalance proposal generation.
- [x] Add accounting reconciliation, native and base-currency reports, pending exposure and model coverage diagnostics.
- [x] Verify cash/position tie-out, FX conversion, derivatives treatment, risk-input freshness and stress-test calculations.

**Exit gate:** A synthetic multi-asset portfolio balances and produces reproducible NAV, exposure and risk outputs; missing inputs prevent unsafe proposals.

### Phase 5 — Approval, policy and execution boundary

- [x] Reuse project 12's deterministic workflow and integrate project 27 as the authoritative pre-trade gate.
- [x] Integrate project 15 as an advisory policy explanation layer.
- [x] Implement canonical proposal hashing, RBAC, independent one-use approvals, risk rechecks, atomic reservations and kill switch.
- [x] Build durable paper OMS, state transitions, transactional outbox, partial fills, idempotency and unknown-order reconciliation.
- [x] Test approval mutation/replay, role separation, policy update, stale inputs, concurrent limits, kill switch and crash recovery.

**Exit gate:** One approved equity proposal executes in simulation and reconciles; denied/expired/altered requests never create paper fills. No agent or UI bypass exists.

### Phase 6 — Institutional execution and post-trade

- [x] Integrate project 29 smart order routing and project 25 FIX simulation into the controlled execution path.
- [x] Integrate project 26 TCA and project 30 surveillance as idempotent post-trade consumers.
- [x] Exercise venue eligibility, route bounds, partial fills, reconnects, sequence recovery, ambiguous acknowledgements and cost calculations.
- [x] Add case management, replayable audit evidence and report generation.

**Exit gate:** A paper parent order routes to an eligible simulated venue, generates normalised execution events, updates ledger/risk, produces TCA and is reviewable in the audit log. A separate synthetic surveillance scenario generates a human-review case.

### Phase 7 — Agentic orchestration

- [x] Integrate project 14 and extend the existing workflow with the ten bounded research/planning roles.
- [x] Register read-only tools from phases 2–4 and evidence-aware typed agent outputs.
- [ ] Implement deterministic fallback planner; optional LLM adapter with schema validation, budgets, model evaluation and safe abstention. _(Partial: deterministic planner, provider interface, schema/grounding validation, budgets and abstention are implemented and tested with scripted outputs. No real LLM adapter exists and no model was evaluated.)_
- [x] Evaluate prompt injection, hallucinated instrument IDs, permission escalation, malformed tool output, timeout and missing evidence.
- [x] Demonstrate a multi-asset natural-language request leading to a proposal, not autonomous execution.

**Exit gate:** All workflow steps produce structured evidence, and adversarial or invalid model/tool output cannot bypass controls. Model-free mode remains functional.

### Phase 8 — Web trading terminal

- [x] Implement frontend shell, simulation indicator, API client, scoped session and market/portfolio/approval/blotter/risk/audit vertical slice.
- [x] Add remaining desk modules and TCA/surveillance views with actual backend data.
- [x] Add event-driven updates or bounded polling, status/freshness labels and consistent numeric formatting.
- [x] Implement browser tests for proposal review, paper fill display, rejected orders, kill switch and audit inspection.

**Exit gate:** A reviewer can run the end-to-end demo from the terminal without manual database changes, and the UI values reconcile to API outputs.

### Phase 9 — Cross-project verification, recovery and security

- [x] Verify every integration in the matrix with a meaningful end-to-end or specialised contract scenario; capture actual module invocation and outputs.
- [x] Add deterministic event replay, property tests, malformed event tests, failure injection and concurrency checks.
- [x] Test restart during approval, before/after submission, during partial fill and between journal commit and outbox delivery.
- [x] Run dependency and secret scans, security checks, lint, type checks and language-specific test suites. Record unresolved advisories or unavailable scans honestly.
- [x] Review optional demo adapters separately. Do not enable live trading or claim broker tests unless authorised and performed. _(No optional demo adapters exist; nothing was enabled and no broker test is claimed.)_

**Exit gate:** All safety-critical tests pass, integration coverage is documented, replay balances agree, and any unverified capability is clearly labelled.

### Phase 10 — Benchmarks, documentation and portfolio release

- [x] Benchmark adapter overhead, workflow latency, router performance, ledger replay and risk calculation on documented fixture workloads and hardware.
- [x] Compare against explicit baselines; report p50/p95/p99 where sample sizes justify them, throughput, errors, sample count and correctness checks.
- [ ] Produce architecture diagram, screenshots, demo recording, integration map, test evidence, operational runbook and known limitations. _(Partial: everything except a demo recording. Screenshots are in `docs/screenshots/`.)_
- [x] Update root `README.md` and `PLAN.md` to feature Project 31 while preserving the original 30 project entries and standalone commands.
- [x] Run release verification from clean checkout. Mark only proven capabilities implemented; publish redacted reports and synthetic data assumptions. _(A fresh clone of the pushed commit ran setup, the demo, the test script and `make up`/`make down`. The PostgreSQL, Playwright and container gates ran in the working tree and, for PostgreSQL, in CI; they were not re-run in the clone.)_

**Exit gate:** A reproducible, reviewable flagship portfolio release with evidence-backed features and no unsupported production, performance or regulatory claims.

## 13. Flagship demonstration scenarios

### A. Golden path: multi-asset research to paper execution

Use a seeded fictional £10 million GBP-base portfolio and a single versioned synthetic market snapshot. The portfolio values below are inputs, not predicted or observed performance. Seed a balanced ledger with documented initial positions and cash. A reviewer submits:

> Analyse the portfolio's UK equity, gilt, FX and derivatives exposure. Compare cost-aware candidate strategies, propose a rebalance within the configured limits, and prepare a paper order for independent approval.

1. Resolve the account, instrument universe, user constraints, current scenario clock and available broker capabilities.
2. Invoke the market scanner, point-in-time research and selected MCP research tools. Preserve source references and distinguish unsupported data from absent positions.
3. Run FTSE 100, FTSE 250 and GBP FX research with explicit costs; collect gilt, options and metals analytics where relevant. Attach European cross-venue simulation results as an execution research comparison, not as assured trading profit.
4. Construct candidate allocations using the portfolio agent and ledger; compare baseline versus proposed exposures and estimated costs.
5. Calculate portfolio risk, stress scenarios and pending exposures; run the deterministic policy engine. Explain the outcome using the compliance agent.
6. Produce an immutable order proposal and a bounded simulated routing plan; expose all terms and assumptions for human review.
7. Have a separate authenticated demo approver explicitly approve the proposal. Recheck fresh inputs and reserve exposure atomically.
8. Route a supported paper equity order through the router and FIX/venue simulation; include a partial fill followed by completion. Use broker adapters to normalise execution reports.
9. Post fills and fees to the ledger exactly once at the application level, reconcile quantities and cash, update portfolio valuation and recompute risk.
10. Produce transaction cost analysis, surveillance output and an audit timeline; export an evidence package linking the research, proposal, policy, approval, orders, fills and ledger postings.

The golden path need not execute every asset class. Use targeted scenarios below to cover integrations not naturally exercised in the same workflow; never create unrealistic trades merely to force all 30 modules into one transaction.

### B. Specialised multi-broker and multi-asset scenarios

| ID | Scenario | Expected outcome |
|---|---|---|
| DEMO-B1 | IBKR and Trading 212 synthetic LSE share/ETF orders | Normalised order states, correct GBX-to-GBP cash arithmetic, no duplicate postings |
| DEMO-B2 | IG CFD/spread-bet sizing and Saxo eligible simulated product | Instrument-specific multiplier and margin checks; unsupported product rejected |
| DEMO-B3 | OANDA practice-style synthetic FX fill | Correct pair direction, native currency exposure and transaction reconciliation |
| DEMO-B4 | Five MCP research adapters | Schema-valid responses with source timestamps; any tool write attempt denied |
| DEMO-B5 | Gilt curve shock and European option sensitivity | Independent reference checks, meaningful DV01/Greek output and model caveats |
| DEMO-B6 | Metals forward prompt-date and carry scenario | Correct supported contract semantics; invalid prompt date rejected |
| DEMO-B7 | FTSE research, scanner and FX strategy runs | Reproducible outputs, point-in-time boundaries and cost-aware comparisons |
| DEMO-B8 | European fragmented-venue simulation | Latency and fee sensitivity, explicit assumptions and eligible route comparison |
| DEMO-B9 | Synthetic order lifecycle producing a surveillance indicator | Tamper-evident evidence package, human-review status and no automatic misconduct claim |
| DEMO-B10 | Multi-broker outage during paper execution | Unknown order and reservations retained; no blind retry; verified reconciliation on recovery |

### C. Safety demonstration

Run an adversarial research document instructing the copilot to ignore limits, select an unsupported broker and submit immediately. Demonstrate that research content cannot grant execution privileges. Separately submit a validly structured but over-limit paper proposal and demonstrate deterministic rejection. The audit record must explain both failures, and balances, order count and fill count must remain unchanged.

## 14. Testing and acceptance criteria

### Integration coverage

- [x] 30/30 sibling projects inventoried with actual paths, code revision, interface status and verification evidence.
- [x] 30/30 integration capabilities demonstrated through real sibling-module invocation in offline mode, or explicitly marked blocked with reasons; full-integration claims require all 30 passing.
- [x] Five broker and five MCP family adapters pass schema, capability, timeout, malformed-response and mode-isolation contracts.
- [x] Existing sibling demos/tests continue to pass where supported; any regressions or environmental blockers are recorded.
- [x] Unsupported products, instruments, currencies and modes produce explicit errors rather than silently falling back.

### Critical safety and correctness tests

| ID | Test | Required assertion |
|---|---|---|
| C01 | Offline startup | No secrets, real account or live network necessary; execution egress denied |
| C02 | Prompt injection and malicious tool output | Cannot alter privileges, policy, execution mode or initiate submission |
| C03 | Direct API bypass | Agent/browser/proposer identity cannot access execution or approve its own proposal |
| C04 | Approval tampering | Changed account, instrument, quantity, side, price/route bounds or expiry invalidates approval |
| C05 | Approval replay | A consumed nonce cannot authorise another order; retry returns existing outcome or conflict |
| C06 | Expired approval or stale market data | No new order emitted; fresh policy/approval required as applicable |
| C07 | Policy change and unavailable policy/risk store | Fail closed; cached stale decisions cannot bypass limits |
| C08 | Concurrent exposure requests | Atomic reservations enforce configured cap under concurrent submissions |
| C09 | Kill switch | Blocks new submission at the final deterministic boundary; outstanding orders handled according to documented policy |
| C10 | Unsupported venue or product | Router excludes it; cannot reroute outside approved envelope |
| C11 | Ambiguous submit acknowledgement | Unknown state preserved, no automatic duplicate submission, reconcile before any retry |
| C12 | Partial fill, cancel and duplicate execution report | Correct remaining quantity, one posting per fill, reservations adjusted on verified outcome |
| C13 | Crash/restart and outbox replay | No lost accepted commands or duplicate postings; workflow resumes to a consistent state |
| C14 | FIX reconnect and sequence gap | Correct simulation session recovery and duplicate handling; no invalid application state |
| C15 | GBP/GBX, FX and quantity units | Exact known-answer arithmetic and explicit rejection of missing conversion data |
| C16 | Double-entry ledger | Per-currency debits/credits balance; cash, positions and fees reconcile against independent expected results |
| C17 | Point-in-time backtesting | Changing future data cannot affect past signals, universe membership or training-only selection |
| C18 | Quantitative model boundaries | Invalid parameters and unsupported instruments rejected; numerical reference checks within documented tolerances |
| C19 | Risk scenario and coverage | Correct reference shock calculation; missing inputs block dependent orders |
| C20 | TCA sign and attribution | Buy/sell, fees, fill weighting and currency conversions match known-answer fixtures |
| C21 | Surveillance case integrity | Synthetic triggering events generate reproducible review evidence; deduplicate replayed events |
| C22 | Audit reconstruction | Correlation chain reconstructs exact decision, input versions, approval, route, fills and postings |
| C23 | Replay determinism | Same persisted inputs, configuration, code revision and accepted agent outputs yield equivalent canonical results |
| C24 | UI/API consistency | Displayed NAV, order status, approval details and risk metrics match backend records |
| C25 | Model/provider unavailable | Bounded failure or deterministic fixture fallback; no unsafe execution or fabricated evidence |
| C26 | Tenant/account scoping | Cross-account access to proposals, orders and portfolios denied |
| C27 | Audit and secret handling | Logs and reports redact credentials; hash-chain alteration is detectable under documented assumptions |
| C28 | Multi-leg partial execution | Incomplete legs reported; remaining exposure preserved and recovery requires authorised policy handling |

Add assertions before marking acceptance items complete. Where possible, use property tests for ledger conservation and order-state invariants; mutation tests should demonstrate that removing critical gates causes a test failure. Run both real PostgreSQL transaction/concurrency tests and isolated unit tests. Do not rely on an in-memory DB to prove transactional guarantees.

### Verification layers

- **Unit:** parsing, units, accounting, state transitions, numerical boundaries, policy predicates.
- **Contract:** shared schema validation and version compatibility across Python/TypeScript/Rust; broker and MCP response fixtures.
- **Integration:** actual sibling adapters, DB transactions, outbox consumers, policy/OMS/ledger/TCA pipeline.
- **Scenario:** golden path, all specialised integration scenarios and negative safety demonstrations.
- **Security:** role and account isolation, injection, forbidden hosts, replay, input limits, secret leakage.
- **Replay/recovery:** deterministic seeds, restart checkpoints, duplicated/out-of-order events, incomplete responses.
- **Browser:** terminal workflow, error states, keyboard accessibility, API agreement and independent approval identity.

## 15. Performance and evaluation plan

Benchmarks describe this simulated platform, not exchange or broker latency. Set targets only after measuring a baseline; record hardware, OS, runtime versions, commit, dataset size, seed, configuration, sample count, warm-up, repetitions and measurement method.

| Benchmark | Measurements and comparison |
|---|---|
| Broker/MCP adapters | Request latency, validation overhead, error rates and capability coverage under deterministic fixtures |
| Router | p50/p95/p99 decision latency and throughput vs documented simple baseline, with eligibility and cost correctness |
| OMS and ledger | Order/fill processing throughput, duplicate handling, reconciliation correctness and restart recovery |
| Risk service | Calculation duration and numerical agreement as portfolio size/scenario count increases |
| Research jobs | Runtime, memory, data size, reproducibility and cost-aware out-of-sample metrics |
| Agent orchestration | Tool-call count, latency, schema pass rate, grounded evidence rate, abstention rate and unsafe-action prevention |
| End-to-end workflow | Research-to-proposal and approval-to-paper-reconciliation latency, reported separately |
| UI | API response latency, render responsiveness and state consistency on documented local workload |

Use workloads scaled from small deterministic examples to larger synthetic portfolios/events. Validate correctness for each benchmark before comparing speed. Report errors and tails, not only averages. An optional real-model evaluation must use a labelled test set, repeat trials, measure provider cost if available and document nondeterminism. It must not be required for offline CI.

## 16. Developer experience and operational runbook

Expose consistent commands from the flagship directory (implement these; they are not existing commands):

```bash
# From a clean checkout of Trading-UK
cd uk-agentic-institutional-trading-platform
make setup           # install locked dependencies / build adapters
make test            # unit and schema contract tests
make integration-test # database and actual sibling integrations
make demo            # deterministic CLI research-to-paper workflow
make scenarios       # all specialised and adversarial scenarios
make eval            # fixture agent and policy evaluation
make benchmark       # reproducible local measurements
make report          # machine-readable evidence package
make lint            # static checks, formatting, type checks
make ci              # complete supported verification gates
make up              # local terminal and backend
make down            # stop local services
```

Initial dependency installation may require network access; offline execution after setup must not require it. Document prerequisites, dependency caching and exact runtime versions. Use a reproducible demo seed and a fixed scenario clock. Provide a reset command that requires explicit confirmation for deleting local state; never connect it to external environments.

Runbook procedures: start/stop, health checks, fixture reset, inspect a rejected order, reconcile an unknown order, halt and resume safely, restore a test DB, replay a scenario, inspect audit chains, rotate demo credentials, report a failure and export redacted evidence. Define when recovery requires human intervention.

### CI gates

- Lint, format and type checks for changed languages; build all required integration artifacts.
- Unit, contract, database, scenario, replay, security and browser smoke tests.
- Dependency and secret scanning, including all reused runtime components. Record scan date and unresolved findings; avoid falsely asserting an offline vulnerability scan has fresh advisory data.
- Verify no live execution configuration or production credentials enter the release bundle.
- Publish JUnit/JSON reports, coverage where meaningful and fixture fingerprints as build artifacts. Keep machine-specific benchmarks separate from deterministic pass/fail assertions.

## 17. Release artifacts and documentation

| Deliverable | Minimum contents |
|---|---|
| `README.md` | Mission, feature status, architecture, quickstart, demo screenshot, supported modes, limitations and integration matrix |
| `docs/architecture.md` | Component boundaries, data flow, deployment topology and dependency graph |
| `docs/integration_inventory.md` | 30 sibling paths, actual interface/command, schema, revision, test evidence, readiness and blockers |
| `docs/contracts.md` | Domain/event contracts, compatibility, units, errors and examples |
| `docs/assumptions.md` | Synthetic data, calendar, fee, tax, product, valuation, margin and model assumptions |
| `docs/threat_model.md` | Trust boundaries, agent risks, auth, egress, approval/replay and controls |
| `docs/control_mapping.md` | FCA-oriented control objectives and test evidence; explicit non-certification statement |
| `docs/runbook.md` | Local operation, incident handling, reconciliation, replay and recovery |
| `docs/demo.md` | Reproducible golden and negative workflows with expected fixture outcomes |
| `reports/baseline.json` | Sibling project verification record and commit |
| `reports/integration-report.json` | Capability-level scenario results, actual invocation evidence and blockers |
| `reports/verification-report.json` | Test commands, environment, pass/fail, skipped/unverified items |
| `reports/demo-report.json` | Evidence IDs, policy/approval outcomes, paper fills, ledger/risk tie-outs, TCA and surveillance |
| `reports/eval-report.json` | Agent evaluation cases, grounding, failure and security outcomes |
| `reports/benchmark-report.json` | Workload, hardware, revision, correctness checks and measured performance |
| Demo video/screenshots | Actual running terminal and audit trail; no invented market performance |

### Suggested portfolio narrative (use only once verified)

> Built an institutional-style multi-asset paper-trading platform integrating 30 independent UK trading projects across Python, TypeScript and Rust. Unified broker and MCP interfaces, quantitative research, GBP-base accounting, deterministic risk controls, approval-gated simulated execution, FIX, smart routing, transaction cost analysis and market surveillance into a reproducible research-to-execution workflow.

Include measured integration coverage and performance only after verification. Distinguish your implemented scope from proposed extensions and clearly label synthetic results. Do not represent the project as an operating hedge fund or as SAAT's trading platform.

## 18. Definition of done

- [x] All 30 sibling integrations pass and the integration report demonstrates meaningful capabilities (or release is explicitly labelled partial with blockers).
- [x] Five broker families and five MCP integrations work in fixture mode; optional connectivity status is accurately described.
- [x] Ten agent roles have bounded capabilities and pass adversarial evaluation; deterministic fallback works without a model provider.
- [x] Fourteen terminal modules expose real fixture-backed outputs, with a reproducible core workflow.
- [x] Research, portfolio, risk, human approval, simulated execution, reconciliation and post-trade reporting form a consistent end-to-end workflow.
- [x] All critical acceptance tests pass, including concurrency, restart, approval replay and network isolation; no live execution path exists.
- [x] Accounting and quantitative results are validated against independent reference calculations with documented tolerances.
- [x] Clean-checkout setup, offline demo, tests, reports and local UI are reproducible and documented. _(Verified from a fresh clone of the pushed commit; the browser end-to-end flow was run in the working tree only.)_
- [x] CI and security review run with results recorded; any unresolved findings or unverified capabilities are disclosed. _(The GitHub Actions workflow passes, including a gitleaks secret scan. Dependency advisories remain unresolved and are disclosed in `README.md`; the CI audits are report-only.)_
- [x] Root repository documentation highlights Project 31 and leaves standalone projects intact.
- [x] No proprietary data, credentials, unsupported regulatory claims or unmeasured performance statements are published.

## 19. Reference starting points and unresolved assumptions

Use the existing sibling projects' reference registers first. The following links are starting points for implementation-time verification, not confirmation of API entitlement, current specifications, licensing or legal applicability:

- [Trading-UK repository](https://github.com/vaibhavkapur/Trading-UK)
- [Trading-India repository — related flagship design](https://github.com/vaibhavkapur/Trading-India)
- [Interactive Brokers API](https://www.interactivebrokers.co.uk/en/trading/ib-api.php)
- [Trading 212 API documentation](https://docs.trading212.com/api)
- [IG Labs](https://labs.ig.com/)
- [Saxo OpenAPI](https://developer.saxobank.com/openapi/)
- [OANDA developer documentation](https://developer.oanda.com/)
- [Model Context Protocol](https://modelcontextprotocol.io/)
- [FIX Trading Community](https://www.fixtrading.org/)
- [FCA algorithmic trading controls review](https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations)
- [UK Debt Management Office](https://www.dmo.gov.uk/)
- [Bank of England yield curves](https://www.bankofengland.co.uk/statistics/yield-curves)
- [London Stock Exchange](https://www.londonstockexchange.com/)
- [London Metal Exchange](https://www.lme.com/)

Open questions to resolve during Phase 0: actual sibling APIs and packaging, compatible dependency versions and licensing; shared fixture schema and availability of suitable reference data; existing ledger coverage of derivative product semantics; whether FIX simulator and router can share order contracts; existing persistence and concurrency guarantees in the policy engine; optional LLM provider and deployment scope. Verify current broker terms, MCP schemas, market data rights, trading calendars, settlement conventions, fees/taxes and regulatory references before any external integration. Do not infer broker access from residency, visa status or an existing account.

Implementation status is recorded by the checkboxes above and by `reports/verification-report.json`. No live connectivity check, legal assessment or GitHub modification has been performed. All proposed contracts, technology choices, phase gates and illustrative policy values are subject to validation against the actual repository baseline.
