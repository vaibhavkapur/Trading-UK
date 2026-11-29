# Implementation Notes

Milestone log tracking completion of all four phases in `plan.md`.

## Phase 1: Foundation and Contracts
- Implemented immutable domain models (`src/uk_equity_scanner/domain/models.py`) with strict UTC timezone validation and exact `Decimal` parsing.
- Implemented GBX/GBP exact currency normalization (`src/uk_equity_scanner/domain/currency.py`) with `ROUND_HALF_UP` quantization (`0.0001` GBP for prices, `0.01` GBP for market cap and traded value).
- Built deterministic synthetic LSE fixture generator (`src/uk_equity_scanner/fixtures_generator.py`) covering 19 instruments across `XLON` and `AIMX`, mixing GBX ordinary shares, GBP ETFs/investment trusts (`ISF.L`, `SMIT.L`), a delisted security (`DARK.L`), a recent IPO (`NEWT.L`), a stale-quote equity (`STAL.L`), a loss-making AIM biotech (`LOSS.L`), restated filings (`BARC.L`), and unpublished future filings (`AZN.L`, `SHEL.L`).
- Implemented `LocalFixtureRepository` and versioned JSON config/rules loaders (`src/uk_equity_scanner/adapters/fixture_loader.py`).
- Added unit tests in `tests/test_currency_and_loaders.py`.

## Phase 2: Core Implementation
- Implemented point-in-time controls (`src/uk_equity_scanner/domain/pit.py`) enforcing effective date bounds, quote freshness (`max_quote_age_seconds`), OHLCV look-ahead guards, and RNS filing `published_at <= as_of` checks with revision resolution.
- Implemented null-safe metrics & financial ratios (`src/uk_equity_scanner/domain/metrics.py`): 20d ADV, 20d ADV GBP, relative volume, 20d annualized log-return volatility, 5d/20d/60d momentum, SMA20, exact market cap, P/E, P/B, EV/EBITDA, dividend yield, D/E, and ROE.
- Added PIT and numerical accuracy tests in `tests/test_pit_and_metrics.py`.

## Phase 3: Reliability and Domain Controls
- Implemented a zero-`eval()` recursive-descent Screening DSL parser, composable filter AST (`AndFilter`, `OrFilter`, `NotFilter`, `FieldPredicate`), JSON filter spec builder, and deterministic null-last ranker (`src/uk_equity_scanner/domain/dsl.py`).
- Implemented duplicate-resistant alert evaluation with deterministic UTC window bucketing and `(rule_id, isin, window_bucket)` deduplication keys (`src/uk_equity_scanner/domain/alerts.py`).
- Implemented SQLite WAL persistence (`src/uk_equity_scanner/adapters/sqlite_store.py`) with `UNIQUE(dedupe_key)` and append-only JSONL audit logging, plus an optional DuckDB analytical adapter (`src/uk_equity_scanner/adapters/duckdb_store.py`).
- Added DSL, snapshot, and alert deduplication tests in `tests/test_dsl_snapshots_alerts.py`.

## Phase 4: Integration, Reporting and Demo
- Implemented `EquityScannerService` (`src/uk_equity_scanner/application/scanner_service.py`) supporting deterministic historical screens with SHA-256 `result_digest` and an executable failure/recovery drill.
- Implemented CSV exporter with `# as_of`, `# correlation_id`, `# config_version`, `# data_licence`, and `# result_digest` metadata headers (`src/uk_equity_scanner/adapters/csv_export.py`).
- Built self-contained interactive HTML search & lineage dashboard (`src/uk_equity_scanner/adapters/dashboard_html.py`), framework-agnostic HTTP/FastAPI adapter (`src/uk_equity_scanner/adapters/api.py`), optional Streamlit dashboard (`src/uk_equity_scanner/adapters/dashboard_streamlit.py`), and CLI (`src/uk_equity_scanner/cli.py`).
- Added end-to-end integration, export, API, and failure-drill tests in `tests/test_integration_export_api_drill.py` and multi-Python GitHub Actions CI (`.github/workflows/ci.yml`).
