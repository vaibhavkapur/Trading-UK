# Architecture & Design Specifications

## 1. System Architecture

The gateway enforces strict separation between **FIX 4.4 protocol & OMS domain logic** and **external transports / storage engines**.

```mermaid
flowchart LR
    CLI["CLI / Client Caller"] --> GW["OrderExecutionGateway"]
    subgraph Domain["Domain Layer (Transport-Agnostic)"]
        GW --> CTRL["PreTradeControlGate\n(Stale Data, Limits, Collar, Dedupe)"]
        GW --> OMS["OmsStateMachine\n(ClOrdID/OrigClOrdID, ExecID Dedupe)"]
        GW --> SESS["FixSessionEngine\n(Logon, HB, ResendReq, GapFill, PossDup)"]
        SESS --> DICT["FIX 4.4 XML DataDictionary"]
        SESS --> CODEC["FIX 4.4 Wire Codec\n(SOH, BodyLength, CheckSum)"]
    end
    subgraph Persistence["Storage & Observability"]
        STORE["SqliteGatewayStore (ACID WAL)\n(Postgres DDL in configs/)"]
        TRACE["ProtocolTracer (JSONL + Redaction)"]
        METRICS["GatewayMetrics (JSON / Prometheus)"]
    end
    subgraph Transport["Transport Layer"]
        INIT["FixTcpInitiator (TCP / TLS 1.2+)"]
        ACC["FixTcpAcceptor (TCP / TLS 1.2+)"]
    end
    subgraph Counterparty["Mock Counterparty (Local Venue Sim)"]
        SIM["MockCounterparty\n(Fixture Rules + Fault Injection)"]
        CSESS["FixSessionEngine (Acceptor)"]
        CSTORE["SqliteGatewayStore (Venue)"]
    end

    OMS --> STORE
    SESS --> STORE
    SESS --> TRACE
    SESS --> METRICS
    SESS <--> INIT
    INIT <== "FIX 4.4 over TCP / TLS" ==> ACC
    ACC <--> CSESS
    CSESS <--> SIM
    CSESS --> CSTORE
```

## 2. Failure & Recovery Sequence (Crash + Offline Fill)

```mermaid
sequenceDiagram
    participant GW as Initiator Gateway (UK_BUY_OMS)
    participant DB as SQLite Store (WAL)
    participant CP as Mock Counterparty (SIM_LSE_VENUE)

    GW->>CP: NewOrderSingle (35=D, seq=9, ClOrdID=ORD-DEMO-003)
    CP->>GW: ExecutionReport (35=8, seq=13, ExecType=0/New)
    GW->>DB: Persist seq(in=14, out=10) & Order(NEW)
    Note over GW: Abrupt Crash (TCP drop, no Logout)
    Note over CP: Offline Fill (1500 @ 0.72) persisted at seq=14
    Note over GW: Process Restart — reload seq(in=14, out=10) from SQLite
    GW->>CP: Logon (35=A, seq=10, ResetSeqNumFlag omitted)
    CP->>GW: Logon (35=A, seq=15)
    Note over GW: Gap detected: received seq=15 > expected in_seq=14
    GW->>CP: ResendRequest (35=2, BeginSeqNo=14, EndSeqNo=0)
    CP->>GW: ExecutionReport (35=8, seq=14, PossDupFlag=Y, OrigSendingTime=...)
    CP->>GW: SequenceReset-GapFill (35=4, seq=15, GapFillFlag=Y, NewSeqNo=16)
    GW->>DB: Apply Fill (ExecID deduped), advance seq(in=16)
    GW->>CP: OrderCancelRequest (35=F, OrigClOrdID=ORD-DEMO-003)
    CP->>GW: ExecutionReport (35=8, ExecType=4/Canceled, CumQty=1500, LeavesQty=0)
```

## 3. OMS Order Lifecycle State Machine

| Current State (`OrdStatus`) | Incoming Event | Resulting State | Invariants Enforced |
|---|---|---|---|
| `PENDING_NEW (A)` | `ExecType=0 (New)` | `NEW (0)` | Persists venue `OrderID (37)`. |
| `PENDING_NEW (A)` | `ExecType=8 (Rejected)` | `REJECTED (8)` | `LeavesQty=0`, records `Text/OrdRejReason`. |
| `PENDING_NEW (A)` / `NEW (0)` | `ExecType=F (Trade)` (`LeavesQty > 0`) | `PARTIALLY_FILLED (1)` | `CumQty` monotonically increases; exact `Decimal` VWAP `AvgPx`. |
| `NEW (0)` / `PARTIALLY_FILLED (1)` | `OrderCancelRequest (35=F)` | `PENDING_CANCEL (6)` | Links new `ClOrdID` -> root `ClOrdID` in `oms_cl_ord_links`. |
| `PARTIALLY_FILLED (1)` | Late `ExecType=0 (New)` | `PARTIALLY_FILLED (1)` | Out-of-order late `New` never regresses status or resets `CumQty`. |
| `PENDING_CANCEL (6)` | `ExecType=F (Trade)` (`LeavesQty > 0`) | `PENDING_CANCEL (6)` | Updates `CumQty`/`AvgPx`/`LeavesQty` while retaining cancel-pending status. |
| `PENDING_CANCEL (6)` | `ExecType=F (Trade)` (`LeavesQty == 0`) | `FILLED (2)` | Terminal state reached despite pending cancel. |
| `PENDING_CANCEL (6)` | `OrderCancelReject (35=9)` | `NEW (0)` / `PARTIALLY_FILLED (1)` / `FILLED (2)` | Restores active state consistent with local fill accounting; never regresses `FILLED`. |
| `PENDING_CANCEL (6)` / `NEW (0)` / `PARTIALLY_FILLED (1)` | `ExecType=4 (Canceled)` | `CANCELED (4)` | `LeavesQty=0`, preserves `CumQty` and `AvgPx` of prior partial fills. |
| `FILLED (2)` | Late `Canceled` / `Rejected` / Duplicate `ExecID` | `FILLED (2)` | Terminal state immutable; duplicate `ExecID` blocked by SQLite primary key `(session_id, exec_id)`. |

## 4. Precision, Currency, Rounding & Timestamp Semantics

- **Arithmetic**: All prices, quantities, cumulative fills, average prices, and notionals use Python `decimal.Decimal` (zero binary floating-point arithmetic).
- **Rounding**:
  - `AvgPx` and execution/limit prices (`quantize_price`): 6 decimal places using `ROUND_HALF_EVEN` (banker's rounding).
  - Order notional (`quantize_notional`): 2 decimal places using `ROUND_HALF_UP`.
  - Order/fill quantities (`quantize_qty`): fixed-point representation (up to 6 decimal places, trailing fractional zeros stripped, never scientific notation on wire).
- **Currency**: Explicit ISO-4217 3-letter uppercase codes (`GBP`, `EUR`, `USD`). Synthetic UK equity fixtures quote prices in major units (`GBP`, not `GBX` pence) so notional calculations are unambiguous without implicit 100x scaling.
- **Timestamps & Time Zones**: All protocol (`SendingTime (52)`, `TransactTime (60)`, `OrigSendingTime (122)`) and storage timestamps are strictly **UTC**:
  - FIX wire format: `YYYYMMDD-HH:MM:SS.sss` (FIX 4.4 `UTCTimestamp`).
  - SQLite & audit logs: ISO-8601 UTC with millisecond precision.
  - Clock skew tolerance: `SendingTime` validated against `sending_time_tolerance_sec` (default 120s); violations trigger `Reject (35=3, 373=10)` and `Logout (35=5)`.

## 5. Out-of-Scope & Prototype Boundaries

- **Venue Certification is Explicitly Out of Scope**: Real exchange/broker conformance testing (e.g., LSE Millennium Exchange, Turquoise, Chi-X/Cboe Europe, or prime-broker FIX drop-copy certification), custom venue-specific user-defined tags (5000+), repeating-group allocations, and production drop-copy feeds require separate venue specifications and formal conformance runs.
- **Educational Engineering Prototype**: No live market data, funded brokerage connectivity, or regulatory sign-off is included.
- **Storage Engine Note**: While `plan.md` notes Java/QuickFIX/J/PostgreSQL as a suggested stack, this prototype uses zero-dependency Python 3.9+ stdlib with ACID SQLite (WAL mode) by default so any clean checkout runs offline immediately without installing a JVM or external database server. A matching PostgreSQL DDL (`configs/postgres_schema.sql`) and `docker-compose.yml` are provided for containerized Postgres evaluation.
