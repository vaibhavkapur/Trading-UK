# Institutional Transaction Cost Analysis Platform

Offline-first institutional Transaction Cost Analysis (TCA) engineering prototype measuring **Perold Implementation Shortfall** (Delay, Execution / Market Impact, Explicit Fees & Taxes, Opportunity Cost), **multi-benchmark slippage** (Arrival, Interval VWAP, Interval TWAP, Close), **venue execution attribution** (effective half-spread and post-trade markouts), and **multi-currency FX normalization** (including UK `GBX` pence-to-`GBP` scaling).

> **Operating Mode & Disclaimer:** Defaults to offline synthetic simulation and local fixtures with zero credentials, no live broker connectivity, and no paid market-data subscriptions. This is an educational institutional engineering prototype, not a production trading or regulatory reporting service.

---

## Architecture

```mermaid
flowchart LR
    FIX["Fixtures / Optional FIX 4.4 JSONL"] --> NORM["Domain Normalizer\n(UTC, Side, GBX->GBP, Decimal)"]
    NORM --> RECON["Parent-Child Reconciliation\n(Dedup, Overfill, Fee Double-Count Guard)"]
    TAPE["MarketTapeIndex\n(Strict As-Of Quotes, VWAP/TWAP/Close)"] --> CALC["TCACalculator\n(Signed Slippage & Perold IS)"]
    FX["FxConverter\n(Strict As-Of FX Rates)"] --> CALC
    RECON --> CALC
    CALC --> AGG["Multi-Dimensional Aggregator\n(Schedule, Strategy, Venue, Size, Regime)"]
    AGG --> STORE["SQLite Audit Store\n(+ Optional DuckDB / Polars)"]
    AGG --> EXP["Reproducible Exports\n(JSON, CSV, Markdown, Offline HTML)"]
    AGG --> UI["Optional FastAPI / Streamlit"]
```

See [docs/architecture.md](docs/architecture.md) and [docs/limitations_and_methodology.md](docs/limitations_and_methodology.md) for complete formulas and contracts.

---

## Quick Start

Requires Python 3.9+ (zero third-party runtime dependencies for the core engine, CLI, SQLite store, and offline HTML dashboard).

### 1. Run Automated Tests (One Command)

```bash
./scripts/run_tests.sh
```

### 2. Run Offline Portfolio Demo (One Command)

```bash
./scripts/run_demo.sh
```

This runs:
1. Two-schedule institutional execution comparison (`SCHEDULE_A_AGGRESSIVE_IS` vs `SCHEDULE_B_PASSIVE_VWAP`) on `fixtures/schedule_comparison_dataset.json`
2. Hand-calculated golden-case verification (`fixtures/golden_cases.json`)
3. Documented failure-and-recovery incident drill (lookahead quote block, stale quote rejection, duplicate fill deduplication, missing FX flagging -> remediated replay)
4. Export of JSON, CSV, Markdown, SQLite audit DB, and self-contained offline `dashboard.html` under `artifacts/demo/`

### Optional Extras (DuckDB, Polars, FastAPI, Streamlit, pytest)

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[analytics,api,dashboard,dev]"
pytest
```

---

## Portfolio Demonstration: Schedule Comparison Output

Measured locally on Python 3.9.6 (macOS), config version `1.0.0` (`hash=49efe7b5f9e30204`), dataset `uk_institutional_schedule_comparison_v1` (`seed=20261128`, `input_hash=17d74d4ae96f1fef`, 16 parent orders / 104 child fills across `VOD.L` [GBX], `AZN.L` [GBX], `HSBA.L` [GBP], `SAP.DE` [EUR], `AAPL.OQ` [USD], and `MIDCAP.L` [GBP], reporting currency `GBP`, exact `Decimal` with `ROUND_HALF_EVEN`).

**Sign convention:** `+bps` = adverse cost / shortfall; `-bps` = price improvement / savings.

| Cost Component | `SCHEDULE_A_AGGRESSIVE_IS` | `SCHEDULE_B_PASSIVE_VWAP` | Delta (`B - A`) |
|---|---:|---:|---:|
| Valid IS Orders | 8 / 8 | 8 / 8 | — |
| Benchmark Notional (GBP) | 43,293,590.34 | 43,293,590.34 | — |
| Avg Fill Rate (%) | 99.50% | 95.75% | — |
| Delay Cost (bps) | +4.16 | +4.50 | +0.34 |
| Execution / Market Impact (bps) | +0.09 | -1.22 | -1.31 |
| Explicit Fees & Taxes (bps) | +8.04 | +6.91 | -1.13 |
| Opportunity Cost (bps) | -0.04 | +0.06 | +0.10 |
| **Total Implementation Shortfall (bps)** | **+12.25** | **+10.25** | **-2.00** |
| Interval VWAP Slippage (bps) | +9.44 | +2.03 | -7.41 |
| Interval TWAP Slippage (bps) | +9.51 | +1.92 | — |
| **Total IS Cost (GBP)** | **53,013.27** | **44,368.13** | **-8,645.14** |

**Key takeaway from the decomposition:** On this simulated multi-currency basket, `SCHEDULE_B_PASSIVE_VWAP` reduces total IS by **2.00 bps** (**GBP 8,645.14**) via lower execution slippage (`-1.31 bps`) and lower explicit broker/venue fees (`-1.13 bps`), while incurring slightly higher delay (`+0.34 bps`) and opportunity cost (`+0.10 bps`) due to a lower average fill rate (`95.75%` vs `99.50%`).

### Golden-Case Analytical Verification (`./scripts/run_demo.sh` / `golden-check`)

All 4 hand-calculated cases pass within `bps_abs_tolerance = 0.0005` bps:
- `GOLDEN-BUY-PARTIAL`: BUY 1,000 GBP, 800 filled (400 @ 101.00, 400 @ 101.50), $P_d=100$, $P_a=100.50$, $P_c=102$, fees=50 -> Delay `+40.00`, Exec `+60.00`, Fees `+5.00`, Opp `+40.00` = **`+145.0000` bps** (`+1,450.00` GBP)
- `GOLDEN-SELL-IMPROVE-EUR`: SELL 1,000 EUR @ 200.50 vs $P_a=200.00$ (`EUR/GBP = 0.85`), fees=40 EUR -> Exec `-25.00`, Fees `+2.00` = **`-23.0000` bps** (`-391.00` GBP)
- `GOLDEN-GBX-PENCE`: BUY 10,000 `GBX` (1000p -> £10.00 arrival, 1002p -> £10.02 fill), fees=£50 -> **`+25.0000` bps** (`+250.00` GBP)
- `GOLDEN-FUTURE-QUOTE-BLOCKED`: Quote at `arrival_ts + 1s` strictly blocked -> `INSUFFICIENT_DATA` (`NO_PRIOR_QUOTE_LOOKAHEAD_BLOCKED`)

---

## Documented Failure & Recovery Scenario

Captured in `artifacts/demo/failure_recovery_drill.json` and persisted in `tca_store.sqlite3` under a shared `correlation_id`:

1. **Phase 1 (Degraded Feed):**
   - `ORD-LOOKAHEAD`: Quotes exist only after `arrival_ts` -> flagged `INSUFFICIENT_DATA` (`NO_PRIOR_QUOTE_LOOKAHEAD_BLOCKED`), `total_is_bps = null`.
   - `ORD-STALE`: Prior quote is 180s old (> 60s limit) -> flagged `INSUFFICIENT_DATA` (`STALE_QUOTE`), `total_is_bps = null`.
   - `ORD-DUP-REPLAY`: Duplicate drop-copy fill `F-DUP-1` replayed -> deduplicated idempotently (`filled_qty = 2000`, not 4000; flagged `DEGRADED`, `DUPLICATE_FILL_DEDUPLICATED`).
   - `ORD-MISSING-FX`: CHF order with missing `CHF/GBP` rate -> flagged `INSUFFICIENT_DATA` (`MISSING_FX_RATE`).
   - Result: `valid=0, degraded=1, insufficient_data=3, quarantined=0` (zero crash, zero fabricated benchmarks).
2. **Phase 2 (Remediated Replay):**
   - Pre-arrival quotes backfilled, fresh BARC.L quote restored, `CHF/GBP` fixing ingested, and clean drop-copy replayed.
   - Result: `valid=4, degraded=0, insufficient_data=0, quarantined=0`.

---

## Limitations & Causal Caveats

- **Adverse Selection & Endogeneity:** Passive limit orders fill disproportionately when market prices move against the trader; comparing filled prices without accounting for unfilled opportunity cost biases results toward passive algorithms.
- **Urgency Selection Bias:** In production desks, aggressive schedules are disproportionately chosen for high-alpha/urgent orders; observational schedule comparisons are not causal without randomized A/B allocation.
- **Small Sample Sensitivity:** Buckets with fewer than `min_bucket_sample_size` valid orders (e.g., `ILLIQUID` with 2 orders in the demo) are flagged `DEGRADED [LOW_N]`.
- **No Production Guarantees:** Synthetic intraday tape and illustrative UK SDRT/fee models are used for reproducible verification only.

---

## Repository Layout

```text
institutional-transaction-cost-analysis-platform/
├── configs/default_config.json
├── docs/
│   ├── architecture.md
│   ├── implementation_notes.md
│   ├── limitations_and_methodology.md
│   └── runbook.md
├── fixtures/
│   ├── golden_cases.json
│   ├── sample_fix_exec_reports.jsonl
│   └── schedule_comparison_dataset.json
├── scripts/
│   ├── run_demo.sh
│   └── run_tests.sh
├── src/tca_platform/
│   ├── domain/                # pure domain logic (zero external deps)
│   ├── ports/                 # storage protocol
│   ├── application/           # orchestration service, golden-check, drill
│   ├── adapters/              # SQLite, optional DuckDB/Polars, reporters, FastAPI, Streamlit
│   └── cli.py
├── tests/                     # Phase 1-4 unit, golden-case, failure-mode & integration tests
├── plan.md
├── pyproject.toml
└── README.md
```

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Implementation Notes](docs/implementation_notes.md)
- [Limitations & Methodology](docs/limitations_and_methodology.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/institutional-transaction-cost-analysis-platform.yml)
