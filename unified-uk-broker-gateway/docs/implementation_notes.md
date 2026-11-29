# Implementation Notes by Milestone

## Phase 1: Foundation and Contracts
- Implemented strict `Decimal` contracts in `src/uk_broker_gateway/domain/money.py` (`Money`, `Quantity`, `Price`, `CurrencyCode`, `FxRateTable`) with `float`/`bool` rejection, `GBX -> GBP` minor-unit conversion, and `ROUND_HALF_EVEN` rounding.
- Implemented canonical models and finite-state order lifecycle (`OrderState`, `ALLOWED_ORDER_TRANSITIONS`, `CanonicalOrder`, `Instrument`, `BrokerInstrumentRef`, `Fill`, `Position`, `AccountSnapshot`, `OutboxEntry`, `AuditRecord`, `ReconciliationReport`) in `src/uk_broker_gateway/domain/models.py`, explicitly separating `CASH_EQUITY`, `CFD`, and `FX` product classes.
- Implemented `CapabilityRegistry` in `src/uk_broker_gateway/domain/capabilities.py` detailing asset classes, account types, order types, TIFs, fractional quantities, short selling, guaranteed stops, and native identifier schemes for IBKR, Trading 212, IG, Saxo, and OANDA.
- Implemented live-endpoint safety guardrails in `src/uk_broker_gateway/config.py` blocking live broker ports and URLs across all five brokers.
- Verified with `tests/test_phase1_contracts.py`.

## Phase 2: Core Implementation
- Defined transport-independent `BrokerAdapter` protocol and `FaultType` enum in `src/uk_broker_gateway/ports/broker.py`.
- Implemented five self-contained offline fixture adapters (`IBKRFixtureAdapter`, `Trading212FixtureAdapter`, `IGFixtureAdapter`, `SaxoFixtureAdapter`, `OandaFixtureAdapter`) in `src/uk_broker_gateway/adapters/brokers.py` backed by shared deterministic accounting and fault injection (`fixture_base.py`) and local fixtures (`fixtures/*.json`).
- Added optional sibling engine discovery (`src/uk_broker_gateway/adapters/engine_bridges.py`) and SQLite transactional storage (`src/uk_broker_gateway/adapters/storage.py`).
- Verified with `tests/test_phase2_adapters_contract.py`.

## Phase 3: Reliability and Domain Controls
- Implemented `PreTradeControlEngine` (`pre_trade.py`) enforcing explicit broker routing, credential TTL checks, capability validation, market-data entitlement and staleness checks, tick/lot conformity, price collars, and GBP notional limits.
- Implemented `CircuitBreakerRegistry` (`circuit_breaker.py`) with independent per-broker `CLOSED / OPEN / HALF_OPEN` state machines and strict prohibition of cross-broker failover.
- Implemented `UnifiedBrokerGateway` (`gateway.py`) integrating atomic `(idempotency_ledger, orders, outbox)` persistence, `UNKNOWN` state preservation on ambiguous transport faults, replay deduplication, payload-conflict detection, and secret-redacting audit logging.
- Implemented `PortfolioAggregator` (`portfolio.py`) separating `CASH_EQUITY`, `CFD`, and `FX` exposures in GBP, and `ReconciliationWorker` (`reconciliation.py`) resolving `UNKNOWN` orders, deduplicating fills by `(broker, broker_exec_id)`, and detecting position drift.
- Verified with `tests/test_phase3_reliability_controls.py`.

## Phase 4: Integration, Reporting and Demo
- Implemented OpenAPI 3.1.0 generator (`openapi_spec.py`) with concrete multi-broker order examples.
- Implemented framework-independent `GatewayHTTPRouter`, zero-dependency stdlib HTTP server, optional FastAPI app factory (`http_api.py`), and HTML operations dashboard (`dashboard.py`).
- Implemented CLI (`cli.py`), single-command offline portfolio demo (`scripts/run_demo.py`), test runner (`scripts/run_tests.sh`), CI workflow (`.github/workflows/ci.yml`), Docker / Compose stack, PostgreSQL DDL (`docs/schema.sql`), and fault-injection runbook (`docs/runbook.md`).
- Verified with `tests/test_phase4_api_openapi_demo.py`.
