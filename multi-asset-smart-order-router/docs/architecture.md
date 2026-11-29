# Architecture — Multi-Asset Smart Order Router

## 1. Design Principles

1. **Strict Separation of Domain Logic and I/O**:
   - `src/domain/`: Pure, side-effect-free types (`Fixed6`, `Bps`, `FxBook`, `Instrument`, `VenueCapability`, `OrderBook`, `ParentOrder`, `ChildOrder`, `EventQueue`). Zero filesystem or CLI dependencies.
   - `src/engine/`: Deterministic execution and control engines (`CostModel`, `RiskEngine`, `SmartOrderRouter`, `SimulationEngine`, `metrics`).
   - `src/io/` and `src/main.rs`: Zero-dependency JSON config/fixture loading, JSON report serialization, and CLI orchestration (`demo`, `failure-demo`, `bench`).
2. **Exact Arithmetic for Prices, Fees, and FX**:
   - All monetary values, FX rates, and prices use `Fixed6` (10^-6 scaled `i64` with `i128` intermediates).
   - Basis points use `Bps` (integer hundredths of a basis point = parts-per-million `10^-6`).
   - Conservative directional rounding is enforced everywhere: `Ceil` for buy costs/fees/taxes, `Floor` for sell proceeds and lot quantization.
3. **Deterministic Replay and Idempotency**:
   - Discrete-event `EventQueue` orders events strictly by `(timestamp_ns, seq_id)`.
   - Latency jitter uses a seeded `SplitMix64` PRNG (`DeterministicRng`).
   - Duplicate `parent_id` and `exec_id` events are suppressed via `BTreeSet` idempotency guards.
   - Level tie-breaking in the router follows a total order: `(all_in_net_price_rep, one_way_latency_us, venue_id, level_idx)`.

## 2. System Component Flow

```mermaid
flowchart LR
    subgraph Inputs["Offline Fixtures & Config"]
        CFG["configs/default_router.json"]
        VEN["fixtures/venues.json"]
        INS["fixtures/instruments.json"]
        EVT["fixtures/scenario_events.jsonl"]
    end

    subgraph Domain["Domain State"]
        VR["VenueRegistry (Status & Capabilities)"]
        IR["InstrumentRegistry (Tick/Lot/Eligibility)"]
        OB["Normalized L2 OrderBooks (Seq Gap & Snapshot)"]
        FX["FxBook (GBX/GBP/EUR/USD + Staleness)"]
    end

    subgraph Core["Routing & Control Engine"]
        RISK["RiskEngine (Collars, Kill Switch, Health Breakers)"]
        COST["CostModel (FX Spread, Taker/Clearing Fees, Tax, Latency Penalty)"]
        SOR["SmartOrderRouter (Slicer, Reservation Ledger, Reconciliation Gate)"]
        SIM["SimulationEngine (Discrete Event Queue & Venue Matcher)"]
    end

    subgraph Outputs["Reports & Analytics"]
        JSON["out/demo_report.json & failure_report.json"]
        PY["scripts/evaluate_baselines.py"]
        AUD["Audit Log (Correlation ID + Config Version)"]
    end

    CFG --> SIM
    VEN --> VR
    INS --> IR
    EVT --> SIM
    SIM --> OB
    SIM --> FX
    OB --> SOR
    FX --> COST
    VR --> RISK
    IR --> RISK
    RISK --> SOR
    COST --> SOR
    SOR --> SIM
    SIM --> JSON
    SIM --> AUD
    JSON --> PY
```

## 3. Child Order Lifecycle & Reconciliation Gate

```mermaid
stateDiagram-v2
    [*] --> PendingNew
    PendingNew --> Accepted: ExecType::Accepted
    PendingNew --> PartiallyFilled: ExecType::PartialFill
    PendingNew --> Filled: ExecType::Fill
    PendingNew --> Canceled: ExecType::Canceled
    PendingNew --> Rejected: ExecType::Rejected
    PendingNew --> Uncertain: Ack Timeout (Failover Blocked)
    Accepted --> PartiallyFilled: ExecType::PartialFill
    Accepted --> Filled: ExecType::Fill
    Accepted --> Canceled: ExecType::Canceled
    PartiallyFilled --> Filled: ExecType::Fill
    PartiallyFilled --> Canceled: ExecType::Canceled
    Uncertain --> Filled: ReconciliationReport (Full Fill)
    Uncertain --> Canceled: ReconciliationReport (Partial/Zero Fill + Cancel)
    Filled --> [*]
    Canceled --> [*]
    Rejected --> [*]
```

While any child order of a parent is in `Uncertain`, the parent's `reconciliation_blocked` flag is set to `true` and the child's `leaves_qty()` remains reserved in `filled_qty + reserved_qty <= target_qty`. Failover routing is strictly blocked until an authoritative `ReconciliationReport` resolves every uncertain child to a terminal state.
