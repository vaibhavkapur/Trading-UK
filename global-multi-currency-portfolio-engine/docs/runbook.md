# Operations Runbook

## 1. Prerequisites

- Python 3.9+ (standard library only for core engine, tests, SQLite persistence, HTML dashboard, and CLI demo).
- Optional extras:
  - FastAPI service: `pip install -e '.[api]'`
  - Pytest + Hypothesis: `pip install -e '.[dev]'`
  - PostgreSQL driver: `pip install -e '.[postgres]'`

No API keys, brokerage credentials, or network access are required for offline operation.

## 2. Standard Commands

### Run Full Test Suite
```bash
./scripts/run_tests.sh
```
Uses `pytest` if available, otherwise falls back seamlessly to `python3 -m unittest discover`.

### Run Offline Multi-Currency Demo
```bash
./scripts/run_demo.sh --output-dir artifacts/demo
```
Optional flags:
- `--cost-basis FIFO|AVERAGE_COST` — override lot accounting method
- `--config configs/default.json` — select configuration file
- `--fixtures-dir fixtures` — select fixture directory

### Inspect Exported Audit Pack
After running the demo, inspect `artifacts/demo/`:
- `dashboard.html` — open directly in any browser for visual EOD NAV, currency exposure, open positions, attribution, and reconciliation status
- `reconciliation_report.json` — pass/fail gate and per-control diagnostics
- `nav_snapshots.json` — 5 daily GBP NAV snapshots with full FX rate paths and SHA-256 state digests
- `attribution_report.json` — daily and cumulative local-vs-FX P&L decomposition
- `audit_records.jsonl` — append-only correlation-ID audit trail
- `trial_balance.csv`, `positions.csv`, `ledger_postings.csv` — tabular accounting extracts
- `portfolio_audit.sqlite` — relational persistence archive

## 3. Failure & Recovery Playbook

### Scenario A: Missing or Stale As-Of FX Rate (`MissingFxRateError` / `StaleFxRateError`)
- **Symptom**: `value_portfolio(as_of)` aborts and refuses to emit a NAV snapshot.
- **Why**: Silent zero or default-1 FX conversion is prohibited because it corrupts multi-currency NAV.
- **Recovery**:
  1. Check the error message for the missing currency pair and `as_of` UTC timestamp.
  2. Ingest a verified quote (direct or triangulatable via an existing hub currency like `GBP`, `USD`, or `EUR`) with `quote.as_of <= valuation_as_of` within `max_fx_staleness_hours`.
  3. Re-run `value_portfolio(as_of)` and confirm `run_daily_reconciliation` passes.

### Scenario B: Duplicate Event Conflict (`DuplicateEventConflictError`)
- **Symptom**: Re-ingesting an `event_id` with modified amount, price, or timestamp fails closed.
- **Why**: Event logs are immutable; silent overwrites destroy auditability.
- **Recovery**:
  1. Compare incoming payload against the stored event in `ledger_events` using `correlation_id`.
  2. If the original event was erroneous, do **not** mutate it; issue a new compensating adjustment event with a new `event_id` and incremented revision/reference.

### Scenario C: External Custodian Break (`external_custodian_tie_out` FAIL)
- **Symptom**: Reconciliation report returns `passed: false` with cash or share count discrepancies.
- **Recovery**:
  1. Inspect `reconciliation_report.json` for exact currency/instrument differences (`settled_cash`, `pending_settlement_cash`, `positions`).
  2. Verify whether a T+N settlement date or corporate action (split/dividend) is missing from internal events.
  3. Ingest the missing event, re-run reconciliation, and verify all 5 controls return `PASS`.

## 4. PostgreSQL Schema Deployment (Optional)

Never store database credentials in Git. Pass the connection string via the `PORTFOLIO_POSTGRES_DSN` environment variable and apply `configs/postgres_schema.sql` to your target database.
