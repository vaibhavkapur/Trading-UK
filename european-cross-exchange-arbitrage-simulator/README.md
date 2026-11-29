# European Cross-Exchange Arbitrage Simulator

An offline, deterministic discrete-event simulator for fragmented European equities order books (e.g., dual-listed `GB00BP6MXD84` across London `XLON` in GBX pence and Euronext Amsterdam `XAMS` in EUR, and `DE0007164600` across Xetra `XETR` and Cboe Europe `CHIX`). It measures whether apparent cross-venue price discrepancies survive realistic network latency, FIFO queue erosion, venue & clearing fees, cross-venue CSD settlement assumptions, FX half-spreads, adverse selection, and one-leg fill risk.

> **Disclaimer:** This is a reproducible offline engineering prototype running on 100% synthetic fixtures. It does **not** connect to live venues or brokers, requires no credentials or paid market-data subscriptions, and simulated results must **never** be interpreted as expected live trading returns.

## Quick Start

### Prerequisites
- Rust toolchain (`rustc` / `cargo`, edition 2021 — zero external crates, compiles cleanly offline)
- Python 3.9+ (standard library only, zero `pip` installs)

### One-Command Offline Demo
```bash
./scripts/demo.sh
```
Builds the release binary, replays `fixtures/xlon_xams_dual_listing.ndjson`, runs the latency sensitivity sweep (`0 us` to `5000 us`), and generates the Python analytics cost-attribution & breakeven summary in `target/demo_artifacts/`.

### One-Command Test Suite
```bash
./scripts/test.sh
```
Runs all Rust unit tests, integration/replay tests (including failure and recovery cases), and Python analytics unit tests.

### Throughput & Latency Benchmark
```bash
./target/release/eu-arb-sim bench --records 100000 --iterations 5
```

## Architecture

Domain logic (`src/domain/`, `src/engine/`) is strictly separated from external I/O and fixture transports (`src/io/`, `src/main.rs`).

```mermaid
flowchart LR
    subgraph IO["I/O & Fixtures (src/io/)"]
        CFG["configs/default_sim.json"]
        FIX["fixtures/*.ndjson\n+ metadata.json"]
        REP["JSON / Terminal Reports\n& Latency Histograms"]
    end

    subgraph SIM["Deterministic Event Engine (src/engine/simulator.rs)"]
        EQ["Min-Heap EventQueue\n(sim_ts_ns, priority, seq)"]
        CLK["DeterministicClock\n(UTC ns) + PRNG"]
        VBOOK["Authoritative Venue Books\n(XLON, XAMS, XETR, CHIX)"]
        SBOOK["Delayed Strategy Books\n(seq gap -> invalidate -> snapshot)"]
        DET["OpportunityDetector\n(depth walk, FX, fees, staleness)"]
        EXE["Two-Leg Execution Sim\n(latency, queue erosion, adverse sel.)"]
        RISK["RiskManager\n(limits, reconciliation, bounded unwind)"]
    end

    subgraph PY["Python Analytics (scripts/)"]
        ANA["analyze_sweep.py\n(breakeven & attribution)"]
    end

    CFG --> SIM
    FIX --> EQ
    EQ --> VBOOK
    EQ -->|"exchange_ts + md_latency"| SBOOK
    SBOOK --> DET
    DET -->|"Opportunity (net > 0)"| RISK
    RISK -->|"Leg 1 + Leg 2 IOC"| EQ
    EQ -->|"sent_ts + order_latency"| EXE
    VBOOK <--> EXE
    EXE -->|"venue_ts + ack_latency"| RISK
    RISK -->|"One-Leg Residual -> Bounded Unwind"| EQ
    SIM --> REP
    REP --> ANA
```

## Project Layout

```text
european-cross-exchange-arbitrage-simulator/
├── Cargo.toml                  # Zero-dependency Rust crate (offline build)
├── plan.md                     # Implementation plan & acceptance checklist
├── README.md                   # Overview, architecture, measured results
├── src/
│   ├── lib.rs                  # Library entry point
│   ├── main.rs                 # CLI: demo | sweep | bench | gen-fixtures
│   ├── domain/
│   │   ├── money.rs            # Exact Fixed6 (10^-6), Bps, RoundingMode, GBX/GBP & FX
│   │   ├── instrument.rs       # ISIN, ISO 10383 MIC, listings, venue fee schedules
│   │   ├── clock.rs            # Monotonic UTC ns clock, xorshift64* PRNG, CorrelationId
│   │   ├── book.rs             # Independent L2 books, sequence gap invalidation, depth walk
│   │   └── events.rs           # Deterministic min-heap EventQueue & market/order events
│   ├── engine/
│   │   ├── detector.rs         # Headline vs executable net spread, staleness & validity checks
│   │   ├── execution.rs        # Matching engine, latency jitter, queue erosion, adverse selection
│   │   ├── risk.rs             # Limits, reconciliation gate, bounded one-leg unwind, kill switch
│   │   └── simulator.rs        # Discrete-event runner, audit log, latency stats
│   └── io/
│       ├── json.rs             # Zero-dep RFC 8259 JSON parser (exact decimal string preservation)
│       ├── config.rs           # Versioned offline JSON config loader
│       ├── fixtures.rs         # Synthetic European feed generator & NDJSON reader/writer
│       └── reporting.rs        # Terminal tables, ASCII histograms, JSON serialization, sweeps
├── tests/
│   ├── integration_tests.rs    # Replay, gap recovery, negative net spread, leg risk, kill switch
│   └── test_analytics.py       # Python unittest suite for analytics script
├── fixtures/
│   ├── metadata.json           # Provenance, licence, timestamp & price conventions
│   ├── xlon_xams_dual_listing.ndjson
│   └── xetr_chix_fragmented.ndjson
├── configs/
│   └── default_sim.json        # Safe offline defaults (no secrets)
├── docs/
│   ├── architecture.md         # Domain model, arithmetic, timestamp & book state semantics
│   ├── assumptions.md          # Modelling assumptions, fee/FX/tax & queue caveats
│   └── runbook.md              # Commands, failure/recovery walkthrough, troubleshooting
└── scripts/
    ├── demo.sh                 # One-command offline demo + sweep + analytics
    ├── test.sh                 # One-command Rust + Python test suite
    └── analyze_sweep.py        # Latency breakeven & cost attribution analytics
```

## Example Measured Output

Measured on **Apple M5 (10 cores, 16 GB RAM, macOS, `rustc 1.99.0` `--release`)** running `./scripts/demo.sh` on `fixtures/xlon_xams_dual_listing.ndjson` (config `1.0.0-offline-sim`, seed `20261015`):

### 1. Offline Two-Venue Replay (`XLON` GBX vs `XAMS` EUR)
```text
=============================================================================
  EUROPEAN CROSS-EXCHANGE ARBITRAGE SIMULATOR — OFFLINE REPLAY REPORT
=============================================================================
  Fixture          : fixtures/xlon_xams_dual_listing.ndjson
  Config Version   : 1.0.0-offline-sim
  Seed             : 20261015
  Events Processed : 778 (255 feed records) in 1.35 ms (577133 events/sec)
-----------------------------------------------------------------------------
  FEED & DATA INTEGRITY
    Sequence gaps detected         : 1
    Snapshot recoveries            : 1
    Invalid-book rejections        : 36
    Stale-quote rejections         : 6
    Headline(+) -> Net(-) rejected : 20
-----------------------------------------------------------------------------
  EXECUTION & LEG-RISK CONTROLS
    Executable signals detected    : 52
    Two-leg attempts submitted     : 52
    Cleanly hedged (both filled)   : 22
    Both legs unfilled (IOC/cancel): 0
    One-leg fill risk events       : 30
    Bounded unwind recoveries      : 30
    Escalated recoveries           : 0
    Kill switch triggered          : false
    Ending |net inventory| (shares): 0
-----------------------------------------------------------------------------
  PNL & COST ATTRIBUTION (EUR, exact Fixed6 arithmetic)
    Expected Headline Gross PnL    : 464.181000 EUR
    Expected Net PnL (pre-flight)  : 346.649155 EUR
    Realized Net PnL (post-costs)  :  58.819019 EUR
    Venue + Clearing + Settlement  :  78.555890 EUR
    FX Conversion Half-Spread Cost :  52.928437 EUR
    Leg-Risk Unwind Cost           : 108.797640 EUR
    Max Observed Drawdown          :  18.579746 EUR
-----------------------------------------------------------------------------
  ORDER ROUND-TRIP LATENCY (simulated, n=134): min=513us  p50=552us  p95=913us  p99=931us  max=935us
=============================================================================
```
Only **12.7%** of headline gross spread (`58.82 EUR` out of `464.18 EUR`) survives fees, FX conversion spread, queue erosion, adverse selection, and one-leg unwind losses.

### 2. Latency Sensitivity Sweep & Python Analytics
```text
  1-Way(us) | Attempts | Hedged | One-Leg | Unfilled | Exp GrossEUR | Real Net EUR | Unwind EUR
  ----------+----------+--------+---------+----------+--------------+--------------+-----------
          0 |       52 |     27 |      25 |        0 |       464.18 |       335.26 |       0.00
         50 |       52 |     27 |      25 |        0 |       464.18 |       328.19 |       0.00
        150 |       52 |     27 |      25 |        0 |       464.18 |       181.25 |      61.51
        350 |       52 |     22 |      30 |        0 |       464.18 |        55.67 |     112.00
        750 |       52 |     16 |      36 |        0 |       464.18 |       -91.57 |     182.31
       1500 |       46 |      2 |      44 |        0 |       409.19 |      -254.51 |     283.02
       3000 |       28 |      0 |      28 |        0 |       248.62 |      -251.22 |     251.22
       5000 |       28 |      0 |      28 |        0 |       254.82 |       -67.28 |      67.28

  Estimated Breakeven One-Way Latency: ~501.2 us (realized net PnL -> 0 EUR)
```
At `1500 us` and `3000 us`, the drawdown circuit breaker (`max_drawdown_eur = 250.00 EUR`) automatically halts new entries once losses breach the configured threshold.

### 3. Documented Failure & Recovery Scenario
During replay of `fixtures/xlon_xams_dual_listing.ndjson`, two failure classes occur and are logged with correlation IDs:
1. **Feed Sequence Gap & Snapshot Recovery:** At `2026-10-15T09:00:00.180323381Z`, `GB00BP6MXD84@XLON` jumps from `seq 9` to `seq 11` (`BOOK_GAP`), immediately invalidating the `XLON` book and rejecting an artificially cheap ask (`36` invalid-book rejections across scans). At `09:00:00.185240192Z`, a full L2 snapshot at `seq 13` restores book validity (`BOOK_RECOVERY`).
2. **One-Leg Fill Exposure & Bounded Unwind:** At `09:00:00.101385667Z` (`CORR-000004`), the `XLON` buy leg fills `200` shares while the `XAMS` bid fades before order arrival. Once both primary execution reports reconcile, `RiskManager` emits `ONE_LEG_RISK`, computes a slippage-capped IOC unwind (`max_unwind_slippage_bps = 25 bps`, `limit = 2593.001250 GBX`), flattens the 200-share residual back to `0`, and accounts the unwind loss. If retries exhaust (tested in `exhausted_unwind_retries_triggers_kill_switch`), the kill switch trips.

### 4. Throughput & Latency Benchmark
Workload: `100,000` synthetic dual-venue feed records (`307,482` simulated discrete events/run), `5` measured iterations (`+ 1` warmup), Apple M5 / 10 cores / 16 GB RAM / macOS / `rustc 1.99.0 --release`:
- **Median throughput:** `267,399 events/sec` (`1,167.22 ms/run`)
- **Mean throughput:** `267,979 events/sec`
- **Per-event processing latency** (`n = 76,846` sampled events):
  - `min = 0 ns`, `p50 = 291 ns`, `p90 = 708 ns`, `p95 = 6,458 ns`, `p99 = 21,083 ns`, `max = 204,625 ns`, `mean = 1,112.2 ns`

```text
  Per-Event Processing Latency Histogram (n=76846)
    0 - 100 ns | ######################           |   18986 (24.71%)
  100 - 250 ns | ######################           |   19359 (25.19%)
  250 - 500 ns | ################################ |   27057 (35.21%)
  500 - 1000ns | ######                           |    5825 ( 7.58%)
  1.0 - 2.5 us |                                  |     719 ( 0.94%)
  2.5 - 5.0 us |                                  |     643 ( 0.84%)
  5.0 - 10  us | #                                |    1309 ( 1.70%)
      > 10  us | ###                              |    2948 ( 3.84%)
```

## Limitations
- Synthetic L2 feeds only (no L3 order-by-order ITCH/OUCH message queue reconstruction).
- Queue erosion and adverse selection are parametric approximations rather than full multi-agent matching simulations.
- Default config models a recognised market maker exempt from 50 bps UK SDRT (`buy_tax_bps = 0.00`); non-exempt participants should set `buy_tax_bps = "50.00"` on `XLON`.
- Cross-venue CSD realignment (e.g., CREST <-> Euroclear NL) is modeled as a linear bps carry/transfer fee rather than explicit T+1/T+2 borrow and settlement fails.

See [docs/architecture.md](docs/architecture.md), [docs/assumptions.md](docs/assumptions.md), and [docs/runbook.md](docs/runbook.md) for full details.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/european-cross-exchange-arbitrage-simulator.yml)
