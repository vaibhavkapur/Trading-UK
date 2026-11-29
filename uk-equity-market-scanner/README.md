# UK Equity Market Scanner

**Project 18/30** · Offline-first searchable UK equity screening and alert platform with **point-in-time (PIT) fundamentals**, **quote freshness controls**, and **exact Decimal GBX/GBP normalization**.

> **Disclaimer:** This is a reproducible engineering prototype built on 100% synthetic LSE fixtures (`SYNTHETIC-OFFLINE-CC0-DEMO`). It is not a live market-data service, brokerage system, or investment advice, and historical screens are never presented as expected returns.

---

## Architecture

```mermaid
flowchart LR
    FIX["Synthetic LSE Fixtures<br/>(ISIN, MIC, GBX/GBP, OHLCV, RNS)"] --> PIT["Point-in-Time Engine<br/>(Effective Dates, Quote Freshness,<br/>published_at <= as_of, Restatements)"]
    PIT --> NORM["Exact Decimal Normalizer<br/>(GBX / 100 -> GBP)"]
    NORM --> MET["Null-Safe Metrics & Ratios<br/>(ADV GBP, Volatility, Momentum,<br/>Market Cap, P/E, P/B, EV/EBITDA)"]
    MET --> DSL["Safe Screening DSL & Ranker<br/>(AST Parser, Composable Filters)"]
    MET --> ALERT["Duplicate-Resistant Alerts<br/>(rule_id, isin, window_bucket)"]
    DSL --> STORE["SQLite WAL Store &<br/>JSONL Audit Trail<br/>(+ Optional DuckDB)"]
    ALERT --> STORE
    DSL --> UI["CSV Export w/ Lineage,<br/>Interactive HTML Dashboard,<br/>FastAPI / Stdlib HTTP & Streamlit"]
```

### Project Layout

```text
uk-equity-market-scanner/
├── configs/
│   ├── scanner_config_v1.json            # Versioned rounding, freshness, metrics, governance config
│   └── alert_rules.json                  # Declarative DSL alert rules and dedupe windows
├── docs/
│   ├── architecture.md                   # Dataflow, GBX/GBP math, PIT semantics, DSL & tolerances
│   ├── runbook.md                        # SOP, API endpoints, and failure/recovery drill
│   └── implementation_notes.md           # Phases 1–4 milestone log
├── fixtures/                             # Deterministic 100% synthetic LSE fixtures
│   ├── instruments.json                  # 19 LSE/AIM instruments (GBX & GBP, IPO & delisted)
│   ├── quotes.json                       # Current & historical quotes (incl. stale STAL.L)
│   ├── failure_recovery_quotes.json      # Degraded feed (lag, negative price, USD currency)
│   ├── ohlcv_daily.csv                   # 75 trading days of split-adjusted OHLCV bars
│   └── fundamentals.jsonl                # RNS-timestamped filings, restatements & future filings
├── scripts/
│   ├── run_tests.sh                      # One-command automated test suite
│   └── run_demo.sh                       # One-command offline portfolio demo
├── src/uk_equity_scanner/
│   ├── domain/                           # Pure domain logic (models, currency, pit, metrics, dsl, alerts)
│   ├── ports/                            # Protocol interfaces decoupling domain from transports
│   ├── adapters/                         # Fixture loader, SQLite WAL, optional DuckDB, CSV, HTML/Streamlit, FastAPI/HTTP
│   ├── application/                      # EquityScannerService orchestrator
│   ├── fixtures_generator.py             # Deterministic synthetic LSE fixture generator
│   └── cli.py                            # CLI entry point
├── tests/                                # Unit, PIT, DSL, alert, API, export & failure-drill tests
├── plan.md
└── pyproject.toml
```

---

## Quickstart (Zero Secrets, Offline-First)

Requires **Python 3.9+** using the standard library only — no external packages, API keys, or network access required.

### 1. Run the Automated Test Suite
```bash
./scripts/run_tests.sh
```
Runs 19 unit, point-in-time, DSL, deduplication, API, CSV export, and failure/recovery tests (uses `pytest` if installed, otherwise `python3 -m unittest`).

### 2. Run the Offline Portfolio Demo
```bash
./scripts/run_demo.sh
```
Filters the synthetic UK equity universe by liquidity and momentum (`adv_value_gbp_20d >= 5000000 AND momentum_20d >= 0.04`), verifies GBX vs GBP market-cap normalization, confirms stale-quote and future-filing exclusions, runs a deterministic historical replay (`2026-01-10T15:30:00Z`), demonstrates alert deduplication, executes the degraded-feed failure/recovery drill, and writes:
- `artifacts/demo/liquidity_momentum_screen.csv` (with timestamp, correlation ID, digest, and licence metadata)
- `artifacts/demo/liquidity_momentum_screen_dashboard.html` & `artifacts/demo/full_universe_dashboard.html` (offline interactive search & lineage inspector)
- `artifacts/demo/scanner_store.sqlite3` & `artifacts/demo/audit_trail.jsonl`

### 3. Optional Interactive Server & Extras
```bash
# Built-in zero-dependency HTTP server + interactive dashboard:
PYTHONPATH=src python3 -m uk_equity_scanner.cli serve --host 127.0.0.1 --port 8080

# Optional FastAPI / DuckDB / Streamlit extras:
pip install -e ".[api,analytics,ui,dev]"
PYTHONPATH=src streamlit run src/uk_equity_scanner/adapters/dashboard_streamlit.py
```

---

## Example Measured Output

Measured locally on **macOS (Darwin arm64, Apple Silicon)** with **Python 3.9.6** running `./scripts/run_demo.sh` against the bundled synthetic workload (**19 instruments**, **36 quotes**, **1,323 OHLCV bars**, **39 financial filings**, **3 alert rules**, SQLite WAL persistence, HTML/CSV exports, historical replay, and degraded-feed drill):

```text
====================================================================================
UK EQUITY MARKET SCANNER — OFFLINE PORTFOLIO DEMO
====================================================================================
Mode           : offline_simulation (zero network, zero secrets)
Config Version : 1.0.0 | Data Licence: SYNTHETIC-OFFLINE-CC0-DEMO
Environment    : Python 3.9.6 (Darwin arm64) | Elapsed: 187.84 ms
As-Of (UTC)    : 2026-03-10T15:30:00Z
------------------------------------------------------------------------------------
[1] Liquidity & Momentum Screen: `adv_value_gbp_20d >= 5000000 AND momentum_20d >= 0.04`
    Active: 18 | Fresh Eligible: 17 | Matched: 11 | Stale Excluded: 1 | Future Filings Blocked: 2
    Ticker   MIC   Ccy   Native Px     GBP Px    20d ADV  20d Mom  Age(s) Source / PIT Filing
    RR.L     XLON  GBX      787.07 £   7.8707  £ 172.14M  +23.10%     18s SYNTHETIC_LSE_L1_FEED | RNS-RR-FY2025-R1
    JET2.L   AIMX  GBX     1616.06 £  16.1606  £   8.16M  +18.95%    140s SYNTHETIC_LSE_L1_FEED | RNS-JET2-FY2025-R1
    BARC.L   XLON  GBX      354.85 £   3.5485  £ 110.86M  +18.73%     25s SYNTHETIC_LSE_L1_FEED | RNS-BARC-FY2025-R2
    SHEL.L   XLON  GBX     3184.80 £  31.8480  £ 271.58M  +17.30%     45s SYNTHETIC_LSE_L1_FEED | RNS-SHEL-FY2025-R1
    LSEG.L   XLON  GBX    13861.56 £ 138.6156  £ 139.07M  +16.69%     40s SYNTHETIC_LSE_L1_FEED | RNS-LSEG-FY2025-R1
    IMB.L    XLON  GBX     3345.38 £  33.4538  £  69.23M  +15.63%    120s SYNTHETIC_LSE_L1_FEED | RNS-IMB-FY2025-R1
    AUTO.L   XLON  GBX     1039.54 £  10.3954  £  24.05M  +15.17%     50s SYNTHETIC_LSE_L1_FEED | RNS-AUTO-FY2025-R1
    HSBA.L   XLON  GBX      815.49 £   8.1549  £ 178.14M  +14.65%     60s SYNTHETIC_LSE_L1_FEED | RNS-HSBA-FY2025-R1
    AZN.L    XLON  GBX    15897.93 £ 158.9793  £ 295.61M  +13.57%     30s SYNTHETIC_LSE_L1_FEED | RNS-AZN-FY2025-R1
    SMIT.L   XLON  GBP     16.2053 £  16.2053  £  13.80M  +13.31%     65s SYNTHETIC_LSE_L1_FEED | RNS-SMIT-FY2025-R1
    TSCO.L   XLON  GBX      409.48 £   4.0948  £  55.44M   +9.78%     90s SYNTHETIC_LSE_L1_FEED | RNS-TSCO-FY2025-R1
------------------------------------------------------------------------------------
[2] GBX vs GBP Normalization Check (Selected Instruments)
    AZN.L    quoted=GBX native= 15897.93 -> GBP=£158.9793  | shares=1,550,000,000 | mkt_cap=£246.42B
    SHEL.L   quoted=GBX native=  3184.80 -> GBP=£31.8480   | shares=6,100,000,000 | mkt_cap=£194.27B
    ISF.L    quoted=GBP native=   8.5473 -> GBP=£8.5473    | shares=1,250,000,000 | mkt_cap=£ 10.68B
    SMIT.L   quoted=GBP native=  16.2053 -> GBP=£16.2053   | shares=  620,000,000 | mkt_cap=£ 10.05B
------------------------------------------------------------------------------------
[3] Stale / Inactive Exclusions & PIT Future Filing Guard
    EXCLUDED DARK.L   (GB00SYNTHDEL04) | INACTIVE_EFFECTIVE_DATE
    EXCLUDED STAL.L   (GB00SYNTHSTL02) | STALE_QUOTE_AGE_7200S_EXCEEDS_900S
    Historical Replay (2026-01-10T15:30:00Z): matched=17 | future_filings_blocked=21 | deterministic_digest_match=True
------------------------------------------------------------------------------------
[4] Duplicate-Resistant Alert Engine
    First scan : emitted=23 | suppressed=0
    Replay scan: emitted=0 | suppressed=23
------------------------------------------------------------------------------------
[5] Failure / Recovery Drill (Degraded Vendor Feed -> Safe Exclusion -> Recovery)
    Degraded feed : fresh=11 | stale_excluded=5 | invalid_excluded=2 | matched=6
    Recovered feed: fresh=17 | stale_excluded=1 | invalid_excluded=0 | restored_delta=+6
```

---

## Failure / Recovery Summary

See [docs/runbook.md](docs/runbook.md) for the full runbook. Under the simulated degraded vendor feed (`fixtures/failure_recovery_quotes.json`), 4 stale quotes (`SHEL.L`, `AZN.L`, `HSBA.L`, `RR.L` at 2,700s lag), 1 negative price (`BARC.L`), and 1 unsupported currency (`RIO.L` tagged `USD`) are safely quarantined without interrupting screening for healthy equities. Restoring the feed recovers all `+6` equities while SQLite `UNIQUE(dedupe_key)` guarantees `0` duplicate alerts on replay.

---

## Limitations

- **Synthetic data only**: Bundled prices, volumes, and financial statements are deterministic synthetic fixtures; live LSE/RNS integration requires licensed vendor adapters and compliance review.
- **Currency scope**: Supports `GBX` and `GBP` directly; non-sterling exchange listings (e.g., `USD`/`EUR` dual-listed lines) require an audited point-in-time FX conversion layer before admission.
- **Corporate actions**: Uses split-adjusted OHLCV (`adjustment_factor`) without dividend reinvestment (total-return indexing is out of scope for this prototype).
- **Single-node persistence**: Default SQLite WAL store suits local/prototype workloads; multi-writer production deployments should swap in PostgreSQL via the `ScannerStore` port.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/uk-equity-market-scanner.yml)
