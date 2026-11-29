# European Options Pricing Engine

Offline-first engineering prototype for pricing, implied-volatility inversion, analytic Greeks, volatility surface static-arbitrage diagnostics, and portfolio scenario analysis for **European-exercise** UK and European equity, index, and futures options.

- **Repository path:** `Trading-UK/european-options-pricing-engine` (Project 22/30)
- **Default mode:** Offline simulation using redistributable synthetic fixtures (zero credentials, zero external accounts, zero network dependencies)
- **Models:** Black–Scholes–Merton (spot equity & index options with continuous dividend yield and discounting) and Black-76 (futures options)

---

## Architecture

```mermaid
flowchart LR
    FX["Synthetic Fixtures &\nconfigs/default.json"] --> SVC["PricingService\n(Correlation IDs, Audit Log,\nStale-Data & Style Controls)"]
    CLI["CLI / Demo Script"] --> SVC
    API["Stdlib HTTP / Optional FastAPI\n(ApiRouter)"] --> SVC
    SVC --> PR["BSM & Black-76 Pricers\n+ Analytic Greeks"]
    SVC --> IV["Implied-Vol Solver\n(No-Arb Bounds, Newton-Brent)"]
    SVC --> FD["Finite-Difference Verifier"]
    SVC --> SF["Vol Surface Interp &\nStatic-Arbitrage Diagnostics"]
    SVC --> PF["Multi-Currency Portfolio Greeks\n& 2D Scenario Dashboard"]
    SVC --> BM["Benchmark & QuantLib Adapter"]
```

Detailed module boundaries, formulas, tolerances, and operations are documented in:
- [docs/architecture.md](docs/architecture.md)
- [docs/assumptions.md](docs/assumptions.md)
- [docs/runbook.md](docs/runbook.md)

---

## Setup & Commands

### One-command offline demo (clean checkout, Python 3.9+ stdlib only)
```bash
./scripts/run_demo.sh
```

### One-command test suite (uses `pytest` if installed, otherwise `unittest`)
```bash
./scripts/run_tests.sh
```

### Optional full stack (NumPy, SciPy, QuantLib, FastAPI, pytest)
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[scientific,quantlib,api,dev]"
pytest -v
```

---

## Example Output (Measured Offline Demo)

Captured directly from `./scripts/run_demo.sh` on Python 3.9.6 (`Darwin arm64`, pure Python stdlib):

```text
[1] Synthetic UK/European Option Chain (Valuation Time: 2026-06-15T10:00:00+00:00)
Contract ID                Model    Ccy    Strike    Mkt Px    Mod Px   IV (%)    Delta      Gamma   Vega/1%   Theta/d
----------------------------------------------------------------------------------------------------------------------
UKX_20260918_C7800         BSM      GBP    7800.0  551.1855  548.4264   18.60%   0.7205   0.000428   13.7725   -1.4117
UKX_20260918_C8000         BSM      GBP    8000.0  409.8314  406.7166   17.70%   0.6299   0.000508   15.5661   -1.5108
UKX_20260918_C8200         BSM      GBP    8200.0  288.6285  286.9791   16.90%   0.5231   0.000561   16.4939   -1.5286
UKX_20260918_P8200         BSM      GBP    8200.0  269.6196  267.9703   16.90%  -0.4676   0.000561   16.4939   -1.3307
UKX_20260918_C8400         BSM      GBP    8400.0  190.7162  189.1033   16.20%   0.4076   0.000572   16.1257   -1.4254
SX5E_20261218_C4950        BSM      EUR    4950.0  259.3956  255.2427   18.80%   0.5163   0.000599   13.8437   -0.6596
Z_20260918_C8200           BLACK76  GBP    8200.0  292.3278  289.0290   17.10%   0.5223   0.000555   16.4941   -1.4313
Z_20260918_P8200           BLACK76  GBP    8200.0  272.5607  269.2619   17.10%  -0.4661   0.000555   16.4941   -1.4337
FESX_20261218_C5000        BLACK76  EUR    5000.0  231.5467  227.3884   18.50%   0.4842   0.000611   13.8607   -0.6587
AZN_20260918_C125          BSM      GBP     125.0    6.4209    6.3455   24.80%   0.5311   0.025388    0.2515   -0.0363
UKX_20260612_C8000_EXP     BSM      GBP    8000.0       N/A  200.0000      N/A   1.0000   0.000000    0.0000    0.0000

[2] Analytic vs Central Finite-Difference Greek Verification
  UKX_20260918_C8200         (BSM    ) -> ALL_PASSED=True | max relative error=1.80e-08
  Z_20260918_C8200           (BLACK76) -> ALL_PASSED=True | max relative error=1.94e-08

[3] Volatility Surface Interpolation & Static-Arbitrage Diagnostics (FTSE 100)
  Clean surface:     arbitrage_free=True (checks=117, violations=0)
  Interpolated IV at K=8150.0, T=0.35y -> 17.06% (total_var=0.010188, log_m=-0.0093)
  Perturbed surface: arbitrage_free=False (checks=39, violations=5, summary={'strike_monotonicity': 3, 'butterfly_convexity': 1, 'calendar_total_variance': 1, 'put_call_parity': 0})

[4] Portfolio Greek Aggregation & 2D Spot x Volatility Scenario Dashboard
  [EUR] Positions=2 | Market Value=   21,121.60 | Delta Notional=   794,538.43 | Gamma(1%)=   9,164.10 | Vega/1%=    771.47 | Theta/d=   -30.34
  [GBP] Positions=4 | Market Value=   29,239.55 | Delta Notional=   316,665.13 | Gamma(1%)=  28,040.68 | Vega/1%=  1,410.74 | Theta/d=  -138.95

Scenario P&L Grid (GBP, horizon=+5d, base=29,239.55 GBP)
------------------------------------------------------------------------------------------
Vol \ Spot |        -10.0% |         -5.0% |         +0.0% |         +5.0% |        +10.0%
------------------------------------------------------------------------------------------
    -3.0pp |    -17,911.62 |    -17,974.03 |     -4,839.10 |    +16,754.50 |    +39,903.25
    +0.0pp |    -13,834.11 |    -12,479.40 |       -705.27 |    +18,196.99 |    +39,758.09
    +3.0pp |     -9,489.20 |     -7,298.21 |     +3,417.80 |    +20,310.80 |    +40,314.19
------------------------------------------------------------------------------------------
```

---

## Measured Benchmark Results

- **Environment:** Python 3.9.6 (pure standard library, no C extensions), `Darwin arm64`
- **Reference accuracy (`fixtures/quantlib_reference_benchmarks.json`, 11 BSM + Black-76 + edge cases):**
  - 11/11 passed; max price difference `4.39e-11`, max Greek difference `4.82e-11`.
  - *Note:* Live `QuantLib` was not installed in the base verification environment (`Live QuantLib installed: False`); the adapter in [quantlib_crosscheck.py](src/options_engine/benchmarks/quantlib_crosscheck.py) automatically runs live against `QuantLib.AnalyticEuropeanEngine` and `QuantLib.BlackCalculator` when `[quantlib]` extras are installed (covered in [`../.github/workflows/european-options-pricing-engine.yml`](../.github/workflows/european-options-pricing-engine.yml)).
- **Measured throughput (single-threaded):**
  - BSM price + full analytic Greeks (10,000 calls across 15 strikes): **343,848 ops/sec** (`0.029s`).
  - BSM implied-volatility inversion via safeguarded Newton–Brent (1,000 calls across 11 strikes): **48,755 ops/sec** (`0.021s`).

---

## Failure & Recovery Scenarios

All control paths are verified in automated tests and demonstrated in `./scripts/run_demo.sh`:
1. **Unsupported exercise style (`UNSUPPORTED_EXERCISE_STYLE` / HTTP 422):** Submitting an `AMERICAN` or `BERMUDAN` contract is rejected immediately with an audit record.
2. **Stale market data (`STALE_MARKET_DATA` / HTTP 409) & recovery:** A snapshot older than `max_market_data_age_seconds` (default 24h) is rejected; refreshing the market snapshot recovers valuation cleanly under a tracked `correlation_id`.
3. **No-arbitrage violation (`NO_ARBITRAGE_VIOLATION` / HTTP 422):** A deep ITM call quoted below its discounted intrinsic lower bound (`1.0` vs `414.35`) is rejected prior to root finding.

---

## Limitations

- **European exercise only** — American and Bermudan contracts are explicitly rejected.
- **Continuous dividend yield** — discrete cash dividends and discrete borrow curves are not modeled.
- **Flat slice rates** — no OIS multi-curve bootstrapping (SONIA/ESTR) is performed.
- **Reproducible prototype** — synthetic redistributable fixtures only; not connected to live market feeds or execution venues.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/european-options-pricing-engine.yml)
