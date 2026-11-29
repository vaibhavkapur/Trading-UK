# Multi-Asset Smart Order Router — Implementation Plan

**Project:** 29/30 · **Repository:** `trading-uk/multi-asset-smart-order-router`  
**Status:** Implemented (offline prototype) · **Default mode:** Offline simulation / read-only / zero external accounts

## 1. Objective

Build a simulation-only institutional router selecting eligible venues and splitting parent orders based on depth, price, fees, latency and constraints.

**Implemented stack:** Zero-dependency Rust (`rustc 1.99.0`, edition 2021) deterministic discrete-event router & simulator + Python 3 stdlib baseline evaluation harness (`scripts/evaluate_baselines.py`) + built-in throughput & per-decision latency benchmark (`masor-cli bench`).

**Dependencies:** None; standalone with deterministic synthetic multi-asset fixtures.

## 2. Scope and architecture

- Venue capability registry (9 venues across UK Equities, EU Equities, FX Spot, and UK Gilts) and normalized synthetic L2 books with strict sequence gap invalidation and snapshot recovery
- Exact `Fixed6` / `Bps` cost model with taker/clearing fees, fixed ticket fees, stamp duty, conservative `GBX`/`GBP`/`EUR`/`USD` FX conversion, latency penalty, and asset-specific tick/lot/order-type/short-sell constraints
- Parent/child routing state machine, strict quantity reservation ledger (`filled + reserved <= target`), idempotent event replay, and reconciliation-gated failover (`Uncertain` state)
- Pre-trade risk controls (notional limits, price collars, stale book/FX gates, kill switch), venue health circuit breakers, baseline comparison (`SMART_NET_PRICE` vs `NAIVE_BEST_PRICE` vs `SINGLE_PRIMARY_VENUE`), and replay benchmark

The implementation runs offline from local fixtures (`./scripts/demo.sh` and `./scripts/test.sh`) with domain logic (`src/domain/`, `src/engine/`) strictly separated from I/O and CLI (`src/io/`, `src/main.rs`).

## 3. Implementation milestones

### Phase 1: Foundation and contracts
- [x] Define synthetic venue books, asset-specific tick/lot sizes and eligibility rules; implement snapshot and gap recovery.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Notes:* Implemented `Fixed6` / `Bps` / `Currency` / `FxBook` (`src/domain/money.rs`), `Instrument` / `InstrumentRegistry` with tick alignment and lot floor (`src/domain/instrument.rs`), `VenueCapability` / `VenueRegistry` (`src/domain/venue.rs`), `OrderBook` with strict sequence gap invalidation and snapshot recovery (`src/domain/book.rs`), and deterministic `EventQueue` (`src/domain/events.rs`). Verified by unit tests.

### Phase 2: Core implementation
- [x] Build a deterministic best-net-price router and depth-aware slicing, including fees and currency conversion.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Notes:* Implemented `CostModel` (`src/engine/cost.rs`) evaluating all-in net prices with conservative FX spread, taker/clearing/tax fees, amortized fixed ticket fees, and latency penalty (`0.25 bps/ms`), plus `SmartOrderRouter` (`src/engine/router.rs`) with deterministic total tie-breaking and depth-aware multi-venue slicing.

### Phase 3: Reliability and domain controls
- [x] Add child order state, partial fills, cancellation and pending quantity tracking; disable failover until uncertain orders reconcile.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Notes:* Implemented `ParentOrderLedger` with runtime `filled + reserved <= target` assertions, `ChildOrderState::Uncertain` on ack timeout, `RiskEngine` pre-trade collars / kill switch / venue health circuit breakers (`src/engine/risk.rs`), and reconciliation-gated failover (`on_ack_timeout` -> `on_reconciliation`). Verified by integration and failure-case tests (`tests/integration_tests.rs`).

### Phase 4: Integration, reporting and demo
- [x] Compare routing against single-venue and naive price baselines; document fill-model assumptions and latency/throughput measurements.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Notes:* Added `SimulationEngine` & `run_baseline_comparison` (`src/engine/simulator.rs`), CLI (`demo`, `failure-demo`, `bench`), offline scripts (`scripts/demo.sh`, `scripts/test.sh`), Python evaluation harness (`scripts/evaluate_baselines.py` + `tests/test_evaluation.py`), CI (`.github/workflows/ci.yml`), and docs (`README.md`, `docs/architecture.md`, `docs/assumptions.md`, `docs/runbook.md`). Measured on Apple M5 (`Darwin arm64`): `1,317,683 sim events/sec` median (`136,644 parent orders/sec`, routing decision `p50 = 1,958 ns`, `p99 = 3,625 ns`).

## 4. Safety, correctness and operating constraints

- Zero credentials, secrets, or live endpoints exist in code, configs, or logs; safe offline defaults live in `configs/default_router.json`.
- Synthetic data provenance, UTC nanosecond timestamp semantics, currency conventions, and rounding rules are documented in `fixtures/metadata.json` and `docs/assumptions.md`.
- Exact `Fixed6` (`10^-6`) scaled-integer arithmetic with `i128` intermediates and explicit conservative rounding (`Ceil`/`Floor`) is used across pricing, FX, and fee paths; statistical IS metrics use documented `1e-4` tolerances.
- Inputs, `config_version` (`1.0.0-offline-sim`), and outcomes are recorded with correlation IDs (`CORR-000001`...) and pre-retry reconciliation / staleness checks are enforced.

## 5. Test and acceptance criteria

- [x] Sum of outstanding and filled child quantities never exceeds parent quantity.
- [x] Stale or halted venue cannot receive new child orders.
- [x] Identical event replay yields same routing decision and no duplicate orders.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Routed four synthetic multi-asset parent orders (`AZN.L` UK equity across `XLON`/`CHIX`/`TRQX`, `SAP.DE` EU equity across `XETR`/`CHIX`/`TRQX` reported in `GBP`, `EUR/GBP` FX spot across `EBSX`/`LMAX`/`CURX`, and `UKT-4.25-2034` UK gilt across `XLON`/`TRWB`/`BTEC`). `SMART_NET_PRICE` achieved **100.00% fill** and **+3.41 bps** avg IS, outperforming `NAIVE_BEST_PRICE` (**40.25% fill**, **+9.86 bps** IS, **+6.45 bps** improvement) and `SINGLE_PRIMARY_VENUE` (**100.00% fill**, **+9.47 bps** IS, **+6.06 bps** improvement and **21.4%** lower fees). Measured outputs, architecture diagram, latency percentiles, and the failure/recovery audit trail (`P-FAIL-001`) are documented in `README.md` and `docs/runbook.md`.

## 7. Reference material

- https://www.fixtrading.org/standards/
- https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
