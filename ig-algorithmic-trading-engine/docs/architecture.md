# IG Algorithmic Trading Engine — Architecture & Assumptions

## 1. Design Goals

This prototype demonstrates an offline-first, demo-only algorithmic execution service for IG derivatives (CFDs and spread bets). Domain logic is strictly separated from external HTTP/Lightstreamer transports so a clean checkout runs deterministically from local fixtures with zero credentials or external brokerage accounts.

## 2. Module Boundaries

| Module | Responsibility |
| --- | --- |
| `ig_engine.config` | Loads versioned JSON configuration, enforces `DemoAllowlist`, and loads optional environment-only `DemoCredentials` with automatic redaction. |
| `ig_engine.auth` | `SessionTokenManager` supporting IG REST OAuth v3 (`Authorization: Bearer ...`) and v2 (`CST` + `X-SECURITY-TOKEN`) sessions, proactive refresh before TTL skew, and header redaction. |
| `ig_engine.catalogue` | `InstrumentCatalogue` for EPIC metadata, `MarketStatus`, `DealingRules`, and real-time quote snapshots updated from streaming ticks. |
| `ig_engine.streaming` | `MockLightstreamerClient` and TLCP update parser (`MARKET:{epic}`, `ACCOUNT:{id}`, `TRADE:{id}`), connection state machine, exponential-backoff reconnect, and quote staleness/tradeability checks. |
| `ig_engine.exposure` | Exact-decimal `ExposureCalculator` for CFD and spread-bet notional exposure, required margin, stop-loss risk, FX conversion to account currency (`GBP`), and realized P&L. |
| `ig_engine.risk` | `RiskGuard` enforcing stream health, market status, size bounds/increments, stop/limit directionality and distances (`POINTS` or `PERCENTAGE`), per-order/per-instrument/total exposure caps, stop risk limits, and margin utilization. |
| `ig_engine.broker` | `BrokerTransport` port and `MockIGBroker` implementing IG's two-step `dealReference` submission and `/confirms/{dealReference}` confirmation protocol with scripted fault injection. |
| `ig_engine.execution` | `ExecutionService` coordinating risk evaluation, broker submission, streaming/polling confirmation, ambiguous timeout reconciliation, local position lifecycle, and structured audit events. |
| `ig_engine.store` | `ExecutionStore` backed by SQLite using PostgreSQL-compatible DDL (`configs/schema.sql`), storing sessions, intents, confirmations, positions, and correlation-ID audit events. |
| `ig_engine.strategy` | Deterministic `SMACrossoverStrategy` with exact `Decimal` arithmetic and documented numerical tolerance (`1e-8`). |
| `ig_engine.replay` | `run_portfolio_demo` deterministic tick replay simulator and multi-scenario failure/recovery suite. |
| `ig_engine.api` | Transport-decoupled `EngineAPIController` and optional FastAPI app factory (`create_fastapi_app`). |

## 3. Numeric, Currency, and Timestamp Semantics

- **Money & quantities:** All prices, contract sizes, pip values, FX rates, notional exposures, margins, and P&L use Python `decimal.Decimal` — never binary floats.
- **Rounding:** Monetary values are quantized to 2 decimal places (`0.01`) with `ROUND_HALF_UP`. Price levels and percentage-derived stop distances are quantized to 4 decimal places (`0.0001`).
- **Statistical tolerance:** SMA crossover comparisons use an explicit tolerance of `1e-8` (`Decimal("0.00000001")`) to avoid noisy flips on equal moving averages.
- **Time zones:** Every timestamp is stored and serialized in UTC ISO-8601 format (`YYYY-MM-DDTHH:MM:SSZ`). All staleness and token expiry checks operate exclusively on timezone-aware UTC `datetime` values.

## 4. CFD and Spread-Bet Exposure Formulas

Following IG's quote convention, each instrument defines:
- `reference_price`: IG quote price in points/pips (e.g., `12750.0` for GBP/USD with `scaling_factor = 10000`, or `8250.0` for FTSE 100 with `scaling_factor = 1`).
- `value_of_one_pip`: monetary value per 1 quote point per 1 unit of size in `currency_code` (e.g., `$1.00` for GBP/USD Mini CFD, `£10.00` for FTSE 100 Cash CFD, `£1.00` for Daily Funded Spread Bets where `size` is stake in `£/point`).
- `fx_rate`: deterministic conversion rate from `currency_code` to account currency (`GBP`).

Formulas:
1. `notional_quote_ccy = quantize_money(size * value_of_one_pip * reference_price)`
2. `notional_account_ccy = quantize_money(notional_quote_ccy * fx_rate)`
3. `required_margin_account_ccy`:
   - `PERCENTAGE`: `quantize_money(notional_account_ccy * margin_factor / 100)`
   - `POINTS`: `quantize_money(size * value_of_one_pip * margin_factor * fx_rate)`
4. `stop_risk_account_ccy = quantize_money(size * value_of_one_pip * abs(reference_price - stop_level) * fx_rate)`
5. `realized_pnl_account_ccy = quantize_money(closed_size * value_of_one_pip * signed_price_diff * fx_rate)`

## 5. Two-Step Deal Confirmation & Reconciliation State Machine

```mermaid
stateDiagram-v2
    [*] --> PreTradeValidation
    PreTradeValidation --> RejectedPreTrade: Dealing rule / risk / stream fail
    PreTradeValidation --> Submitted: Approved (generate dealReference)
    Submitted --> ReconcilingTimeout: HTTP timeout (ambiguous)
    Submitted --> AwaitingConfirm: 200 OK (dealReference)
    ReconcilingTimeout --> AwaitingConfirm: Poll GET /confirms/{dealReference}
    AwaitingConfirm --> RejectedBroker: dealStatus=REJECTED (no position created)
    AwaitingConfirm --> ConfirmTimedOut: Poll budget exhausted (no position created)
    AwaitingConfirm --> PositionUpdated: dealStatus=ACCEPTED (OPEN / AMENDED / CLOSED)
    ConfirmTimedOut --> BrokerSync: reconcile_with_broker()
    PositionUpdated --> [*]
    RejectedPreTrade --> [*]
    RejectedBroker --> [*]
```

## 6. Assumptions & Limitations

- Offline mock transport simulates IG REST v2/v3 and Lightstreamer TLCP semantics; live IG endpoints (`api.ig.com`, `apd.marketdatasystems.com`) are permanently blocked by `DemoAllowlist`.
- Stop-loss risk estimates assume execution at the stop level without slippage (unless a guaranteed stop is used, where IG applies a separate premium on trigger).
- Margin tiers/stepped deposit bands for very large positions and overnight funding/rollover charges are not modeled in this initial prototype.
- Local persistence uses SQLite by default; `configs/schema.sql` is written in PostgreSQL-compatible DDL so a `psycopg` adapter can be swapped in behind `ExecutionStore`.
