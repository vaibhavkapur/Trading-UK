# Architecture & Accounting Specification

## 1. System Architecture

The domain layer is completely decoupled from storage, CLI, and HTTP transport layers and has zero required third-party runtime dependencies.

```mermaid
flowchart LR
    subgraph Inputs["Offline Fixtures / External Feeds"]
        EV["Ledger Events\n(Trade, Deposit, FX, Div, Split, Fee)"]
        FXQ["As-Of FX Quotes\n(Base/Quote, UTC, Source, Rev)"]
        PXQ["As-Of Market Prices\n(Instrument, CCY, UTC, Source)"]
        CUST["Custodian Statement\n(Settled, Pending, Positions)"]
    end

    subgraph Domain["Pure Domain Engine (Decimal + UTC)"]
        ENG["PortfolioEngine\n(Idempotent Event Orchestrator)"]
        LED["DoubleEntryLedger\n(Per-CCY Balanced Journal)"]
        LOT["LotAccountingBook\n(FIFO / Average Cost + Splits)"]
        FXG["FxRateGraph\n(BFS Direct/Inverse/Triangulation)"]
        PXS["MarketPriceStore\n(Freshness & CCY Guard)"]
        ATT["P&L Attribution Engine\n(Local Return vs FX Translation)"]
        REC["Daily Reconciliation\n(5 Automated Controls)"]
    end

    subgraph Adapters["Adapters & Outputs"]
        SQL["SQLiteLedgerStore\n(+ PostgreSQL Schema DDL)"]
        REP["Audit Pack & HTML Dashboard\n(JSONL, JSON, CSV, HTML)"]
        API["Optional FastAPI Service\n(/nav, /attribution, /reconciliation)"]
    end

    EV --> ENG
    ENG --> LED
    ENG --> LOT
    FXQ --> FXG
    PXQ --> PXS
    LED --> ENG
    LOT --> ENG
    FXG --> ENG
    PXS --> ENG
    ENG --> ATT
    ENG --> REC
    CUST --> REC
    ENG --> SQL
    REC --> REP
    ENG --> API
```

## 2. Chart of Accounts & Double-Entry Rules

Every `JournalEntry` validates `sum(debits) == sum(credits)` independently for **every currency** present in the entry. Any imbalance raises `UnbalancedEntryError`.

| Account Pattern | Category | Normal Sign | Purpose |
|---|---|---|---|
| `ASSET:CASH:<CCY>` | `ASSET` | `DR - CR` | Settled cash balance |
| `ASSET:TRADE_RECEIVABLE:<CCY>` | `ASSET` | `DR - CR` | Unsettled sell trade proceeds (trade date to T+N) |
| `ASSET:DIVIDEND_RECEIVABLE:<CCY>` | `ASSET` | `DR - CR` | Accrued net dividend (ex-date to pay-date) |
| `LIABILITY:TRADE_PAYABLE:<CCY>` | `LIABILITY` | `CR - DR` | Unsettled buy trade obligation (trade date to T+N) |
| `ASSET:POSITION_COST:<SYM>:<CCY>` | `ASSET` | `DR - CR` | Held security cost basis (must equal open lots sum) |
| `EQUITY:CAPITAL:<CCY>` | `EQUITY` | `CR - DR` | External deposits minus withdrawals |
| `INCOME:REALISED_PNL:<CCY>` | `INCOME` | `CR - DR` | Realised trading gains/losses on disposals |
| `INCOME:DIVIDEND:<CCY>` | `INCOME` | `CR - DR` | Gross dividend income |
| `EXPENSE:FEE:<CCY>` | `EXPENSE` | `DR - CR` | Commissions, UK stamp duty (SDRT), custody fees |
| `EXPENSE:WITHHOLDING_TAX:<CCY>` | `EXPENSE` | `DR - CR` | Foreign dividend withholding tax (e.g., W-8BEN 15%) |
| `CLEARING:FX_BRIDGE:<CCY>` | `CLEARING` | `DR - CR` | Multi-currency FX conversion clearing bridge |

### Settlement Timing

- Trades with `settlement_date > timestamp` emit two balanced entries:
  1. Trade-date entry at `timestamp` posting to `LIABILITY:TRADE_PAYABLE` (BUY) or `ASSET:TRADE_RECEIVABLE` (SELL).
  2. Settlement entry (`is_settlement_entry=True`) at `settlement_date` moving cash between payable/receivable and `ASSET:CASH`.
- Dividends with `pay_date > timestamp` similarly accrue `ASSET:DIVIDEND_RECEIVABLE` on ex-date and settle to `ASSET:CASH` on pay-date.
- Valuation snapshots compute:
  - `settled_cash = ASSET:CASH:<CCY>`
  - `pending_settlement = TRADE_RECEIVABLE + DIVIDEND_RECEIVABLE - TRADE_PAYABLE`
  - `trade_date_cash = settled_cash + pending_settlement`

## 3. Numerical, Currency, and Timestamp Conventions

- **Exact Arithmetic**: All money, quantities, prices, and FX rates use `decimal.Decimal`. Raw `float` inputs are rejected with `ValidationError`.
- **Rounding**: `ROUND_HALF_EVEN` (banker's rounding), configurable in `EngineConfig`.
- **Precision**:
  - Reporting money scale: currency-specific (`GBP`, `USD`, `EUR`, `CHF` = 2 decimals; `JPY` = 0 decimals).
  - Internal unit cost & FX rate scale: 10 decimal places (`internal_scale = 10`).
- **Timestamps**: Strict timezone-aware ISO-8601 normalized to UTC (`Z`). Naive timestamps are rejected with `ValidationError`.

## 4. FX Rate Graph & Fail-Closed Valuation

- Quotes are stored as `(base_ccy, quote_ccy, rate, as_of, source, revision, licence)` where `1 base_ccy = rate quote_ccy`.
- At valuation timestamp $t$, only quotes with `quote.as_of <= t` and `t - quote.as_of <= max_fx_staleness_hours` are eligible.
- `FxRateGraph.get_rate(from_ccy, to_ccy, as_of)` performs deterministic BFS (shortest hop count, alphabetical tie-breaking) over direct and inverse edges.
- If no fresh path exists:
  - Raises `StaleFxRateError` if only expired quotes exist.
  - Raises `MissingFxRateError` if no path exists.
  - **Never** defaults to `0` or `1`.

## 5. P&L Attribution Convention (Exact Base-Currency Bridge)

Between opening timestamp $t_0$ and closing timestamp $t_1$, let $X_c(t)$ be the as-of GBP value of 1 unit of currency $c$, and $X_c^{\text{ref}} = X_c(t_0)$ if currency $c$ was present at $t_0$, else $X_c(t_1)$.

For each currency $c$, let local investment return be:
$$\Delta R_c = \Delta \text{Realised}_c + \Delta \text{Unrealised}_c + \text{Div}_c - \text{Fees}_c - \text{WHT}_c$$

Then the base-currency NAV change $\Delta \text{NAV}_{\text{GBP}} = \text{NAV}_{\text{GBP}}(t_1) - \text{NAV}_{\text{GBP}}(t_0)$ decomposes additively into:

1. **External Net Flows**: $\sum_{e \in \text{flows}} f_{c,e} X_c(\tau_e)$
2. **Local Asset Return** (at $X_c^{\text{ref}}$): $\sum_c \Delta R_c \cdot X_c^{\text{ref}}$ (broken down into Realised P&L, Unrealised P&L, Gross Dividends, Fees, and WHT)
3. **Opening Position FX Translation**: $\sum_c V_{\text{pos},c}(t_0) \cdot (X_c(t_1) - X_c(t_0))$
4. **Opening Cash FX Translation**: $\sum_c V_{\text{cash},c}(t_0) \cdot (X_c(t_1) - X_c(t_0))$
5. **Intra-Period Flow & FX-Leg Translation**: $\sum_c \sum_e (f_{c,e} + x_{c,e}) \cdot (X_c(t_1) - X_c(\tau_e))$
6. **FX Conversion Execution Spread**: $\sum_{\text{fx}} (M_{\text{buy}} X_{\text{buy}}(\tau_e) - M_{\text{sell}} X_{\text{sell}}(\tau_e))$
7. **FX × Local Return Interaction**: $\sum_c \Delta R_c \cdot (X_c(t_1) - X_c^{\text{ref}})$

By double-entry conservation, the sum of terms (1)–(7) equals $\text{NAV}_{\text{GBP}}(t_1) - \text{NAV}_{\text{GBP}}(t_0)$ identically up to minor-unit display rounding (tolerance `<= £0.02`, observed `£0.00` across the 5-day fixture).
