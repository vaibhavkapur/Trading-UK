# Operations Runbook & Failure/Recovery Procedures

## 1. Daily Risk Batch Execution

Run the daily risk batch from a clean checkout with no credentials or external network access:

```bash
./scripts/run_demo.sh --output-dir artifacts/demo_output
```

Or invoke a targeted run with explicit correlation ID and SQLite audit ledger:

```bash
PYTHONPATH=src python3 -m hedge_fund_risk.cli daily-report \
  --config configs/default_risk_config.json \
  --positions fixtures/positions.json \
  --market fixtures/market_snapshot.json \
  --returns fixtures/historical_returns.csv \
  --stress fixtures/stress_scenarios.json \
  --correlation-id DAILY-20260615-01 \
  --output-dir artifacts/daily_20260615 \
  --db artifacts/risk_audit.sqlite
```

## 2. Failure Modes & Remediation

### A. Missing Price or Missing FX Rate (`ReportStatus.BLOCKED`)

- **Trigger:** Any position lacks a valid positive quote, has a currency mismatch between position and quote, or lacks an FX rate to `GBP` (for either positions or cash balances).
- **Default Behavior (`block_report_on_missing_data: true`):** Exit code `2`, `status = BLOCKED`, analytics omitted so downstream risk committees never act on partial NAV/VaR. Every offending instrument/currency is itemized in `snapshot.data_issues`.
- **Remediation:**
  1. Inspect `data_issues` in the blocked JSON/Markdown report or terminal output.
  2. Source and validate the missing price or WM/Reuters-equivalent FX quote.
  3. Re-run with a new `correlation_id` (never overwrite the blocked audit trail).
  4. Verify `status = COMPLETE` and `reconciliation_checks.nav_reconciled = true`.
- **Degraded Diagnostic Mode:** Setting `block_report_on_missing_data: false` produces `ReportStatus.INCOMPLETE` with explicit `REPORT INCOMPLETE` disclosures for triage only.

### B. Stale Market Quotes

- **Trigger:** Quote timestamp older than `max_price_age_minutes` / `max_fx_age_minutes` (default `180` minutes relative to `as_of_timestamp`).
- **Behavior:** Logged as `STALE_MARKET_PRICE` / `STALE_FX_QUOTE`. Defaults to warning; set `block_report_on_stale_data: true` to enforce hard blocking.

### C. Limit Breach Escalation & Separate Acknowledgement

Breaches are **never** auto-acknowledged during report generation. They are persisted as `OPEN` in `risk_audit.sqlite` with assigned escalation owner and SLA minutes.

1. List open breaches:
   ```bash
   PYTHONPATH=src python3 -m hedge_fund_risk.cli list-breaches --db artifacts/demo_output/risk_audit.sqlite --status OPEN
   ```
2. Record a separate audited acknowledgement:
   ```bash
   PYTHONPATH=src python3 -m hedge_fund_risk.cli ack-breach \
     --db artifacts/demo_output/risk_audit.sqlite \
     --breach-id <BREACH_ID> \
     --by "Name (Role)" \
     --rationale "Documented justification" \
     --action-plan "Specific remediation and target date"
   ```
3. Duplicate acknowledgements and empty actor/rationale/action-plan fields are rejected to preserve audit integrity.

## 3. Regulatory & Production Disclaimers

This repository is an educational institutional engineering prototype running on synthetic fixtures. Production deployment for a UK-regulated AIFM or algorithmic trading firm requires independent model validation, verified market-data entitlements, access controls, immutable WORM archival, and FCA/PRA compliance review.
