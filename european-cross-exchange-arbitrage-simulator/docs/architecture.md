# Architecture

## Design Goals
1. **Strict Domain / Transport Separation:** All financial math, book state machines, opportunity detection, execution matching, and risk controls live in `src/domain/` and `src/engine/` with zero filesystem or CLI dependencies. File I/O, JSON parsing, synthetic fixture generation, and report formatting live in `src/io/` and `src/main.rs`.
2. **Bit-Exact Determinism:** Identical config, seed, and fixture inputs always produce identical fills, fees, inventory paths, and PnL across runs. Randomness uses a seeded `xorshift64*` PRNG (`DeterministicRng`) and event ordering uses a deterministic tie-breaker `(sim_ts_ns, priority, insert_seq)`.
3. **Exact Monetary Arithmetic:** All prices, notionals, fees, FX conversions, and PnL use 64-bit scaled integers at `10^-6` precision (`Fixed6`) with 128-bit intermediate products and explicit `RoundingMode` (`Ceil` for costs/fees/buy VWAP, `Floor` for revenues/sell VWAP, `HalfEven` for mid ratios). Floating-point is restricted to non-accounting telemetry (throughput, percentages, latency erosion fraction).

## Timestamp & Clock Semantics
- All timestamps are **UTC nanoseconds since Unix epoch (`u64`)**.
- `exchange_ts_ns`: Timestamp when the venue matching engine published a market-data event.
- `recv_ts_ns`: Timestamp when the strategy host received the event (`exchange_ts_ns + md_one_way_ns + jitter`).
- `sim_ts_ns`: Monotonic simulation clock (`DeterministicClock`), which rejects any backward time jump.

## Dual-Book Reality Model
To faithfully model latency and race conditions without lookahead bias, the simulator maintains **two independent sets of L2 books** per `(ISIN, MIC)`:
1. **Authoritative Venue Books (`venue_books`)**: Updated at `exchange_ts_ns` (`PRIO_VENUE_BOOK`). Incoming orders execute against these live books at `sent_ts_ns + order_latency_ns`.
2. **Delayed Strategy Books (`strategy_books`)**: Updated at `exchange_ts_ns + md_latency_ns` (`PRIO_STRATEGY_MD`). Opportunity detection and unwind limit selection read exclusively from `strategy_books`.

## Order Book Sequence State Machine

```mermaid
stateDiagram-v2
    [*] --> Uninitialized
    Uninitialized --> Valid: Snapshot(seq)
    Uninitialized --> Uninitialized: Delta (dropped)
    Valid --> Valid: Delta(seq == last_seq + 1)
    Valid --> Valid: Duplicate/Old(seq <= last_seq, ignored)
    Valid --> Invalidated: Delta(seq > last_seq + 1) [Sequence Gap]
    Invalidated --> Invalidated: Delta (dropped)
    Invalidated --> Valid: Snapshot(seq) [Recovery]
```

Any sequence gap immediately invalidates the affected `(ISIN, MIC)` book. All opportunity evaluations referencing an invalidated book are rejected (`DetectionRejection::BookInvalid`) until a full L2 snapshot restores state.

## Correlation ID & Audit Trail
Every arbitrage submission receives a monotonic `CorrelationId` (`CORR-000001`, ...), linking:
- Pre-trade signal valuation (`ARB_SUBMIT`)
- Primary Buy and Primary Sell order requests and execution reports (`EXEC_REPORT`)
- One-leg exposure detection (`ONE_LEG_RISK`)
- Bounded unwind submissions and retries (`UNWIND_SUBMIT`, `UNWIND_RETRY`)
- Escalation / kill-switch events (`RECOVERY_ESCALATED`)

## Pre-Retry Reconciliation Gate
`RiskManager` tracks in-flight status for every leg (`buy_done`, `sell_done`, `unwind_in_flight`). New entries for an ISIN and unwind retries for a `CorrelationId` are strictly blocked until all outstanding in-flight orders have returned definitive execution reports.
