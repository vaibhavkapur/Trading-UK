# Implementation Notes

## Phase 1 — Foundation and Contracts

- Implemented `DemoAllowlist` (`src/ig_engine/config.py`) to restrict all REST and Lightstreamer URLs to explicit demo or mock hosts (`demo-api.ig.com`, `demo-apd.marketdatasystems.com`, `localhost`, `127.0.0.1`) and permanently forbid live IG hosts (`api.ig.com`, `apd.marketdatasystems.com`, `live-api.ig.com`, or any non-`demo-` `*.ig.com` host).
- Implemented `SessionTokenManager` (`src/ig_engine/auth.py`) supporting both IG OAuth v3 (`Authorization: Bearer`) and legacy v2 (`CST` + `X-SECURITY-TOKEN`) sessions with proactive refresh within `refresh_skew_seconds` before expiry and full redaction of secrets in `__repr__`, `__str__`, and `redact_headers`.
- Captured realistic synthetic EPIC metadata and dealing rules in `fixtures/markets.json` covering FX Mini CFD (`CS.D.GBPUSD.MINI.IP`), FX Standard CFD (`CS.D.GBPUSD.CFD.IP`), Index Cash CFD (`IX.D.FTSE.CFD.IP`), Spread Bets (`IX.D.FTSE.DAILY.IP`, `CS.D.GBPUSD.TODAY.IP`), a `CLOSED` index with percentage stop distances (`IX.D.DAX.CFD.IP`), and a `SUSPENDED` FX market (`CS.D.EURUSD.CFD.IP`).
- Verified with `tests/test_phase1_auth_and_catalogue.py`.

## Phase 2 — Streaming Subscriptions and Quote Health

- Implemented `MockLightstreamerClient` and TLCP update parser (`parse_tlcp_update`) in `src/ig_engine/streaming.py` supporting IG's `MARKET:{epic}`, `ACCOUNT:{account_id}`, and `TRADE:{account_id}` channels.
- Added connection state management (`DISCONNECTED`, `CONNECTING`, `CONNECTED`, `RECONNECTING`) with exponential-backoff reconnection and automatic preservation of subscribed channels.
- Implemented `check_market_health` to fail closed on disconnected streams, unsubscribed EPICs, stale quotes exceeding `max_quote_age_seconds`, future-timestamp skew, and non-`TRADEABLE` market statuses.
- Verified with `tests/test_phase2_streaming.py`.

## Phase 3 — Exposure Model, Risk Guard, and Deal-Reference Confirmation

- Implemented exact-decimal `ExposureCalculator` (`src/ig_engine/exposure.py`) covering CFDs and spread bets, currency conversion to `GBP`, percentage and points margin factors, stop-loss risk, and realized P&L.
- Implemented `RiskGuard` (`src/ig_engine/risk.py`) validating streaming/quote health, market status, size bounds and increments, normal vs. controlled-risk stop/limit distances (`POINTS` and `PERCENTAGE`), directional validity, single-order/per-instrument/total gross exposure caps, stop-risk limits, margin utilization, and open-position count limits.
- Implemented `MockIGBroker` (`src/ig_engine/broker.py`), `ExecutionService` (`src/ig_engine/execution.py`), and `ExecutionStore` (`src/ig_engine/store.py`) enforcing:
  - Rejected confirmations (`dealStatus=REJECTED`) never create or mutate local positions.
  - Dropped stream confirmations automatically fall back to polling `GET /confirms/{dealReference}`.
  - Ambiguous submission timeouts (`TransportTimeoutError`) reconcile via `/confirms/{dealReference}` before any retry, preventing duplicate positions.
  - Full and partial close confirmations reconcile remaining position size, notional exposure, margin, stop risk, and realized P&L.
- Verified with `tests/test_phase3_exposure_risk_and_execution.py`.

## Phase 4 — SMA Replay, Reporting, API Controller, and Offline Demo

- Implemented deterministic `SMACrossoverStrategy` (`src/ig_engine/strategy.py`) with exact `Decimal` moving averages and documented `1e-8` crossover tolerance.
- Built `run_portfolio_demo` (`src/ig_engine/replay.py`) replaying synthetic GBP/USD and FTSE 100 streams across 5 end-to-end scenarios and emitting `deal_lifecycle_trace.json`, `demo_report.md`, and `demo_engine.sqlite`.
- Added transport-decoupled `EngineAPIController` + optional FastAPI app factory (`src/ig_engine/api.py`), CLI entry point (`src/ig_engine/cli.py`), one-command scripts (`scripts/run_demo.sh`, `scripts/run_tests.sh`), and GitHub Actions CI (`.github/workflows/ci.yml`).
- Verified with `tests/test_phase4_replay_and_api.py`.
