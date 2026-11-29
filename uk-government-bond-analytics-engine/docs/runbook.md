# Operations Runbook — UK Government Bond Analytics Engine

## 1. Prerequisites & Offline Execution

- **Runtime:** Python 3.9+ (zero third-party dependencies required for offline core engine, CLI, stdlib HTTP API, terminal dashboard, and test suite).
- **Optional extras:**
  - `pip install -e ".[scientific,quantlib,api,dashboard,dev]"` enables live `QuantLib` cross-checks, `FastAPI`, `Streamlit` interactive dashboard, and `pytest`.
- **No secrets or external network access required:** Default configuration (`configs/default.json`) runs exclusively from `fixtures/`. Keep any future live API keys outside Git and logs via environment variables only.

## 2. Standard Commands

```bash
# Run full unit, integration, and benchmark test suite
./scripts/run_tests.sh

# Run offline 3-gilt valuation & ±25bp scenario dashboard demo
./scripts/run_demo.sh

# CLI examples
PYTHONPATH=src python3 -m gilt_analytics.cli price --isin GB00SYN00104
PYTHONPATH=src python3 -m gilt_analytics.cli curve --source bootstrap --interpolation log_linear_df
PYTHONPATH=src python3 -m gilt_analytics.cli benchmark
PYTHONPATH=src python3 -m gilt_analytics.cli serve --host 127.0.0.1 --port 8000

# Optional Streamlit interactive dashboard (requires .[scientific,dashboard])
PYTHONPATH=src streamlit run src/gilt_analytics/dashboard/streamlit_app.py
```

## 3. Documented Failure & Recovery Scenarios

### Failure Scenario A: Stale Market Data Snapshot (`StaleDataError` / HTTP 409)
- **Trigger:** The caller passes a `reference_time_utc` more than `controls.max_market_data_age_hours` (default `72h`) after the fixture or market snapshot's `metadata.as_of_utc`.
- **Observed Behaviour:** `GiltAnalyticsService.check_freshness()` raises `StaleDataError` before any price or scenario calculation executes; the HTTP/FastAPI layer returns `409 Conflict` with the dataset ID and age in hours.
- **Recovery:**
  1. Refresh the gilt metadata and BoE curve snapshots from an authorised feed (or update the synthetic fixture `as_of_utc` in offline testing).
  2. Re-run `price_gilt` / `run_portfolio_and_scenarios` with a fresh correlation ID and verify `status == "OK"` in the audit envelope.

### Failure Scenario B: Accidental Submission of Index-Linked Gilt (`UnsupportedInstrumentError` / HTTP 422)
- **Trigger:** An upstream portfolio file or API caller submits an index-linked gilt (e.g., `GB00SYNIL019`, `gilt_type: "INDEX_LINKED"`).
- **Observed Behaviour:** `validate_gilt_spec()` rejects the instrument with `UnsupportedInstrumentError` (HTTP `422 Unprocessable Entity`), citing missing RPI indexation ratio and real-yield modelling.
- **Recovery:**
  1. Filter or route index-linked gilts to a dedicated inflation-linked pricer before submitting conventional gilt portfolios.
  2. Re-submit the conventional-only portfolio and confirm zero errors.

### Failure Scenario C: Portfolio DV01 or Concentration Limit Breach
- **Trigger:** Adding excess long-end duration causes `|total_dv01_gbp| > portfolio_max_dv01_gbp` (£25,000) or single-gilt weight `> 60%`.
- **Observed Behaviour:** `PortfolioRiskSummary.limit_breaches` populates structured breach codes (`DV01_LIMIT_BREACH`, `STRESS_25BP_LOSS_BREACH`, `CONCENTRATION_BREACH`) surfaced in both the ASCII dashboard (`Risk Controls: BREACH: ...`) and JSON audit payload.
- **Recovery:** Rebalance nominal weights across short/belly/long buckets or hedge excess key-rate DV01 before approving risk sign-off.

### Failure Scenario D: Non-Positive / Unattainable Price in YTM Inversion (`ValidationError` / HTTP 400)
- **Trigger:** Corrupted clean/dirty price (`<= 0` or exceeding undiscounted cash-flow upper bound) passed to `/price`.
- **Observed Behaviour:** `yield_from_dirty_price()` fails fast with `ValidationError` (HTTP `400 Bad Request`) rather than returning `NaN` or looping indefinitely.
- **Recovery:** Validate quote scaling (per £100 nominal vs. per £1) and retry with clean quotes.
