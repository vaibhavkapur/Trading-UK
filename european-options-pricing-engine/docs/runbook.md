# Runbook — European Options Pricing Engine

## 1. Quick Start (Zero-Dependency Offline Mode)

Requires Python 3.9+ (standard library only; no secrets, credentials, or external packages needed):

```bash
cd european-options-pricing-engine

# Run the complete unit, integration, and replay test suite
./scripts/run_tests.sh

# Run the offline portfolio demonstration
./scripts/run_demo.sh
```

## 2. Optional Full-Stack Setup (FastAPI, QuantLib, NumPy/SciPy, pytest)

To enable live QuantLib cross-checking (`AnalyticEuropeanEngine` and `BlackCalculator`), FastAPI/Uvicorn serving, and pytest:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[scientific,quantlib,api,dev]"
pytest -v
```

When `QuantLib` is installed, `options-engine benchmark` and `test_benchmark_fixture_suite_passes` automatically cross-check live against `QuantLib` in addition to validating the published fixture expectations.

## 3. CLI Commands

```bash
export PYTHONPATH=src

# Price the synthetic UK/EU option chain (table or JSON)
python3 -m options_engine.cli chain
python3 -m options_engine.cli chain --json

# Volatility surface interpolation & static-arbitrage diagnostics
python3 -m options_engine.cli surface --surface-key clean_surface --query-strike 8150 --query-expiry 0.35
python3 -m options_engine.cli surface --surface-key arbitrage_surface

# Multi-currency portfolio Greek aggregation & 2D scenario dashboard
python3 -m options_engine.cli portfolio --horizon-days 5

# Benchmark cross-check & local CPU throughput measurement
python3 -m options_engine.cli benchmark --timing-iterations 10000

# Launch local stdlib HTTP JSON API (offline mode, 127.0.0.1:8000)
python3 -m options_engine.cli serve --host 127.0.0.1 --port 8000
```

If FastAPI extras are installed, the identical route surface can also be served with Uvicorn:

```bash
uvicorn options_engine.api.fastapi_app:create_fastapi_app --factory --host 127.0.0.1 --port 8000
```

## 4. HTTP API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/health` | Engine health, mode, and config version |
| `GET` | `/v1/audit` | Recent correlation-ID audit records |
| `POST` | `/v1/price` | Price a European contract (auto-routes BSM vs Black-76) |
| `POST` | `/v1/implied-volatility` | Invert market price to implied volatility with no-arb bounds |
| `POST` | `/v1/surface/diagnostics` | Run static-arbitrage checks and optional `(strike, expiry)` query |
| `POST` | `/v1/portfolio/evaluate` | Aggregate multi-currency portfolio Greeks and check risk limits |
| `POST` | `/v1/portfolio/scenarios` | Run 2D spot × vol × time-horizon scenario analysis |

Pass `X-Correlation-Id: <id>` on any request to link API calls to audit records.

## 5. Failure & Recovery Scenarios

### Scenario A: Stale Market Data (`HTTP 409` / `STALE_MARKET_DATA`)
- **Trigger**: `valuation_time - market.provenance.as_of > max_market_data_age_seconds` (default 86,400s in `configs/default.json`).
- **Behavior**: Valuation is rejected before pricing; an `ERROR` audit record is logged with correlation ID.
- **Recovery**: Refresh the market data snapshot with a current UTC `as_of` timestamp and retry with a new correlation ID (demonstrated live in `./scripts/run_demo.sh` section `[6]`).

### Scenario B: Unsupported Exercise Style (`HTTP 422` / `UNSUPPORTED_EXERCISE_STYLE`)
- **Trigger**: Contract specifies `exercise_style: "AMERICAN"` or `"BERMUDAN"`.
- **Behavior**: Rejected immediately so BSM/Black-76 never misprices an early-exercise contract.
- **Recovery**: Route early-exercise contracts to an appropriate tree/PDE/LSM pricer outside this engine.

### Scenario C: Static-Arbitrage or Bound Violation (`HTTP 422` / `NO_ARBITRAGE_VIOLATION`)
- **Trigger**: Market quote lies below European discounted intrinsic value or at/above the asymptotic upper bound, or a surface exhibits negative butterfly convexity or decreasing calendar total variance.
- **Behavior**: IV solver refuses inversion and raises `NoArbitrageViolationError`; surface diagnostics pinpoint exact check type, expiry, strikes, and violation magnitude.
- **Recovery**: Quarantine the bad quote/slice, inspect stale bid/ask spreads or misaligned dividend assumptions, and re-run diagnostics before publishing the surface.
