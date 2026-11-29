# Architecture & Domain Contracts

## 1. Layering & Separation of Concerns

The codebase uses a ports-and-adapters (hexagonal) structure so all domain validation, accounting, book reconstruction, and reconciliation logic runs deterministically without network access:

- **`src/saxo_engine/domain/`**: Pure domain types (`InstrumentKey`, `OrderBook`, `OrderIntent`, `OrderRecord`, `PositionRecord`, `BalanceSnapshot`), exact `Decimal` / UTC helpers (`money.py`), and deterministic typed exceptions (`exceptions.py`).
- **`src/saxo_engine/ports/`**: Protocol definitions (`SaxoRestPort`, `SaxoStreamPort`, `StateStorePort`) decoupling application services from I/O.
- **`src/saxo_engine/application/`**:
  - `reference_data.py`: Client/account discovery and composite `(UIC, AssetType)` instrument registry.
  - `streaming.py`: REST snapshots, WebSocket deltas, `_resetsubscriptions`, `_disconnect` reconnects, and labelled fixture fallback.
  - `order_validation.py`: Local pre-trade checks, stale-quote checks, risk limits, Saxo payload mapping, and broker precheck.
  - `oms.py`: Order state machine, idempotency, and reconciliation-before-retry guard.
  - `reconciliation.py`: Broker-to-local order, fill, net-position, and balance-identity reconciliation.
  - `reporting.py`: JSON and Markdown portfolio & stream-recovery reporting.
- **`src/saxo_engine/adapters/`**:
  - `mock_sim.py`: Deterministic in-process Saxo OpenAPI SIM REST + WebSocket simulator and fixture repository.
  - `sim_http.py`: Optional `httpx` client strictly locked to SIM endpoints via `validate_sim_only_url`.
  - `storage.py`: `InMemoryStateStore`, `SQLiteStateStore`, and optional `PostgresStateStore` + DDL (`POSTGRES_SCHEMA_SQL`).

## 2. Numerical, Currency, and Timestamp Semantics

- **Exact `Decimal` only:** Monetary values, quantities, prices, FX rates, and limits use `decimal.Decimal`. Passing Python `float` to `to_decimal()` raises `TypeError` to prevent binary floating-point drift.
- **Rounding policy:** Monetary balances, cash settlements, notional valuations, and P&L use banker's rounding (`ROUND_HALF_EVEN`) quantized to `0.01` (`MONEY_QUANT`). Limit and stop prices are validated as exact integer multiples of each instrument's `tick_size`.
- **Equity accounting identity:**
  - Funded instruments (`Stock`, `Etf`) settle full purchase/sale cash in instrument currency; their market value (`positions_market_value_base_ccy`) already embeds unrealized P&L.
  - Margin instruments (`FxSpot`) reserve margin (`5%` notional in SIM mock) without debiting gross notional from cash; they contribute unrealized P&L (`fx_unrealized_pnl_base_ccy`) directly to equity.
  - Reconciled balance identity (within `cash_reconciliation_tolerance = £0.01`):
    `total_equity_base_ccy = total_cash_base_ccy + positions_market_value_base_ccy + fx_unrealized_pnl_base_ccy`.
- **Timestamps:** All timestamps are timezone-aware UTC (`datetime.timezone.utc`) serialized as RFC-3339 strings ending in `Z`. Naive `datetime` objects are rejected.

## 3. Composite Instrument Key Contract

In Saxo OpenAPI, a numeric `Uic` is not globally unique without its `AssetType`. Every lookup, market book, order intent, fill, and position keys by `InstrumentKey(uic: int, asset_type: AssetType)`. The fixture dataset intentionally assigns `Uic=211` to both `211:Stock` (`AZN:xlon`) and `211:Etf` (`ISF:xlon`) to enforce this invariant across unit and integration tests.

## 4. OMS State Machine

```mermaid
stateDiagram-v2
    [*] --> PENDING_VALIDATION
    PENDING_VALIDATION --> REJECTED : Pre-trade / stale quote / limit fail
    PENDING_VALIDATION --> PRECHECKED : Local checks + broker precheck pass
    PRECHECKED --> WORKING : Resting limit/stop accepted
    PRECHECKED --> FILLED : Immediate market/marketable fill
    PRECHECKED --> AMBIGUOUS_PENDING_RECON : Transport timeout (retry blocked)
    WORKING --> PARTIALLY_FILLED : Partial fill
    WORKING --> FILLED : Full fill
    WORKING --> CANCELLED : Cancel confirmed
    AMBIGUOUS_PENDING_RECON --> FILLED : Reconcile finds broker fill
    AMBIGUOUS_PENDING_RECON --> WORKING : Reconcile finds working order
    AMBIGUOUS_PENDING_RECON --> REJECTED : Reconcile confirms absent on broker
```
