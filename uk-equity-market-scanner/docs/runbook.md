# Operations Runbook & Failure/Recovery Scenario

## 1. Operating Mode & Safety Controls

- **Default mode**: `offline_simulation` (`allow_live_network: false`). No external API calls, market data subscriptions, brokerage accounts, or credentials are required.
- **Secrets hygiene**: Never commit API keys, vendor tokens, or `.env` files to Git. Any future external feed adapter must read credentials from environment variables outside source control and log redacted identifiers only.
- **Data licensing**: Bundled fixtures carry licence `SYNTHETIC-OFFLINE-CC0-DEMO`. Before replacing fixtures with licensed LSE/RNS/vendor feeds, verify redistribution rights and update `data_licence` in `configs/scanner_config_v1.json`.

---

## 2. Standard Operating Procedures

### Run Automated Verification Suite
```bash
./scripts/run_tests.sh
```

### Run Offline Portfolio Demo & Scheduled Snapshot
```bash
./scripts/run_demo.sh --output-dir artifacts/demo
```

### Run an Ad-Hoc DSL Screen with CSV Export
```bash
PYTHONPATH=src python3 -m uk_equity_scanner.cli screen \
  --dsl "adv_value_gbp_20d >= 5000000 AND pe_ratio <= 18 AND dividend_yield_pct >= 3.0" \
  --sort-by dividend_yield_pct \
  --sort-dir desc \
  --csv-out artifacts/value_screen.csv
```

### Launch Local Zero-Dependency Search Dashboard & API
```bash
PYTHONPATH=src python3 -m uk_equity_scanner.cli serve --host 127.0.0.1 --port 8080
```
Endpoints exposed:
- `GET /` — Interactive HTML search, filter, and data-lineage dashboard
- `GET /health` — Service health, config version, and licence
- `GET /screen` / `POST /screen` — Composable DSL or JSON-spec screening & ranking
- `GET /lineage/{ticker_or_isin}` — Full freshness & PIT filing lineage
- `GET /export/csv` — CSV download with metadata header
- `GET /snapshots` — Persisted scheduled snapshot history
- `GET /alerts` / `POST /alerts/scan` — Deduplicated alert inspection and evaluation

---

## 3. Documented Failure & Recovery Scenario

### Scenario: Degraded Market-Data Vendor Feed + Duplicate Alert Replay
**Simulated Failure (`fixtures/failure_recovery_quotes.json`):**
At `2026-03-10T15:30:00Z`, the simulated L1 feed experiences three concurrent faults:
1. **Feed lag (staleness)**: `SHEL.L`, `AZN.L`, `HSBA.L`, and `RR.L` freeze at `14:45:00Z` (2,700s old > 900s freshness threshold), alongside baseline stale ticker `STAL.L` (7,200s old).
2. **Corrupt price packet**: `BARC.L` arrives with negative price `-250.00 GBX`.
3. **Currency tag corruption**: `RIO.L` arrives tagged with unsupported currency `USD`.

### Observed System Behaviour During Failure
- The scanner **does not crash** and **never promotes stale or corrupt data** into screening results or alerts.
- `build_pit_universe` explicitly rejects all 7 degraded/stale instruments (`excluded_stale = 5`, `excluded_invalid = 2`), logging structured reason codes (`STALE_QUOTE_AGE_2700S_EXCEEDS_900S`, `INVALID_NON_POSITIVE_QUOTE_PRICE`, `UNSUPPORTED_QUOTE_CURRENCY_USD`) under correlation ID `DRILL-DEGRADED-01`.
- Eligible universe safely shrinks from `17` to `11` fresh instruments; liquidity/momentum matches shrink from `11` to `6`.

### Recovery Procedure & Verification
1. Switch back to healthy feed (`fixtures/quotes.json`) once vendor SLA is restored.
2. Re-run scheduled snapshot (`DRILL-RECOVERED-02`): all 6 affected equities return cleanly (`restored_eligible_delta = +6`, `excluded_invalid = 0`), while `STAL.L` remains properly quarantined.
3. Re-run alert evaluation twice (`DRILL-ALERT-01` and `DRILL-ALERT-REPLAY-02`) to verify recovery replays do not spam duplicate alerts:
   - First scan: `23` alerts emitted, `0` suppressed.
   - Immediate replay scan: `0` alerts emitted, `23` duplicates suppressed via SQLite `UNIQUE(dedupe_key)`.
4. Inspect `artifacts/demo/failure_recovery_report.json` and `artifacts/demo/audit_trail.jsonl` to confirm complete correlation ID traceability.
