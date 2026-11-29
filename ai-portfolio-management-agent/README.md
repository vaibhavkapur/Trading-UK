# AI Portfolio Management Agent

**Project 13/30 (`Trading-UK`)** — Explainable GBP portfolio analysis and constrained rebalance proposal assistant powered by deterministic risk calculations rather than LLM arithmetic.

> **Default mode:** Offline simulation / read-only. No live trading, brokerage credentials, or external paid data feeds are required. All proposals require human review (`approval_status="HUMAN_REVIEW_REQUIRED"`), and model-controlled approval is strictly disabled (`allow_model_approval=False`).

---

## Quick Start (Zero External Dependencies)

Works straight from a clean checkout on Python 3.9+ with no secrets, no external accounts, and no third-party installs required for the core engine, CLI, offline interactive HTML dashboard, HTTP API, or test suite.

### 1. Run the Offline Demo (Single Command)

```bash
python3 scripts/run_demo.py
```

Generates:
- Terminal summary of the synthetic GBP portfolio, constrained rebalance trade blotter, baseline comparison (`Constrained Rebalance` vs `Buy-and-Hold` vs `Equal-Weight` vs `Benchmark`), 5 stress scenarios, and 4 failure/control verifications (missing FX, stale price, no-trade, hallucinating LLM rejection).
- Standalone offline HTML dashboard: `artifacts/demo_output/scenario_dashboard.html`
- Full typed JSON proposal & scenario suite: `artifacts/demo_output/proposal_base.json`
- Append-only JSONL audit log: `artifacts/demo_output/audit_log.jsonl`

### 2. Run Automated Tests (Single Command)

```bash
python3 scripts/run_tests.py
```

Runs all 29 unit, integration, guardrail, and deterministic replay tests (or run `pytest` if installed).

### 3. Optional Extras (FastAPI, Streamlit, Scientific Stack)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[api,ui,dev]"

# Optional Streamlit interactive scenario dashboard:
streamlit run src/portfolio_agent/dashboard.py

# Zero-dependency local read-only HTTP API (or FastAPI via uvicorn):
PYTHONPATH=src python3 -m portfolio_agent.cli serve --host 127.0.0.1 --port 8080
```

---

## Architecture

```mermaid
flowchart LR
    P["Portfolio Snapshot<br/>(Holdings & CCYs)"] --> V["Valuation & FX Engine<br/>(Decimal NAV + Staleness Gate)"]
    M["Market Snapshot<br/>(Prices, FX to GBP, Risk Model)"] --> V
    C["Policy Config<br/>(Caps, Turnover, Costs)"] --> V
    V -->|"Valid NAV"| R["Risk & Constraint Engine"]
    V -->|"Missing FX / Stale"| O["Constrained Optimizer<br/>(Proximal-Dykstra + 1-ULP Repair)"]
    R --> O
    O --> LLM["Deterministic / Optional LLM Narrator"]
    LLM --> G["NarrativeGuard<br/>(Rejects Hallucinations & Overrides)"]
    O --> A["Frozen RebalanceProposal +<br/>JSONL Audit Trail"]
    G --> A
    A --> SC["Stress Scenarios & Baselines<br/>(Equal-Weight / Buy-and-Hold)"]
    SC --> OUT["CLI / Offline HTML Dashboard /<br/>Streamlit / Read-Only API"]
```

See [docs/architecture.md](docs/architecture.md) for mathematical formulation, exact `Decimal` rounding rules, UTC timestamp semantics, and security boundaries, and [docs/runbook.md](docs/runbook.md) for failure/recovery operations.

---

## Project Layout

```text
ai-portfolio-management-agent/
├── plan.md                         # Implementation plan & acceptance checklist
├── README.md                       # Setup, architecture, example output & tests
├── pyproject.toml                  # Package metadata & optional extras
├── configs/
│   └── default_policy.json         # Versioned GBP risk, turnover, cost & safety policy
├── fixtures/
│   ├── portfolio_base.json         # Drifted synthetic GBP multi-asset portfolio
│   ├── portfolio_no_trade.json     # Benchmark-aligned portfolio (NO_TRADE case)
│   ├── market_data_base.json       # Synthetic LSE/global prices, FX rates & covariance
│   ├── market_data_missing_fx.json # Failure fixture: missing USD FX rate
│   ├── market_data_stale_price.json# Failure fixture: stale SPX_ETF price (>24h)
│   └── scenarios.json              # 5 GBP multi-asset & FX stress scenarios
├── src/portfolio_agent/
│   ├── models.py                   # Frozen typed domain contracts
│   ├── io_loader.py                # JSON parsers, UTC validation, SHA-256 digest
│   ├── valuation.py                # Exact Decimal GBP NAV, FX & data-quality gates
│   ├── risk.py                     # Covariance risk, exposures & policy constraints
│   ├── optimizer.py                # Constrained convex solver + 1-ULP rounding repair
│   ├── baselines.py                # Equal-weight, buy-and-hold & benchmark baselines
│   ├── llm.py                      # Deterministic/LLM narrator & NarrativeGuard
│   ├── audit.py                    # Proposal orchestrator, paper intent & JSONL audit
│   ├── scenarios.py                # Stress-testing & strategy comparison suite
│   ├── report.py                   # Standalone offline interactive HTML dashboard
│   ├── api.py                      # FastAPI app & stdlib read-only HTTP server
│   ├── dashboard.py                # Optional Streamlit interactive dashboard
│   └── cli.py                      # CLI entry point (`demo`, `propose`, `serve`)
├── tests/                          # Unit, integration, guardrail & replay tests
├── docs/                           # Architecture, runbook & implementation notes
└── scripts/
    ├── run_demo.py                 # Single-command offline demo
    └── run_tests.py                # Single-command automated test runner
```

---

## Measured Example Output

Measured on **Python 3.9.6** (`macOS-26.5.1-arm64-arm-64bit`) running the full offline workload (8-asset GBP multi-currency portfolio, proximal-Dykstra optimization, 4-strategy × 5-scenario stress suite, HTML dashboard generation, 4 control/failure replays, and JSONL audit logging): **781.1 ms** wall-clock time (`29/29` tests passing).

```text
====================================================================================
AI PORTFOLIO MANAGEMENT AGENT | Synthetic UK Balanced GBP Portfolio (uk-core-gbp-demo-001)
====================================================================================
Status         : PROPOSED | Reasons: CONSTRAINT_REMEDIATION, TRACKING_ERROR_REDUCTION
As-Of UTC      : 2026-11-28T16:30:00Z | Policy: uk-balanced-gbp-demo-policy v1.0.0
Correlation ID : demo-base-rebalance | Proposal ID: prop-eea7d2dc7c85
Mode / Control : OFFLINE_SIMULATION_READ_ONLY | Approval: HUMAN_REVIEW_REQUIRED
GBP NAV        : £248,987.92
Risk Metrics   : Vol 12.05% -> 8.63% | TE 4.11% -> 1.09% | ExpRet 6.28% +/- 1.09%
Constraints    : Violations 6 -> 0 | 1-Way Turnover 21.99% | Est. Cost £62.76 (2.52 bps)

Proposed Constrained Rebalance Trades (Advisory / Paper-Demo Only):
  Ticker     Side    Curr%    Tgt%   Delta%    Trade GBP   Qty Delta  Cost GBP
  ----------------------------------------------------------------------------
  AZN_SYN    SELL   23.29%   8.95%  -14.34% £  35,715.58   -307.8929 £   32.15
  SPX_ETF    SELL   31.35%  24.70%   -6.65% £  16,548.60    -43.4660 £   12.41
  EZU_ETF    SELL    5.49%   4.49%   -1.00% £   2,497.89    -56.6148 £    2.12
  GBP_CASH   BUY     1.50%  14.88%  +13.38% £  33,299.40 +33299.4000 £    0.00
  IGLT_ETF   BUY    13.45%  22.06%   +8.61% £  21,446.74  +1985.8093 £   16.08

Baseline Strategy Comparison (GBP):
  Strategy                  ExpRet     Vol      TE    Turn   Cost GBP   MaxWt    Cash Policy
  --------------------------------------------------------------------------------------------
  Constrained Rebalance      6.28%   8.63%   1.09%  21.99% £    62.76  24.70%  14.88% PASS
  Buy-and-Hold (Current)     7.17%  12.05%   4.11%   0.00% £     0.00  31.35%   1.50% FAIL(6)
  Equal-Weight (1/N)         6.31%   9.36%   2.04%  32.01% £   110.65  12.50%  12.50% FAIL(5)
  Benchmark Target           6.31%   9.21%   0.00%  28.77% £   108.32  30.00%   5.00% FAIL(1)

Stress Scenario P&L Comparison (GBP):
  Scenario: Global Equity Risk-Off (-20%)
    - Constrained Rebalance   :  -7.37% (£-18,358.61) | Worst: SPX_ETF (£-10,651.80)
    - Buy-and-Hold (Current)  : -11.56% (£-28,794.07) | Worst: SPX_ETF (£-13,519.60)
    - Equal-Weight (1/N)      :  -8.16% (£-20,308.09) | Worst: EZU_ETF (£-6,781.81)
    - Benchmark Target        :  -8.08% (£-20,129.19) | Worst: SPX_ETF (£-8,624.94)
  Scenario: Single-Name Concentration Shock (-30% AZN_SYN)
    - Constrained Rebalance   :  -3.10% (£ -7,725.10) | Worst: AZN_SYN (£-6,685.33)
    - Buy-and-Hold (Current)  :  -7.57% (£-18,841.41) | Worst: AZN_SYN (£-17,396.79)
    - Equal-Weight (1/N)      :  -4.12% (£-10,270.75) | Worst: AZN_SYN (£-9,337.05)
    - Benchmark Target        :  -2.87% (£ -7,145.96) | Worst: AZN_SYN (£-5,975.71)

CONTROL, FAILURE & RECOVERY VERIFICATION
[1] Missing USD FX Fixture  -> status=BLOCKED, trades=0, reasons=['MISSING_FX_RATE']
[2] Stale SPX Price Fixture -> status=BLOCKED, trades=0, reasons=['STALE_PRICE']
[3] Aligned Portfolio       -> status=NO_TRADE, trades=0, reasons=['WITHIN_DRIFT_BAND', 'ALL_CONSTRAINTS_SATISFIED']
[4] Hallucinating LLM Check -> fallback_used=True, weights_unchanged=True, rejections=6
```

---

## Limitations & Safety Boundaries

- **Engineering prototype only**: Not investment advice, not regulated FCA wealth management software, and not connected to live order execution.
- **Synthetic market assumptions**: Expected returns, volatilities, correlations, and stress shocks are synthetic demonstration inputs; real-world tail risks and FX liquidity shocks can exceed parametric VaR.
- **No tax-lot or whole-share lot optimization**: Trade sizing computes continuous fractional estimates rounded to 4 decimal places; real brokerage integration would require venue lot rules, corporate action handling, and settlement reconciliation.
- **External data licensing**: Reference links (such as the Bank of England statistical database) require confirming current terms of access and licensing before any live integration.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/ai-portfolio-management-agent.yml)
