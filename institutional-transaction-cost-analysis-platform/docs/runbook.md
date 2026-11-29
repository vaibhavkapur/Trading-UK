# Operations Runbook — Institutional TCA Platform

## 1. Quick Start (Zero External Dependencies)

Requires Python 3.9+.

```bash
# Run full unit, golden-case, failure-mode, and integration test suite
./scripts/run_tests.sh

# Run offline portfolio demonstration (schedule comparison + golden check + failure/recovery drill)
./scripts/run_demo.sh
```

Outputs are written to `artifacts/demo/`:
- `tca_report.json` — full auditable JSON payload with metadata, correlation ID, and config/input hashes
- `tca_report.md` — Markdown executive summary and cost decomposition tables
- `dashboard.html` — self-contained offline interactive HTML dashboard with inline SVG charts
- `parent_tca.csv`, `child_fills_tca.csv`, `aggregations.csv` — tabular exports
- `tca_store.sqlite3` — persistent SQLite analytical & audit event database
- `golden_verification.json` — hand-calculated analytical regression proof
- `failure_recovery_drill.json` — degraded vs remediated replay evidence

## 2. CLI Commands

```bash
# Analyze a custom JSON dataset
PYTHONPATH=src python3 -m tca_platform.cli --root . analyze \
  --input fixtures/schedule_comparison_dataset.json \
  --output-dir artifacts/custom_run

# Run hand-calculated golden-case verification only
PYTHONPATH=src python3 -m tca_platform.cli --root . golden-check

# Regenerate deterministic synthetic schedule comparison fixture
PYTHONPATH=src python3 -m tca_platform.cli --root . generate-fixtures --seed 20261128
```

## 3. Optional Stack Extras (DuckDB, Polars, FastAPI, Streamlit, pytest)

Install optional extras in a virtual environment if desired:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[analytics,api,dashboard,dev]"

# Run tests with pytest
pytest

# Launch optional FastAPI read-only/offline API
uvicorn tca_platform.adapters.api:create_app --factory --port 8000

# Launch optional Streamlit interactive dashboard
streamlit run src/tca_platform/adapters/dashboard_streamlit.py -- --report artifacts/demo/tca_report.json
```

## 4. Failure & Recovery Operating Procedure

When upstream feeds degrade, the engine isolates impacted orders without crashing or fabricating benchmarks:

| Failure Mode | Observed Status & Reason Code | Remediation Action |
|---|---|---|
| Market data starts after arrival_ts | `INSUFFICIENT_DATA` (`NO_PRIOR_QUOTE_LOOKAHEAD_BLOCKED`) | Backfill pre-arrival L1 quote snapshot and replay batch |
| Quote older than `max_quote_age_seconds` | `INSUFFICIENT_DATA` (`STALE_QUOTE`) | Verify market-data feed heartbeat, backfill quotes, replay |
| Duplicate drop-copy child fill | `DEGRADED` (`DUPLICATE_FILL_DEDUPLICATED`) | Confirm idempotent drop-copy dedup; investigate broker resend |
| Conflicting duplicate or overfill | `QUARANTINED` (`CONFLICTING_DUPLICATE_FILL` / `OVERFILL_DETECTED`) | Halt automated reporting; reconcile OMS fills against FIX drop-copy |
| Missing or stale FX rate | `INSUFFICIENT_DATA` (`MISSING_FX_RATE` / `STALE_FX_RATE`) | Ingest WM/Refinitiv or authorized fixing tape and replay |

All degraded and remediated runs share correlation IDs in `audit_events` inside `tca_store.sqlite3` for full traceability.
