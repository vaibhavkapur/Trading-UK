# Architecture — AI Portfolio Management Agent

## 1. Design Principles

1. **Deterministic domain core, never LLM arithmetic**: All GBP NAV conversions, exposures, covariance risk analytics, constraint checks, convex optimization, and trade sizing run in pure Python deterministic modules (`valuation.py`, `risk.py`, `optimizer.py`, `scenarios.py`).
2. **Domain/transport separation**: Core domain functions accept immutable dataclasses (`PortfolioSnapshot`, `MarketDataSnapshot`, `PolicyConfig`) and return frozen dataclasses (`RebalanceProposal`, `ScenarioSuiteReport`). CLI (`cli.py`), HTTP/FastAPI (`api.py`), Streamlit (`dashboard.py`), and HTML reporting (`report.py`) are thin outer adapters.
3. **Exact money arithmetic**: Monetary amounts, quantities, FX rates, and rounded weights use `decimal.Decimal` with explicit rounding (`ROUND_HALF_EVEN`, 2 dp for GBP money, 4 dp for weights and quantities). Statistical risk metrics use IEEE-754 `float` with documented numerical tolerances.
4. **Untrusted LLM boundary**: Any LLM narrative candidate is validated by `NarrativeGuard` against immutable deterministic facts. Hallucinated tickers, numeric tampering, optimizer override keys, or execution approval language trigger immediate rejection and fallback to the deterministic evidence-backed narrator.
5. **No model-controlled approval**: `PolicyConfig` hard-enforces `allow_model_approval=False`. Optional `PaperOrderIntent` payloads strictly emit `execution_intent="PAPER_DEMO_ONLY"`, `approval_status="HUMAN_REVIEW_REQUIRED"`, and `model_approved=False`.

## 2. System Architecture

```mermaid
flowchart LR
    subgraph Inputs["Local Fixtures / API Payloads"]
        P["Portfolio Snapshot<br/>(Positions & Currencies)"]
        M["Market Data Snapshot<br/>(Prices, FX to GBP, Benchmark, Risk Model)"]
        C["Policy Config v1.0.0<br/>(Constraints, Costs, Freshness)"]
        S["Stress Scenarios<br/>(Asset + FX Shocks)"]
    end

    subgraph Domain["Deterministic Domain Core (src/portfolio_agent/)"]
        V["valuation.py<br/>Decimal NAV, FX Conversion &<br/>Staleness / Missing Data Gates"]
        R["risk.py<br/>Covariance Risk, Exposure &<br/>Policy Constraint Engine"]
        O["optimizer.py<br/>Proximal-Dykstra Convex Solver<br/>+ 1-ULP Rounding Repair"]
        SC["scenarios.py & baselines.py<br/>Buy-and-Hold, Equal-Weight &<br/>Stress P&L Comparison"]
    end

    subgraph Controls["Explainability & Audit Controls"]
        LLM["llm.py<br/>Deterministic / Optional LLM Narrator"]
        G["NarrativeGuard<br/>Ticker, Numeric & Approval Checks"]
        A["audit.py<br/>Frozen RebalanceProposal +<br/>JSONL Audit Trail (SHA-256 + Corr ID)"]
    end

    subgraph Transports["Read-Only Transports & UI"]
        CLI["cli.py / scripts/run_demo.py"]
        API["api.py (FastAPI / Stdlib HTTP)"]
        UI["report.py (Offline HTML) &<br/>dashboard.py (Streamlit)"]
    end

    P --> V
    M --> V
    C --> V
    V -->|"Valid NAV"| R
    V -->|"Missing FX / Stale Price"| O
    R --> O
    O --> A
    O --> LLM --> G --> A
    A --> SC
    S --> SC
    A --> CLI
    A --> API
    SC --> UI
    A --> UI
```

## 3. Numerical, Currency, and Timestamp Semantics

| Dimension | Specification |
|---|---|
| Base Currency | ISO-4217 `GBP` (configurable in policy, verified against portfolio and market snapshots) |
| FX Convention | `fx_rates_to_gbp[CCY]` = GBP value of 1 unit of foreign currency (`GBP = 1.000000`) |
| Monetary Rounding | `Decimal`, `ROUND_HALF_EVEN`, 2 decimal places (`0.01 GBP`) |
| Weight Rounding | `Decimal`, `ROUND_HALF_EVEN`, 4 decimal places (`0.0001`), exact sum `1.0000` |
| Quantity Rounding | `Decimal`, `ROUND_HALF_EVEN`, 4 decimal places (`0.0001` units) |
| Timestamps | Strict ISO-8601 with explicit timezone normalized to UTC (`Z`); naive timestamps are rejected |
| Weight Sum Tolerance | `±0.0001` (enforced strictly to `0.0000` residual after deterministic repair) |
| Constraint Tolerance | `0.0001` for verification; repair targets zero violations |
| Optimizer Tolerance | `1e-7` max coordinate delta across iterations (`1000x` tighter than `1e-4` rounding) |

## 4. Constrained Convex Optimizer Formulation

Given initial weights $w_0$, benchmark weights $b$, expected return vector $\mu$, annual covariance matrix $\Sigma$, and per-asset asymmetric buy/sell cost rates $(c^{\text{buy}}, c^{\text{sell}})$ (commission + half bid-ask spread + UK SDRT `50 bps` on buys of non-exempt UK equities):

$$\min_{w \in \mathcal{F}} \; \frac{\lambda_{\text{TE}}}{2}(w - b)^T \Sigma (w - b) + \frac{\lambda_{\text{risk}}}{2} w^T \Sigma w - \lambda_{\text{ret}} \mu^T w + \sum_{i=1}^{N} \left( c_i^{\text{buy}} \max(w_i - w_{0,i}, 0) + c_i^{\text{sell}} \max(w_{0,i} - w_i, 0) \right)$$

where the convex feasible set $\mathcal{F}$ is the intersection of:
- Budget & box bounds: $\sum_i w_i = 1$, $l_i \le w_i \le u_i$ (long-only, single-asset cap, cash floor/ceiling)
- Turnover L1 ball: $\|w - w_0\|_1 \le 2 T_{\max}$
- Linear group caps: non-GBP FX cap, asset-class caps, and sector concentration caps

Solved deterministically via proximal gradient descent (exact asymmetric soft-thresholding) with Dykstra alternating projections, followed by a deterministic 1-ULP Decimal rounding and pairwise repair pass so all constraints hold strictly **after** rounding.
