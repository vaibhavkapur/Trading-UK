# Architecture — European Options Pricing Engine

## 1. Design Principles

1. **Offline-first & zero-secret default**: All pricing, volatility surface diagnostics, portfolio Greek aggregation, scenarios, and benchmarks run against local redistributable synthetic fixtures with zero credentials or external brokerage/market-data accounts.
2. **Strict domain/transport separation**: Core pricing, implied-volatility inversion, surface interpolation, static-arbitrage checks, and portfolio risk aggregation live in pure domain modules (`src/options_engine/`) with zero HTTP or framework coupling.
3. **Explicit model routing & safety controls**:
   - Spot equity and equity-index contracts (`EQUITY`, `EQUITY_INDEX`) route strictly to **Black–Scholes–Merton (BSM)**.
   - Futures options (`FUTURES`) route strictly to **Black-76**.
   - Non-European exercise styles (`AMERICAN`, `BERMUDAN`) are rejected immediately with `UNSUPPORTED_EXERCISE_STYLE`.
   - Market data snapshots require provenance (`source`, UTC `as_of`, `revision`, `licence`, `adjustment_convention`) and pass stale-data age enforcement before valuation.
4. **Auditability & exact money quantities**: Every service call generates or propagates a `correlation_id`, stamps `config_version`, records structured `AuditRecord` entries, and rounds currency cash values with `decimal.Decimal` (`ROUND_HALF_EVEN`).

## 2. Architecture Diagram

```mermaid
flowchart LR
    subgraph Fixtures["Offline Fixtures & Config"]
        CFG["configs/default.json\n(tolerances, limits, rounding)"]
        FX1["uk_eu_option_chain.json"]
        FX2["vol_surface_ftse100.json"]
        FX3["portfolio_positions.json"]
        FX4["quantlib_reference_benchmarks.json"]
    end

    subgraph Transports["Entry Points & Transports"]
        CLI["CLI (cli.py)\nchain / surface / portfolio / benchmark / serve"]
        DEMO["Offline Demo\n(scripts/demo.py)"]
        HTTP["Stdlib HTTP Server\n(api/http_server.py)"]
        FAPI["Optional FastAPI App\n(api/fastapi_app.py)"]
        ROUTER["ApiRouter\n(api/handlers.py)"]
    end

    subgraph AppLayer["Application Service Layer"]
        SVC["PricingService (service.py)\nCorrelation IDs • Audit Log • Controls"]
        VAL["Validation (validation.py)\nExercise Style • UTC • Stale Data • Model Routing"]
    end

    subgraph Domain["Core Quantitative Domain"]
        DISP["Pricing Dispatcher"]
        BSM["BSM Engine\n(dividends, discounting, Greeks)"]
        B76["Black-76 Engine\n(futures options, Greeks)"]
        IV["Implied Vol Solver\n(no-arb bounds, Newton + Brent)"]
        FD["Finite-Difference Verifier"]
        SURF["Vol Surface & Static-Arb\n(total-variance interp, convexity, calendar)"]
        PORT["Portfolio Aggregator & Scenarios\n(Decimal multi-ccy Greeks, 2D P&L grid)"]
        BENCH["Benchmark & QuantLib Adapter"]
    end

    CFG --> SVC
    FX1 & FX2 & FX3 & FX4 --> SVC
    CLI & DEMO --> SVC
    HTTP & FAPI --> ROUTER --> SVC
    SVC --> VAL
    SVC --> DISP --> BSM & B76
    SVC --> IV --> DISP
    SVC --> FD --> DISP
    SVC --> SURF --> DISP
    SVC --> PORT --> DISP
    SVC --> BENCH --> DISP
```

## 3. Module Responsibilities

| Module | Responsibility |
|---|---|
| `options_engine.config` | Loads `configs/default.json` with safe environment overrides (`OPTIONS_ENGINE_CONFIG`, `OPTIONS_ENGINE_MODE`, `OPTIONS_ENGINE_MAX_DATA_AGE_SECONDS`). |
| `options_engine.models` | Immutable dataclasses and enums (`ContractSpec`, `MarketDataSnapshot`, `MarketDataProvenance`, `Greeks`, `PricingResult`, `ImpliedVolResult`, `PortfolioPosition`, `AuditRecord`). |
| `options_engine.validation` | UTC timezone enforcement, contract/expiry validation, exercise-style guard, stale-data guard, underlying-to-model routing, typed error hierarchy. |
| `options_engine.pricing.bsm` | Closed-form BSM pricing, no-arbitrage bounds, edge cases (`T=0`, `sigma=0`), and analytic Greeks (delta, gamma, vega, theta, rho, vanna, volga). |
| `options_engine.pricing.black76` | Closed-form Black-76 futures options pricing, no-arbitrage bounds, edge cases, and analytic Greeks (including futures-specific `rho = -T * V`). |
| `options_engine.pricing.implied_vol` | Exact no-arbitrage bound validation + safeguarded Newton-Raphson with automatic Brent's method hybrid fallback. |
| `options_engine.pricing.finite_diff` | Central finite-difference verification of delta, gamma, vega, theta, and rho against documented relative tolerances. |
| `options_engine.surface.vol_surface` | Synthetic smile builder and strike × expiry surface with log-moneyness total-variance interpolation and extrapolation flags. |
| `options_engine.surface.arbitrage` | Static-arbitrage diagnostics: put-call parity, call/put strike monotonicity, butterfly vertical convexity, and calendar total-variance monotonicity. |
| `options_engine.portfolio.aggregator` | Exact `Decimal` multi-currency portfolio Greek aggregation (never sums GBP and EUR together) and configurable exposure limit checks. |
| `options_engine.portfolio.scenarios` | 2D spot × volatility × time-horizon P&L and risk scenario engine with terminal ASCII dashboard renderer. |
| `options_engine.benchmarks.quantlib_crosscheck` | Cross-checks against live QuantLib (`AnalyticEuropeanEngine`, `BlackCalculator`) when installed, published reference fixtures offline, and real local CPU throughput timing. |
| `options_engine.api` | Shared `ApiRouter` powering both the zero-dependency stdlib HTTP server and the optional FastAPI application. |
