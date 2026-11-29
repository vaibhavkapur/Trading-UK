# European Cross-Exchange Arbitrage Simulator — Implementation Plan

**Project:** 19/30 · **Repository:** `trading-uk/european-cross-exchange-arbitrage-simulator`  
**Status:** Implemented (offline prototype) · **Default mode:** Offline simulation / read-only / zero external accounts

## 1. Objective

Simulate fragmented European order books and measure whether apparent cross-venue price discrepancies survive latency, fees, FX and leg risk.

**Implemented stack:** Zero-dependency Rust (`rustc 1.99.0`, edition 2021) deterministic discrete-event simulator + Python 3 stdlib analytics (`scripts/analyze_sweep.py`) + built-in throughput & per-event latency benchmark harness (`eu-arb-sim bench`).

**Dependencies:** None; standalone with deterministic synthetic fixtures.

## 2. Scope and architecture

- Instrument mapping by economic identity (`ISIN`) and venue `MIC` (ISO 10383: `XLON`, `XAMS`, `XETR`, `CHIX`); exact `GBX` -> `GBP` -> `EUR` currency conversion with `Fixed6` scaled integers
- Independent venue L2 books (authoritative venue books + delayed strategy books) and deterministic min-heap event queue
- Cross-venue opportunity detector (depth walk, headline vs executable net spread, stale quote/FX rejection) and two-leg execution simulator
- Network latency & jitter, FIFO queue erosion, adverse selection, venue/clearing/settlement fees, reconciliation gate, bounded one-leg unwind recovery, and drawdown/notional kill switches

The implementation runs cleanly offline from local synthetic fixtures (`./scripts/demo.sh` and `./scripts/test.sh`) with strict separation between domain/engine logic (`src/domain/`, `src/engine/`) and I/O/CLI (`src/io/`, `src/main.rs`).

## 3. Implementation milestones

### Phase 1: Foundation and contracts
- [x] Create two synthetic venue feeds, deterministic clock and limit-order-book reconstruction with sequence handling.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Notes:* Implemented `Fixed6` / `Bps` / `FxQuote` (`src/domain/money.rs`), `Isin` / `Mic` / `InstrumentRegistry` (`src/domain/instrument.rs`), `DeterministicClock` / `DeterministicRng` (`src/domain/clock.rs`), `OrderBook` with strict sequence gap invalidation and snapshot recovery (`src/domain/book.rs`), and deterministic `EventQueue` (`src/domain/events.rs`). Verified by 7 Rust unit tests.

### Phase 2: Core implementation
- [x] Calculate executable net spread from depth, venue fees, FX and transfer/settlement assumptions; reject stale quotes.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Notes:* Implemented `OpportunityDetector` (`src/engine/detector.rs`) performing multi-level depth walks, conservative rounding, mid-vs-spread FX conversion, taker/clearing/settlement/tax attribution, stale quote/FX checks, and explicit `PositiveHeadlineNegativeNet` classification.

### Phase 3: Reliability and domain controls
- [x] Simulate independent leg fills, network delay, cancellations, adverse selection and bounded inventory recovery.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Notes:* Implemented `match_order_at_venue` (`src/engine/execution.rs`) with per-venue latency/jitter, queue erosion, and adverse selection, plus `RiskManager` (`src/engine/risk.rs`) enforcing inventory/notional/drawdown limits, pre-retry reconciliation gates, bounded slippage-capped unwind recovery, and kill-switch escalation. Verified by 8 Rust integration & failure-case tests (`tests/integration_tests.rs`).

### Phase 4: Integration, reporting and demo
- [x] Run sensitivity sweeps, benchmark event throughput and publish latency histograms with hardware and workload details.
- [x] Add automated tests and update the implementation notes for this milestone.
  - *Notes:* Added CLI (`demo`, `sweep`, `bench`, `gen-fixtures`), `scripts/demo.sh`, `scripts/test.sh`, Python stdlib analytics (`scripts/analyze_sweep.py` + `tests/test_analytics.py`), GitHub Actions CI (`.github/workflows/ci.yml`), and full docs (`README.md`, `docs/architecture.md`, `docs/assumptions.md`, `docs/runbook.md`). Measured throughput: `267,399 events/sec` median (`p50 = 291 ns`, `p99 = 21,083 ns`) on Apple M5 over 100k feed records (307,482 sim events/run).

## 4. Safety, correctness and operating constraints

- No credentials, API keys, or external network connections exist in code, configs, or logs; safe offline defaults live in `configs/default_sim.json`.
- Data provenance, synthetic licence (`CC0-1.0 / MIT`), as-of UTC timestamp, revision, and conventions are tracked in `fixtures/metadata.json`.
- Exact 10^-6 scaled-integer arithmetic (`Fixed6`) with 128-bit intermediates and explicit rounding rules is used across all pricing, fee, FX, and PnL paths.
- Correlation IDs (`CORR-000001`...) and config versions (`1.0.0-offline-sim`) are recorded in reports and audit logs, with pre-retry reconciliation and staleness checks enforced.

## 5. Test and acceptance criteria

- [x] Sequence gap invalidates a book until snapshot recovery.
- [x] Positive headline spread can become negative net spread after costs.
- [x] One-leg fill triggers bounded risk handling; no guaranteed arbitrage assumption.
- [x] Clean checkout runs the offline demo with no secrets or external account.
- [x] CI runs unit and integration tests; failure cases are included, not just the happy path.
- [x] README includes setup, architecture diagram, limitations, example output and test instructions.

## 6. Portfolio demonstration

Replayed synthetic two-venue dual-listing spread (`XLON` GBX vs `XAMS` EUR for `GB00BP6MXD84`) across increasing one-way latencies (`0 us` -> `5000 us`), showing breakeven around `~501.2 us` and cost erosion from `464.18 EUR` headline gross down to `58.82 EUR` realized net in the baseline profile. All measured outputs, architecture diagram, latency histogram, and failure/recovery audit excerpts are documented in `README.md` and `docs/runbook.md`.

## 7. Reference material

- https://www.iso20022.org/market-identifier-codes
- https://www.fixtrading.org/standards/

Confirm current access and usage rights before using external services. Reference links are starting points, not guarantees of entitlement or regulatory compliance.
