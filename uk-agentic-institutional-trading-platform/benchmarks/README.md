# Benchmarks

`make benchmark` runs `uk_trading.workflows.benchmark` and writes `reports/benchmark-report.json`.

These are single-machine measurements of a **simulation** on synthetic fixtures. They are not exchange, broker or
network latency, and they are not performance claims. No targets are set until a baseline has been reviewed.

## Method

- `time.perf_counter()` around each call, one process, sequential, default SQLite profile.
- Every benchmark runs a correctness check first; a failed check is reported instead of a timing.
- Two warm-up calls are discarded. p95 is reported from 20 samples, p99 from 100; otherwise omitted with a note.
- The report records machine, OS, Python/Node/Rust versions, Trading-UK revision, seed and scenario id.
- `--quick` runs quarter-size samples (for smoke checks, not for numbers you would quote).

## What Is Measured

| Benchmark | Workload | Baseline / correctness |
|---|---|---|
| Router decision | BUY 1,500 AZN across XLON, CHIX, TRQX (4 bounded Rust runs per decision) | Chosen venue is the cheapest all-in and no worse than always-primary; baseline is an in-process constant |
| Policy gate | One leg through the sibling control engine | All rules pass for a compliant order |
| IBKR paper order | 600 + 900 fill schedule through the sibling simulator | Cumulative quantity equals the order |
| FIX lifecycle | NewOrderSingle + two fills over the in-memory session | — |
| MCP round trip | OANDA MCP read, fresh node process per call | — |
| Risk report | 7 positions, 260-day history, 6 scenarios | Complete report with a VaR figure |
| End to end | 40 sequential tickets: build + policy, then approval to reconciliation | All orders filled and reconciled, one posting per fill, zero held reservations, trial balance zero |
| Ledger replay | Full journal replay and valuation | Snapshot complete |
| Agent orchestration | Golden request, cold then warm | Workflow reaches `AWAITING_APPROVAL`; grounding and abstention rates |

## Not Measured

UI render responsiveness (covered functionally by the browser tests), the PostgreSQL profile, memory use and
concurrent load.
