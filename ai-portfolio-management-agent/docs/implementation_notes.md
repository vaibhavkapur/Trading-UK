# Implementation Notes

## Phase 1: Foundation and Contracts
- Created immutable typed domain contracts in `src/portfolio_agent/models.py` separating exact `Decimal` monetary/weight/quantity fields from float statistical risk metrics.
- Built deterministic JSON loaders, canonical SHA-256 input hashing, and strict UTC ISO-8601 timestamp parsing in `src/portfolio_agent/io_loader.py`.
- Implemented GBP position/price normalization, FX conversion, staleness/currency/missing-quote gates, and largest-remainder exact weight normalization (`sum == 1.0000`) in `src/portfolio_agent/valuation.py`.
- Implemented covariance matrix construction, ex-ante volatility, tracking error, active share, HHI, effective N, parametric 95% 1Y VaR, exposure breakdowns, and full policy constraint evaluation in `src/portfolio_agent/risk.py`.
- Verified with `tests/test_valuation_and_risk.py` (10 unit tests including missing FX, stale price, stale FX, currency mismatch, negative long-only quantity, invalid benchmark sum, and naive timestamps).

## Phase 2: Core Implementation
- Implemented pure-Python constrained convex portfolio optimizer in `src/portfolio_agent/optimizer.py` using proximal gradient descent (asymmetric buy/sell L1 transaction costs including 50 bps UK SDRT on applicable equity buys) with Dykstra alternating projections onto box-simplex, one-way turnover L1 ball, and linear group half-spaces.
- Added deterministic 1-ULP Decimal rounding & pairwise constraint repair so rounded weights sum to `1.0000` and satisfy every policy constraint.
- Implemented `NO_TRADE` gating (drift-band and cost-benefit hurdle) and `BLOCKED` infeasibility reporting.
- Implemented Equal-Weight (`1/N`), Buy-and-Hold, and Benchmark baseline evaluation in `src/portfolio_agent/baselines.py`.
- Verified with `tests/test_optimizer_and_baselines.py` (6 unit tests).

## Phase 3: Reliability and Domain Controls
- Implemented `DeterministicNarrator`, optional env-only `OpenAICompatibleNarrator`, and `NarrativeGuard` in `src/portfolio_agent/llm.py`.
- Guardrails reject hallucinated tickers, optimizer override keys, numeric weight discrepancies, and execution approval phrases while redacting secret-like tokens and falling back cleanly to deterministic evidence-grounded narratives.
- Implemented immutable `RebalanceProposal`, `PaperOrderIntent` (`PAPER_DEMO_ONLY`, `HUMAN_REVIEW_REQUIRED`, `model_approved=False`), and append-only `AuditLogger` in `src/portfolio_agent/audit.py`.
- Verified with `tests/test_reliability_and_guardrails.py` (8 unit & security tests).

## Phase 4: Integration, Reporting and Demo
- Implemented deterministic multi-asset + FX stress-scenario comparison engine in `src/portfolio_agent/scenarios.py`.
- Implemented standalone zero-CDN offline interactive HTML dashboard (`src/portfolio_agent/report.py`), optional Streamlit dashboard (`src/portfolio_agent/dashboard.py`), transport-agnostic API handlers with FastAPI + stdlib HTTP fallback (`src/portfolio_agent/api.py`), and CLI (`src/portfolio_agent/cli.py`).
- Added single-command demo (`scripts/run_demo.py`), single-command test runner (`scripts/run_tests.py`), and GitHub Actions CI (`.github/workflows/ci.yml`).
- Verified with `tests/test_integration_and_replay.py` (5 integration & deterministic replay tests; 29 total tests passing in ~1s).
