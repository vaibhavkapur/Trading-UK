# UK Government Bond Analytics Engine

Offline-first pricing, GBP yield curve construction, and interest-rate risk engine for conventional UK Government Gilts, built with DMO Act/Act ICMA conventions, T+1 London settlement, 7-business-day ex-dividend handling, Ho (1992) key-rate risk, and ±25bp curve scenario stress testing.

> **Mode:** Offline simulation / read-only engineering prototype using 100% synthetic fixtures. No paid market-data feed, funded brokerage account, or credentials required.

## Quickstart (One Command Each)

```bash
# 1. Run the offline 3-gilt pricing & ±25bp scenario dashboard demo
./scripts/run_demo.sh

# 2. Run the full unit, integration, and benchmark test suite
./scripts/run_tests.sh
```

**Requirements:** Python 3.9+ only (zero mandatory third-party runtime dependencies).

Optional extras for live `QuantLib` cross-checks, `FastAPI`, `Streamlit` interactive UI, and `pytest`:

```bash
pip install -e ".[scientific,quantlib,api,dashboard,dev]"
```

## Architecture

Domain logic (`pricing/`, `curve/`, `portfolio/`) is strictly separated from transports (`cli.py`, `api/`, `dashboard/`), with versioned synthetic fixtures carrying provenance and licence metadata and every valuation wrapped in a correlation-ID audit envelope.

```mermaid
flowchart LR
    FIX["fixtures/<br/>UK Holidays, Synthetic DMO Gilts,<br/>BoE Nominal Curve, Bootstrap Quotes,<br/>QuantLib Reference Benchmarks"] --> SVC

    subgraph Domain["Pure Domain Engine (Zero Runtime Deps)"]
        CAL["calendar.py & conventions.py<br/>UK_LONDON T+1, 7bd Ex-Div,<br/>ACT/ACT ICMA, Decimal GBP"]
        PR["pricing/<br/>Schedule Builder, Accrued AI,<br/>DMO Price/YTM, Dur, Conv, DV01"]
        CV["curve/<br/>Linear / Log-Linear DF / Cubic Spline,<br/>Bootstrap, Z-Spread, Ho Tent KRD"]
        PF["portfolio/<br/>Decimal Valuation, KRDV01 Ladder,<br/>±25bp & Twist Scenarios, Risk Limits"]
        BM["benchmarks/<br/>Offline Fixtures + Optional QuantLib"]
    end

    SVC["GiltAnalyticsService<br/>Freshness Guards, Linker Controls,<br/>Correlation IDs & Audit Log"] --> Domain
    SVC --> CLI["CLI & scripts/demo.py"]
    SVC --> API["api/handlers.py<br/>Stdlib HTTP & Optional FastAPI"]
    SVC --> UI["dashboard/<br/>ASCII Terminal & Optional Streamlit"]
```

See [docs/architecture.md](docs/architecture.md) for module details, [docs/assumptions.md](docs/assumptions.md) for mathematical methodology and licensing notes, and [docs/runbook.md](docs/runbook.md) for operational commands and failure recovery procedures.

## Project Layout

```text
uk-government-bond-analytics-engine/
├── plan.md                 # Milestone checklist and implementation notes
├── README.md               # Setup, architecture, measured output, limitations
├── pyproject.toml          # Packaging and optional extras (QuantLib, FastAPI, Streamlit)
├── configs/
│   └── default.json        # Rounding, numerical tolerances, risk limits, fixture paths
├── fixtures/               # 100% synthetic DMO/BoE/portfolio & reference benchmark fixtures
├── src/gilt_analytics/     # Domain logic, curve engine, portfolio scenarios, API, dashboards
├── tests/                  # Unit, integration, boundary, and failure-path test suites
├── docs/                   # Architecture, assumptions/restrictions, operations runbook
├── scripts/                # run_demo.sh, run_tests.sh, demo.py
```

## Example Measured Output (`./scripts/run_demo.sh`)

Measured on Python 3.9.6 (`Darwin arm64`), offline workload: 3 synthetic conventional gilts (£9.0M nominal ladder), 9 curve scenarios, 8-instrument sequential bootstrap, and 5 reference benchmarks — completed in **52.47 ms**:

```text
================================================================================================
  UK GOVERNMENT BOND ANALYTICS ENGINE — PORTFOLIO & CURVE SCENARIO DASHBOARD (OFFLINE DEMO)
================================================================================================
  Portfolio: UK_GILT_LADDER_DEMO  |  Trade Date: 2026-05-15  |  Settlement (T+1 UK): 2026-05-18
  Curve: GBP_BOE_NOMINAL_SYNTH_20260515 (cubic_spline_zero)  |  Currency: GBP  |  Correlation ID: DEMO-UK-GILT-001
  Data Provenance: boe_glc_nominal_zero_synthetic_20260515 (as_of=2026-05-15T16:30:00Z, rev=1.0.0-synthetic)
================================================================================================

1. CONVENTIONAL UK GILT VALUATION (ACT/ACT ICMA, SEMI-ANNUAL, T+1 LONDON)
------------------------------------------------------------------------------------------------
ISIN           Gilt                      Nominal (£)     Clean   Accrued     Dirty   YTM %  ModDur    Conv   DV01 (£)
------------------------------------------------------------------------------------------------
GB00SYN00021   UKT 4.125% 22/07/2028       3,000,000   99.7850    1.3218  101.1068   4.227   2.037    5.28     617.97
GB00SYN00104   UKT 4.500% 07/09/2036       4,000,000   99.2100    0.8804  100.0904   4.596   8.091   79.22   3,239.16
GB00SYN00302   UKT 4.750% 22/10/2056       2,000,000   96.4200    0.3374   96.7574   4.979  15.684  363.54   3,035.04
------------------------------------------------------------------------------------------------
PORTFOLIO      Weighted / Total            9,000,000                                 4.554   7.682  115.55   6,892.17
  Market Value (GBP): Clean £8,890,350.00  |  Accrued £81,620.73  |  Dirty £8,971,970.73
  Risk Controls: PASS (0 limit breaches)

2. KEY-RATE DV01 PROFILE (HO TENT WEIGHTS, GBP PER +1BP PILLAR SHIFT)
------------------------------------------------------------------------------------------------
  Pillar 2Y    : £   739.66 ( 10.8%)  |#######
  Pillar 5Y    : £   502.77 (  7.3%)  |#####
  Pillar 10Y   : £ 3,201.10 ( 46.7%)  |################################
  Pillar 20Y   : £   757.27 ( 11.1%)  |########
  Pillar 30Y   : £ 1,650.36 ( 24.1%)  |################
  Sum KRDV01   : £ 6,851.16   (Yield DV01: £6,892.17)

3. GBP CURVE SCENARIO STRESS P&L (FULL REVALUATION AT CONSTANT Z-SPREAD)
------------------------------------------------------------------------------------------------
Scenario             Stressed Value (£)        P&L (£)    P&L %    Taylor (£)  Resid (£)  Visual P&L
------------------------------------------------------------------------------------------------
PARALLEL_-25BP             9,146,499.50    +174,528.77   +1.95%   +174,518.42     +10.35           |##
PARALLEL_+25BP             8,803,828.94    -168,141.79   -1.87%   -168,039.12    -102.67         ##|
PARALLEL_-100BP            9,712,036.70    +740,065.97   +8.25%   +736,949.54  +3,116.43           |#########
PARALLEL_+100BP            8,334,536.65    -637,434.08   -7.10%   -633,280.63  -4,153.45   ########|
BEAR_STEEPENER             8,790,164.44    -181,806.29   -2.03%   -187,484.50  +5,678.21         ##|
BULL_FLATTENER             9,152,271.20    +180,300.47   +2.01%   +175,446.35  +4,854.12           |##
BUTTERFLY_2S10S30S         9,003,811.84     +31,841.11   +0.35%    +30,685.55  +1,155.56           |
KEY_RATE_10Y_+25BP         8,892,892.81     -79,077.92   -0.88%    -80,027.50    +949.58          #|
KEY_RATE_30Y_+25BP         8,932,111.06     -39,859.67   -0.44%    -41,259.00  +1,399.33           |
```

## CLI, HTTP API, and Interactive Dashboard

```bash
# Single gilt valuation with audit envelope
PYTHONPATH=src python3 -m gilt_analytics.cli price --isin GB00SYN00104

# Inspect bootstrapped GBP zero curve
PYTHONPATH=src python3 -m gilt_analytics.cli curve --source bootstrap --interpolation log_linear_df

# Verify offline + optional live QuantLib benchmarks
PYTHONPATH=src python3 -m gilt_analytics.cli benchmark

# Start local zero-dependency JSON HTTP API (/health, /gilts, /curve, /price, /scenarios)
PYTHONPATH=src python3 -m gilt_analytics.cli serve --host 127.0.0.1 --port 8000

# Optional Streamlit interactive sensitivity dashboard (requires .[scientific,dashboard])
PYTHONPATH=src streamlit run src/gilt_analytics/dashboard/streamlit_app.py
```

## Documented Failure & Recovery Scenarios

1. **Index-Linked Gilt Rejection (`UnsupportedInstrumentError` / HTTP 422):** Submitting `GB00SYNIL019` (`gilt_type: "INDEX_LINKED"`) is blocked by `validate_gilt_spec()` because UK linkers require RPI indexation ratios (3-month/8-month lag), real-yield discounting, and inflation breakeven curves. *Recovery:* route linkers to a dedicated inflation-linked engine before running conventional portfolios.
2. **Stale Market Data Guard (`StaleDataError` / HTTP 409):** Passing a reference timestamp older than `controls.max_market_data_age_hours` (default 72h) halts valuation prior to pricing. *Recovery:* refresh curve/gilt snapshots and re-run with a new correlation ID.
3. **Portfolio Limit Breaches:** Exceeding `portfolio_max_dv01_gbp`, `portfolio_max_25bp_loss_gbp`, or `max_single_gilt_weight` emits structured breach codes in `PortfolioRiskSummary.limit_breaches` and the dashboard status banner.

See [docs/runbook.md](docs/runbook.md) for the complete failure/recovery matrix.

## Limitations & Restrictions

- **Conventional Gilts Only:** Index-linked gilts (UKTI), green gilt specialness/repo financing, strips, and floating-rate notes are outside scope and explicitly rejected.
- **Final-Period Yield Convention:** Uses semi-annual compounded discounting $v^w$ uniformly for exact `QuantLib.FixedRateBond` (`ActualActual.ISMA`) parity; DMO's official final-period simple-interest rule for gilts with $< 6$ months remaining is documented in [docs/assumptions.md](docs/assumptions.md).
- **Synthetic Data Only & Licensing:** All bundled fixtures are synthetic (`CC0-1.0`); do not redistribute commercial DMO/Tradeweb/FTSE close prices or BoE series without verifying current licence terms. Scenario P&L reflects deterministic rate shocks, not expected returns.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/uk-government-bond-analytics-engine.yml)
