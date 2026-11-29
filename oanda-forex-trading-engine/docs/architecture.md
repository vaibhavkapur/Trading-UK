# Architecture & Domain Assumptions

## 1. Layered Design

The engine strictly separates FX domain logic from external OANDA v20 transports:

```mermaid
flowchart LR
    CLI[CLI / Optional FastAPI] --> ENG[OandaTradingEngine]
    ENG --> RISK[PreTradeRiskEngine]
    ENG --> STRM[StreamCoordinator]
    ENG --> LEDG[PortfolioLedger]
    ENG --> AUD[AuditStore JSONL/SQLite/PG DDL]
    LEDG --> CAT[InstrumentCatalog]
    LEDG --> FX[FXConverter]
    ENG --> TR{OandaTransport}
    TR -->|Default Offline| FIX[FixtureTransport]
    TR -->|Optional Practice Only| HTTP[V20PracticeHttpTransport]
```

## 2. Transport Protocol (v20 REST + HTTP NDJSON Streams)

- OANDA v20 uses **REST** (`https://api-fxpractice.oanda.com`) and **HTTP chunked newline-delimited JSON streams** (`https://stream-fxpractice.oanda.com`), **not WebSockets**.
- `validate_practice_url` and `EngineConfig.__post_init__` enforce a practice-only allowlist and explicitly raise `LiveEndpointForbiddenError` if `api-fxtrade.oanda.com`, `stream-fxtrade.oanda.com`, or `environment="live"` is ever supplied.
- `FixtureTransport` is the default offline transport backed by deterministic fixtures in `fixtures/`.

## 3. Exact Arithmetic, Quote Conventions & Timestamps

- **Numeric precision:** All money, units, prices, margin rates, and financing rates use `decimal.Decimal` (`to_decimal` explicitly rejects `float`). Monetary values in home currency (`GBP`) are quantized to 4 decimal places (`0.0001`) using `ROUND_HALF_EVEN`. Prices are quantized to `instrument.display_precision`.
- **Signed units:** Positive units (`> 0`) represent `BUY` / long positions; negative units (`< 0`) represent `SELL` / short positions; `0` is rejected.
- **Pip math:** `pip_size = 10 ** pipLocation` (`0.0001` for `GBP_USD` / `EUR_GBP` / `EUR_USD`; `0.01` for `USD_JPY` / `GBP_JPY`).
- **Quote & conversion conventions:**
  - `BASE_QUOTE` means `1 BASE = R QUOTE`.
  - Long positions mark-to-market at `bid`; short positions mark-to-market at `ask`.
  - Positive quote P&L converts to home currency at the conservative receiving-home side (`bid` on `QUOTE_HOME`, `1 / ask` on `HOME_QUOTE`); negative quote P&L uses the paying-home side (`ask` / `1 / bid`). Fill P&L on a pair connecting quote and home uses the exact fill price.
  - Cross-currency valuation (e.g., `JPY -> GBP` when `GBP_JPY` is absent) triangulates explicitly via `USD` / `EUR` and records the conversion path.
- **Timestamps:** All timestamps are parsed from RFC3339/nanosecond strings into timezone-aware UTC `datetime` objects.

## 4. Stream Reconciliation & Reliability Controls

1. **Idempotent transaction cursor:** `PortfolioLedger` stores all processed `transaction_id` values in `_seen_transaction_ids`. Duplicate transaction deliveries are ignored and logged as `DUPLICATE_IGNORED`.
2. **Disconnect & heartbeat gating:** Any HTTP stream disconnect, heartbeat timeout (`> heartbeat_timeout_seconds`), or transaction ID gap detected in a heartbeat sets `needs_reconciliation = True` and immediately rejects new orders (`STREAM_RECONCILIATION_REQUIRED` / `STALE_HEARTBEAT`).
3. **Recovery protocol:**
   - Fetch missed transactions via `GET /v3/accounts/{accountID}/transactions/sinceid?id=<lastTransactionID>`.
   - Apply missed transactions idempotently in numeric ID order.
   - Fetch fresh `GET /v3/accounts/{accountID}` snapshot and verify balance reconciliation within tolerance. If a discrepancy exists, orders remain blocked.
   - Require a fresh tradeable quote received **at or after** `reconciled_at` (and within `max_quote_age_seconds`) before re-enabling order execution.
4. **Ambiguous retry protection:** Before sending an order carrying a `client_order_id`, the engine checks local fills and synchronizes via `sinceid`; if already filled, it returns `OrderStatus.ALREADY_FILLED` instead of risking a duplicate fill.

## 5. Netting vs Hedging & Financing

- **Netting (`AccountMode.NETTING`):** Opposite-side fills reduce or close existing open trades FIFO, realizing P&L, and flip excess units into a new opposite-side position.
- **Hedging (`AccountMode.HEDGING`):** Opposite-side fills coexist as independent `Trade` records; margin is conservatively calculated on gross open notional (`long + |short|`), and trades can be closed individually via `close_trade_id`.
- **Financing:** Daily rollover financing uses `notional_home * annual_rate * days_charged / day_count_basis` (`365` by default), respecting OANDA's `financingDaysOfWeek` schedule (including 3x Wednesday rollover and 0x weekend).
