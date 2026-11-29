# Implementation Notes

## Phase 1: Foundation and Contracts
- Implemented immutable domain models (`ParentOrder`, `ChildFill`, `MarketQuote`, `MarketTrade`, `FxRate`, `FeeBreakdown`, `TCAConfig`) using exact `decimal.Decimal` quantities and prices.
- Built canonical normalization (`src/tca_platform/domain/normalizer.py`) covering BUY/SELL aliases (including FIX tags `1`/`2`/`5`), uppercase instrument/venue codes, strict UTC timezone enforcement (rejecting naive timestamps), crossed-quote rejection, inverted timestamp rejection, and UK `GBX`/`GBp` -> `GBP` minor-currency scaling.
- Added optional Project 25 FIX 4.4 ExecutionReport (`35=8`) JSONL adapter (`normalize_fix_execution_report`, `load_fix_execution_reports_jsonl`) verified against `fixtures/sample_fix_exec_reports.jsonl`.
- Built reconciliation controls (`src/tca_platform/domain/reconciliation.py`) for orphan-fill detection, idempotent duplicate-fill deduplication, conflicting-duplicate quarantine, overfill guards, and parent/child explicit fee double-count prevention.
- Automated tests: `tests/test_phase1_foundation.py` (7 tests).

## Phase 2: Core Implementation
- Built `MarketTapeIndex` (`src/tca_platform/domain/market_data.py`) with binary-searched as-of quote lookup strictly prohibiting future quotes (`quote.ts <= target_ts`), enforcing `max_quote_age_seconds`, computing interval VWAP, piecewise-constant interval TWAP, official closing auction price (with explicit `DEGRADED` fallback tagging), post-trade markouts (+60s, +300s), and market-condition regime classification.
- Built `FxConverter` (`src/tca_platform/domain/fx.py`) supporting strict as-of direct, inverse, and single-hop triangulated FX conversions with staleness checks.
- Built `TCACalculator` (`src/tca_platform/domain/calculator.py`) implementing side-aware signed slippage (`+bps` = cost, `-bps` = savings) and the exact Perold Implementation Shortfall decomposition (Delay + Execution + Explicit Fees + Opportunity Cost = Total IS).
- Created hand-calculated analytical fixture suite `fixtures/golden_cases.json` verifying BUY partial fills, SELL price improvement with EUR->GBP FX conversion, GBX->GBP pence normalization, and future-quote blocking.
- Automated tests: `tests/test_phase2_tca_core.py` (5 tests).

## Phase 3: Reliability and Domain Controls
- Implemented `src/tca_platform/domain/aggregator.py` producing notional-weighted TCA breakdowns across `overall`, `schedule`, `strategy`, `broker`, `order_size` (% ADV), `market_condition`, `instrument`, `currency`, and child-fill `venue` attribution.
- Enforced insufficient-data isolation (never imputing 0 for missing close/quote/FX/VWAP benchmarks), quarantined-order exclusion from aggregations, and low-sample warnings (`[LOW_N]` when valid count < `min_bucket_sample_size`).
- Implemented persistent `SQLiteTCAStore` (`src/tca_platform/adapters/sqlite_store.py`) recording `run_id`, `correlation_id`, `config_version`, `config_fingerprint`, `input_fingerprint`, queryable parent/child metrics, and `audit_events`.
- Added optional DuckDB SQL and Polars DataFrame adapters (`src/tca_platform/adapters/analytics_backends.py`) with clean availability probing and zero-dependency fallback.
- Automated tests: `tests/test_phase3_reliability.py` (3 tests).

## Phase 4: Integration, Reporting, and Demo
- Built deterministic synthetic simulator (`src/tca_platform/domain/simulator.py`) comparing `SCHEDULE_A_AGGRESSIVE_IS` vs `SCHEDULE_B_PASSIVE_VWAP` across an identical 8-order multi-currency institutional basket (16 parent orders, 104 child fills, 1,446 market quotes, 2,898 market trades, 34 FX fixings).
- Built reproducible report exporters (`src/tca_platform/adapters/reporters.py`) for JSON, CSV (`parent_tca.csv`, `child_fills_tca.csv`, `aggregations.csv`), Markdown (`tca_report.md`), and a self-contained offline interactive HTML dashboard (`dashboard.html`) with inline SVG cost decomposition charts and client-side filtering.
- Added optional FastAPI transport (`src/tca_platform/adapters/api.py`) and Streamlit dashboard (`src/tca_platform/adapters/dashboard_streamlit.py`).
- Added CLI (`src/tca_platform/cli.py`), executable `./scripts/run_demo.sh` and `./scripts/run_tests.sh`, and GitHub Actions CI workflow (`.github/workflows/ci.yml`).
- Automated tests: `tests/test_phase4_integration.py` (2 end-to-end integration tests).
