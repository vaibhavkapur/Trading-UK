# Multi-Asset Smart Order Router

An offline, deterministic institutional smart order router (SOR) prototype written in **zero-dependency Rust** (`edition = 2021`) with a **Python 3 stdlib** baseline evaluation harness. It selects eligible venues and slices parent orders across fragmented multi-asset L2 order books based on depth, all-in net price (taker/clearing fees, fixed ticket fees, stamp duty, conservative FX bid/ask conversion), latency penalty, order constraints, and venue health.

> **Disclaimer:** Educational institutional engineering prototype running strictly on local synthetic fixtures (`offline_simulation`). It does **not** connect to live venues, hold credentials, or constitute a production trading system or regulatory compliance attestation.

## Architecture

```mermaid
flowchart LR
    FIX["Synthetic Fixtures & Config<br/>(venues, instruments, L2 snapshots/deltas, FX)"] --> SIM["Discrete-Event Simulator<br/>(Deterministic Min-Heap Clock)"]
    SIM --> BOOKS["Normalized L2 Books<br/>(Seq Gap Detection + Snapshot Recovery)"]
    SIM --> FXB["FxBook<br/>(GBX/GBP/EUR/USD + Staleness Gate)"]
    BOOKS --> RISK["Risk & Health Controls<br/>(Collars, Kill Switch, Halted/Stale Filter, Circuit Breakers)"]
    FXB --> COST["Exact Fixed6 Cost Model<br/>(Conservative FX, Fees, Tax, Latency Penalty)"]
    RISK --> SOR["SmartOrderRouter<br/>(Depth Slicer, Reservation Ledger, Reconciliation Gate)"]
    COST --> SOR
    SOR --> SIM
    SIM --> REP["Structured JSON Reports + Audit Trail<br/>(Correlation IDs & Config Version)"]
    REP --> PY["Python Evaluation Harness<br/>(Invariant & Baseline Verification)"]
```

Detailed design notes: [architecture.md](docs/architecture.md), [assumptions.md](docs/assumptions.md), [runbook.md](docs/runbook.md).

## Key Capabilities

- **Multi-Asset Venue Registry & Constraints**: 9 venues across 4 asset classes — UK Equities (`AZN.L` on `XLON`, `CHIX`, `TRQX` in `GBX` -> `GBP`), EU Equities (`SAP.DE` on `XETR`, `CHIX`, `TRQX` in `EUR` -> `GBP`), FX Spot (`EUR/GBP` on `EBSX`, `LMAX`, `CURX`), and UK Gilts (`UKT-4.25-2034` on `XLON`, `TRWB`, `BTEC`) — enforcing asset-specific tick sizes, lot sizes, min order sizes/notionals, supported order types (`LIMIT`, `IOC`, `FOK`), and short-sell permissions.
- **Exact Scaled-Integer Economics (`Fixed6` & `Bps`)**: 10^-6 scaled `i64` arithmetic with `i128` intermediates and directional conservative rounding (`Ceil` for buy costs/fees, `Floor` for sell proceeds and lot quantization).
- **L2 Book Reconstruction & Gap Recovery**: Strict sequence tracking invalidates a book on any gap (`Desynced`) until an authoritative snapshot restores `Synced`.
- **Child Order State Machine & Reconciliation Gate**: Tracks `PendingNew`, `Accepted`, `PartiallyFilled`, `Filled`, `PendingCancel`, `Canceled`, `Rejected`, `Expired`, and `Uncertain`. Enforces `sum(filled + outstanding/uncertain) <= parent.target_qty` at every state transition and **disables failover until uncertain orders reconcile**.
- **Deterministic Replay & Idempotency**: Identical event streams yield identical routing decisions, fills, fees, and audit records; duplicate parent/execution events are suppressed.

## Quick Start (Offline, Clean Checkout)

**Prerequisites:** Rust toolchain (`rustc` / `cargo`) and Python 3 (stdlib only — zero external crates or pip packages).

```bash
# 1. Run full unit, integration, replay, failure-case, and Python evaluation tests
./scripts/test.sh

# 2. Run offline portfolio demo (4 multi-asset parent orders across 3 strategies + failure/recovery scenario)
./scripts/demo.sh

# 3. Run throughput & per-decision latency benchmark
./target/release/masor-cli bench --orders 5000 --iterations 5
```

## Example Output (Measured Offline Portfolio Demo)

Running `./scripts/demo.sh` replays the exact same synthetic event stream (`fixtures/scenario_events.jsonl`, config `1.0.0-offline-sim`) across three routing modes:

```text
1) Per-Parent Smart Order Router (SMART_NET_PRICE) Execution Breakdown:
ParentID     Instrument     Side     Target    Filled   Fill%  AvgNet(Rep)  Fees(Rep)    IS(bps)
------------------------------------------------------------------------------------------------
P-EU-002     SAP.DE         BUY        5000      5000  100.0%     192.4222    45.0269      +5.56
   └─ Venue split [GBP]: CHIX:2000 (14.87 fee) | TRQX:1000 (6.55 fee) | XETR:2000 (23.61 fee)
P-FI-004     UKT-4.25-2034  BUY        2000      2000  100.0%      98.4578     7.6080      +2.82
   └─ Venue split [GBP]: BTEC:1200 (2.65 fee) | TRWB:400 (2.29 fee) | XLON:400 (2.67 fee)
P-FX-003     EUR/GBP        SELL     500000    500000  100.0%       0.8550     7.9518      +1.53
   └─ Venue split [GBP]: CURX:50000 (1.20 fee) | EBSX:200000 (3.76 fee) | LMAX:250000 (2.99 fee)
P-UK-001     AZN.L          BUY       10000     10000  100.0%     115.0077    51.6092      +2.41
   └─ Venue split [GBP]: CHIX:4500 (19.91 fee) | TRQX:1500 (5.89 fee) | XLON:4000 (25.80 fee)

2) Strategy Comparison (Identical Event Replay across All 3 Modes):
Strategy                TargetQty  FilledQty    Fill%    TotalFees     AvgIS(bps)
----------------------------------------------------------------------------------
SMART_NET_PRICE            517000     517000  100.00%     112.1960          +3.41
NAIVE_BEST_PRICE           517000     208100   40.25%      41.8300          +9.86
SINGLE_PRIMARY_VENUE       517000     517000  100.00%     142.8115          +9.47
```

- On the flagship 3-venue UK equity order (`P-UK-001`, Buy 10,000 `AZN.L` in `GBP`), `SMART_NET_PRICE` achieves **100.00% fill** at `115.00766 GBP` (`+2.41 bps` IS, `51.61 GBP` fees) vs `NAIVE_BEST_PRICE` (**45.00% fill** at `115.10051 GBP`, `+10.48 bps` IS) and `SINGLE_PRIMARY_VENUE` (**100.00% fill** at `115.08838 GBP`, `+9.43 bps` IS, `63.80 GBP` fees).
- Across all four multi-asset orders, `SMART_NET_PRICE` improves weighted average implementation shortfall by **+6.45 bps vs Naive Best Price** (while raising fill rate by **+59.75 percentage points**) and **+6.06 bps vs Single Primary Venue** (while reducing total fees by **21.4%**).

### Failure & Recovery Scenario (`failure-demo`)

In `P-FAIL-001` (Buy 7,000 `AZN.L`):
1. `TRQX` suffers a feed sequence gap (`seq 5` vs expected `2`) and is excluded from Wave 1 (`XLON:3000`, `CHIX:4000`).
2. `XLON` fills `3000 @ 11502 GBX`, then halts at `+12 ms`.
3. `CHIX` drops its ack and times out at `+28 ms`, entering `UNCERTAIN` and tripping its circuit breaker. **Failover is disabled** even though `TRQX` recovered via snapshot at `+10 ms`.
4. At `+58 ms`, authoritative drop-copy reconciliation confirms `2000/4000` filled on `CHIX` and `2000` canceled. Failover unblocks and Wave 2 routes **only the exact residual `2000`** to recovered `TRQX`, completing `7000/7000` (`100.00%`) with zero over-fill.

## Measured Throughput & Latency

Measured on **Apple M5 (`Darwin arm64`)**, `rustc 1.99.0`, `--release` (`lto = "thin"`, `codegen-units = 1`):

- **Workload**: `5,000` parent orders across 3 UK equity venues (`48,216` simulation events/run, 5 iterations).
- **Median throughput**: **`1,317,683` sim events/sec** | **`136,644` parent orders/sec**.
- **Per-parent routing decision latency** (`5,000` samples, 3-venue L2 depth walk + FX + fees + risk checks):

| Metric | Measured Latency |
| :--- | ---: |
| min | `1,792 ns` |
| p50 | `1,958 ns` |
| p95 | `2,916 ns` |
| p99 | `3,625 ns` |
| p99.9 | `12,125 ns` |
| max | `38,208 ns` |
| mean | `2,116.3 ns` |

## Project Layout

```text
multi-asset-smart-order-router/
├── Cargo.toml
├── README.md
├── plan.md
├── configs/
│   └── default_router.json
├── fixtures/
│   ├── metadata.json
│   ├── venues.json
│   ├── instruments.json
│   └── scenario_events.jsonl
├── src/
│   ├── lib.rs
│   ├── main.rs
│   ├── domain/      # money (Fixed6/Bps/FX), instrument, venue, book, order, events
│   ├── engine/      # cost, risk, router, simulator, metrics
│   └── io/          # zero-dep JSON parser/writer & fixture loaders
├── tests/
│   ├── integration_tests.rs
│   └── test_evaluation.py
├── scripts/
│   ├── demo.sh
│   ├── test.sh
│   └── evaluate_baselines.py
└── docs/
    ├── architecture.md
    ├── assumptions.md
    └── runbook.md
```

## Limitations

- Aggressive lit-book sweeping only (`IOC`/`FOK`/`LIMIT` immediate match + cancel remainder); does not model resting passive queue priority, hidden/iceberg liquidity, or dark midpoint pegs.
- Synthetic offline fixtures only; no live FIX/OUCH/BOE connectivity, market-data multicast parsers, or production regulatory validation.

## Documentation

- [Architecture](docs/architecture.md)
- [Operational Runbook](docs/runbook.md)
- [Assumptions & Scope](docs/assumptions.md)
- [Implementation Plan](plan.md)
- [CI Workflow](../.github/workflows/multi-asset-smart-order-router.yml)
