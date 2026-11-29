# Architecture — UK Government Bond Analytics Engine

## 1. Design Principles

1. **Offline-first & zero mandatory third-party runtime dependencies:** All core gilt scheduling, DMO Act/Act ICMA accrued interest, YTM inversion, GBP curve interpolation/bootstrapping, key-rate risk, portfolio aggregation, and scenario stress testing run on Python 3.9+ stdlib from versioned synthetic fixtures.
2. **Strict separation of domain logic and transports:** Pure pricing, curve, and risk modules (`pricing/`, `curve/`, `portfolio/`) never touch HTTP, CLI, or UI frameworks. `GiltAnalyticsService` orchestrates provenance, freshness controls, and correlation-ID audit envelopes; `api/handlers.py` adapts that service uniformly to both the stdlib HTTP server and optional FastAPI, while `dashboard/` serves both terminal ASCII and optional Streamlit views.
3. **Exact money accounting & bounded numerical tolerances:** All GBP monetary values, nominals, clean/dirty prices, and accrued interest use `decimal.Decimal` with explicit `ROUND_HALF_UP` quantization; iterative solvers (YTM, Z-spread, bootstrap) enforce documented convergence tolerances (`1e-12` / `1e-11`).
4. **Fail-closed domain controls:** Unsupported instruments (notably UK index-linked gilts), stale snapshots, non-monotonic curves, and portfolio DV01/concentration breaches are explicitly surfaced or rejected.

## 2. Layered Component Diagram

```mermaid
flowchart TB
    subgraph Fixtures["Offline Versioned Fixtures (Provenance + Licence Metadata)"]
        F1["uk_bank_holidays.json"]
        F2["dmo_gilts_synthetic.json"]
        F3["boe_nominal_curve_synthetic.json"]
        F4["gbp_bootstrap_instruments_synthetic.json"]
        F5["portfolio_positions.json"]
        F6["quantlib_reference_benchmarks.json"]
    end

    subgraph Foundation["Phase 1: Foundation & Contracts"]
        CAL["calendar.py<br/>UKLondonCalendar (T+1, 7bd ex-div)"]
        CONV["conventions.py<br/>ACT/ACT ICMA, ACT/365F, Decimal rounding"]
        MOD["models.py & validation.py<br/>GiltSpec, StaleData & Linker Controls"]
    end

    subgraph Core["Phase 2 & 3: Pricing & Curve Engine"]
        SCHED["pricing/schedule.py<br/>Regular + Short/Long First Coupon"]
        PRICER["pricing/bond_pricer.py<br/>Accrued, DMO Price/Yield, Dur, Conv, DV01"]
        INTERP["curve/interpolation.py<br/>Linear, Log-Linear DF, Natural Cubic Spline"]
        CURVE["curve/yield_curve.py & bootstrap.py<br/>GBP Zero Curve, Bootstrap, Z-Spread, Ho Tent KRD"]
    end

    subgraph Risk["Phase 4: Portfolio, Scenarios & Verification"]
        PORT["portfolio/analytics.py<br/>Decimal MV, DV01, KRDV01, Limit Checks"]
        SCEN["portfolio/scenarios.py<br/>±25bp, Steepener, Flattener, Butterfly"]
        BENCH["benchmarks/quantlib_crosscheck.py<br/>Offline Fixtures + Optional Live QuantLib"]
    end

    subgraph Service["Application Service & Audit Layer"]
        SVC["service.py<br/>GiltAnalyticsService (Correlation IDs & Audit Log)"]
    end

    subgraph Transports["Transports & Presentation"]
        CLI["cli.py & scripts/demo.py"]
        HTTP["api/handlers.py -> http_server.py / fastapi_app.py"]
        UI["dashboard/terminal.py & streamlit_app.py"]
    end

    Fixtures --> Foundation
    Foundation --> Core
    Core --> Risk
    Risk --> SVC
    SVC --> CLI
    SVC --> HTTP
    SVC --> UI
```

## 3. Module Responsibilities

| Module | Responsibility |
| --- | --- |
| `calendar.py` | England & Wales (London) banking calendar, T+1 gilt settlement, Following payment adjustment, 7-business-day ex-dividend dates. |
| `conventions.py` | `ACT/ACT_ICMA`, `ACT/365F`, `ACT/ACT_ISDA` year fractions and `Decimal` GBP / per-£100 rounding helpers. |
| `models.py` / `validation.py` | Frozen domain contracts (`GiltSpec`, `GiltValuation`, `PortfolioRiskSummary`), ISIN validation, staleness guard, and explicit index-linked gilt rejection. |
| `pricing/schedule.py` | Backward-rolled unadjusted accrual schedules, adjusted payment dates, and DMO Act/Act ICMA quasi-coupon decomposition for irregular first coupons. |
| `pricing/bond_pricer.py` | Cum-div and negative ex-div accrued interest, DMO price-from-yield, safeguarded Newton-Raphson YTM solver, Macaulay/Modified duration, convexity, and central FD DV01 cross-check. |
| `curve/interpolation.py` | Pure-Python linear zero, log-linear discount factor, and $C^2$ natural cubic spline (Thomas tridiagonal solver). |
| `curve/yield_curve.py` | BoE-format zero curve loader, discount factors, forwards, par yields, curve-based gilt pricing, Z-spread solver, parallel shifts, and Ho (1992) tent-weight key-rate shifts. |
| `curve/bootstrap.py` | Sequential curve bootstrapper from UK Treasury bills and conventional gilts. |
| `portfolio/analytics.py` | Position & portfolio `Decimal` valuation, weighted yield/duration/convexity, KRDV01 ladder, and DV01/stress/concentration limit checks. |
| `portfolio/scenarios.py` | Full-revaluation curve scenarios at constant Z-spread with 2nd-order Taylor (duration + convexity) / KRDV01 decomposition and residual reporting. |
| `benchmarks/quantlib_crosscheck.py` | Offline QuantLib-aligned reference benchmark suite plus optional live `QuantLib.FixedRateBond` cross-check. |
| `api/` & `dashboard/` | Transport-agnostic handlers, stdlib HTTP server, optional FastAPI app, ASCII terminal dashboard, and optional Streamlit app. |
