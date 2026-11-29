# Implementation Notes by Milestone

## Phase 1: Foundation and Contracts
- Implemented exact-decimal domain models (`src/ib_engine/models.py`), deterministic UTC clock (`src/ib_engine/clock.py`), and JSON + env config loader with live-port blocking (`src/ib_engine/config.py`).
- Implemented `ContractResolver` (`src/ib_engine/contracts.py`) with TTL caching, dual-listing ambiguity detection (`AmbiguousContractError`), trading permission checks, and tick-increment validation (`is_valid_tick`).
- Implemented `QuoteNormalizer` and `MarketDataManager` (`src/ib_engine/market_data.py`) supporting `GBX` -> `GBP` conversion, crossed-book rejection, subscription line caps, and the stale-quote gate.
- Implemented `SessionStateMachine` (`src/ib_engine/session.py`) with strict transition guards, connection generation tracking, and monotonic `nextValidId` allocation.
- Verified in `tests/test_phase1_foundation.py`.

## Phase 2: Core Implementation
- Defined transport/callback contracts (`src/ib_engine/broker.py`) and implemented `TwsCallbackBridge` (`src/ib_engine/bridge.py`) classifying standard IBKR TWS error codes (`2104`, `1100`, `1102`, `100`, `201`, `202`, `103`).
- Implemented `PacingController` (`src/ib_engine/pacing.py`) enforcing `<= 45 msg/sec` token-bucket limits and cooldown backoff on IBKR pacing violation error `100`.
- Implemented `LocalExchangeSimulator` (`src/ib_engine/simulator.py`) supporting LSE limit/market orders, partial fills, cancellations, commission + UK 0.5% stamp duty calculation, duplicate execution redelivery, and deterministic fault injection (`DROP_AFTER_ACCEPT`, `DROP_BEFORE_ACCEPT`, `PACING_VIOLATION`, `REJECT`).
- Implemented optional paper-only `TwsPaperTransport` (`src/ib_engine/tws_adapter.py`) with hard blocks on live ports (`7496`, `4001`).
- Implemented exponential-backoff reconnect and post-reconnect snapshot reconciliation in `TradingEngine.reconnect` (`src/ib_engine/engine.py`).
- Verified in `tests/test_phase2_bridge_pacing_reconnect.py`.

## Phase 3: Reliability and Domain Controls
- Implemented `PreTradeRiskEngine` (`src/ib_engine/risk.py`) validating kill switch, session readiness, contract permissions/entitlements, stale-quote gate, quantity/min-size/lot-size, tick increment, price collar, single-order notional, gross position notional, open-order count, available cash (including fees & stamp duty), and short-selling guards.
- Implemented `OrderManagementSystem` (`src/ib_engine/oms.py`) with intent idempotency, `SUBMIT_UNCERTAIN` blocking & post-reconnect resolution, partial-fill + cancel remainder accounting, and `exec_id` execution/commission deduplication.
- Implemented append-only SQLite `ExecutionJournal` (`src/ib_engine/journal.py`) persisting correlation IDs, `config_version`, risk decisions, orders, executions, and reconciliation reports (with equivalent PostgreSQL DDL in `docs/schema.sql`).
- Verified in `tests/test_phase3_oms_risk_controls.py`.

## Phase 4: Integration, Reporting and Demo
- Implemented `PaperPortfolio` (`src/ib_engine/portfolio.py`) tracking multi-currency cash, weighted-average cost, realized/unrealized PnL, fees/taxes, and local-vs-broker discrepancy reporting.
- Implemented deterministic JSONL `ReplayRunner` (`src/ib_engine/replay.py`) and fixture tape `fixtures/replay_lse_session.jsonl`.
- Implemented zero-dependency HTTP Audit Dashboard + JSON API (`src/ib_engine/dashboard.py`) with optional FastAPI wrapper, CLI (`src/ib_engine/cli.py`), Docker setup, and GitHub Actions CI.
- Verified in `tests/test_phase4_portfolio_replay_dashboard.py`.
