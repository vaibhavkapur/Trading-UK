# Architecture & Design Assumptions

## System Overview

The engine strictly separates **domain logic** (contract resolution, quote normalization, pre-trade risk, OMS, paper portfolio, execution journal) from **external broker transports** (`BrokerTransport` / `BrokerCallbacks`).

```mermaid
flowchart LR
    CLI["CLI / Replay / Audit Dashboard"] --> ENG["TradingEngine"]
    ENG --> CR["ContractResolver + TTL Cache"]
    ENG --> MD["MarketDataManager + Stale-Quote Gate"]
    ENG --> RISK["PreTradeRiskEngine"]
    ENG --> OMS["OrderManagementSystem"]
    ENG --> PORT["PaperPortfolio + Reconciler"]
    ENG --> JRN["ExecutionJournal (SQLite / PG DDL)"]
    ENG --> SES["SessionStateMachine"]
    ENG --> PACE["PacingController (<=45 msg/s)"]
    ENG --> BR["TwsCallbackBridge"]
    BR <--> SIM["LocalExchangeSimulator (Default)"]
    BR <-. Optional Opt-In .-> TWS["TwsPaperTransport (Paper Ports 7497/4002 Only)"]
```

## Key Design Decisions & Assumptions

1. **Exact Decimal Accounting & UK LSE Pence (`GBX` -> `GBP`) Semantics**
   - All prices, quantities, notional values, cash balances, commissions, and UK Stamp Duty Reserve Tax (`0.5%` on LSE equity buys) use Python `decimal.Decimal` — never binary floats.
   - UK LSE equities are quoted in pence (`GBX`) with `price_multiplier = 0.01` and settle in pounds (`GBP`). `ContractSpec.quote_to_settlement_price` converts quote prices to settlement prices deterministically (`0.000001` precision, `ROUND_HALF_UP`). Monetary cash postings round to `0.01` (`ROUND_HALF_UP`).
2. **UTC Time Semantics & Deterministic Replay**
   - Every timestamp is timezone-aware UTC formatted as ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`).
   - All components accept an injectable `Clock` (`SystemClock` at runtime, `FakeClock` in tests and replay).
3. **Uncertain Submission Reconciliation Before Retry**
   - If connectivity drops after `place_order` is invoked but before broker acknowledgment (`openOrder` / `orderStatus`), the order moves to `SUBMIT_UNCERTAIN`.
   - Any attempt to resubmit the same `intent_id` raises `UncertainSubmissionError`.
   - Upon reconnect, the engine enters `RECONCILING` (blocking new orders), fetches `reqOpenOrders`, `reqExecutions`, `reqPositions`, and `reqAccountSummary`, resolves each `SUBMIT_UNCERTAIN` order against broker truth, and only then transitions to `READY`.
4. **Execution & Commission Deduplication**
   - Executions are deduplicated strictly by broker `exec_id` in both OMS memory and the SQLite `executions` primary key constraint. Re-emitted callbacks during reconnect or replay are safely suppressed and audited.
   - Commissions and taxes are applied once per `exec_id`.
5. **Safety-First External Access**
   - Default mode is `"simulator"` with local fixtures and zero credentials.
   - Live IBKR ports (`7496`, `4001`) are hard-blocked at both configuration validation and transport instantiation time.
   - Optional paper TWS connection requires `mode="tws_paper"`, port `7497` or `4002`, a `DU*` paper account prefix, `IB_ENABLE_PAPER_CONNECTION=true`, and the optional `ibapi` package.
6. **Numerical Tolerances**
   - Local-vs-broker reconciliation compares exact `Decimal` quantities (`tolerance = 0`), average settlement cost within `0.0001` currency units, and cash balances within `0.01` currency units.
