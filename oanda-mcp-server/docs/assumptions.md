# Assumptions, Precision & Numerical Semantics

## 1. Arithmetic and Rounding Policy

All monetary amounts, prices, pips, signed units, FX conversion rates, margins, and P&L values are computed using exact `BigInt`-backed scaled-integer decimals (`src/domain/decimal.ts`) rather than binary IEEE-754 floating point.

| Quantity | Scale | Rounding Mode | Rationale |
| --- | --- | --- | --- |
| Account valuation, balance, P&L, NAV | 2 decimal places (`GBP`) | `HALF_EVEN` (banker's rounding) | Eliminates systematic upward bias across multi-leg aggregation |
| Margin required, stop-loss risk amount, margin/risk % | 2 decimal places | `CEIL` | Conservative upper bound so risk caps are never under-estimated |
| FX conversion rates | 8 decimal places | `HALF_EVEN` | Preserves sub-pip conversion accuracy across inverse and USD-triangulated legs |
| Mid price | `displayPrecision + 1` | `HALF_EVEN` | Exact midpoint between bid and ask (e.g., 5dp bid/ask -> 6dp mid) |
| Spread and stop distance in pips | 1 decimal place | `HALF_UP` | Standard fractional-pip (pipette) display |
| Order units | `tradeUnitsPrecision` | `TRUNC` (exact input enforced) | Excess fractional digits are rejected outright, never silently rounded |

## 2. Instrument Precision & Unit Sign Rules

- `BUY` orders MUST supply strictly positive units (`> 0`).
- `SELL` orders MUST supply strictly negative units (`< 0`).
- Zero units, scientific notation (`1e3`), or fractional digits exceeding `instrument.tradeUnitsPrecision` are rejected with `INVALID_UNIT_SIGN` or `INVALID_UNIT_PRECISION`.
- Limit, stop-loss, and take-profit prices exceeding `instrument.displayPrecision` or violating directional sanity (e.g., BUY stop-loss at or above entry) are rejected with `INVALID_PRICE_PRECISION`.

## 3. Time Zone, Timestamps, and Market Hours

- All internal timestamps, quote timestamps, proposal expiries, and audit entries use **UTC** formatted as ISO-8601 (`YYYY-MM-DDTHH:mm:ss.sssZ`).
- Standard retail FX market closure is enforced from **Friday 22:00:00 UTC through Sunday 21:59:59 UTC**, in addition to broker-level `tradeable: false` / `status !== "tradeable"` flags.
- Quote freshness is checked against an injectable UTC clock (`now - quote.time <= quoteMaxAgeMs`). Stale quotes are flagged in read responses and rejected on proposal creation and submission (`STALE_QUOTE`).

## 4. Cross-Currency Exposure Reconciliation Tolerance

- Each open position in `BASE_QUOTE` decomposes into `+units BASE` and `-(units * mid) QUOTE`.
- Per-currency net balances are converted to the account currency (`GBP`) via identity, direct pair, inverse pair, or USD triangulation.
- Because synthetic or real FX cross rates can exhibit tiny triangular arbitrage basis (e.g., `EUR_USD` vs `GBP_USD * EUR_GBP`), the exposure report records both per-position `triangulationBasisAccountCcy` and the portfolio `triangulationResidualAccountCcy`, requiring `|sum(netCurrencyEquivalents) - totalTriangulationBasis| <= 0.05 GBP`.

## 5. Offline Fixtures and External Broker Caveats

- Default execution uses synthetic, explicitly redistributable fixtures under `fixtures/` with no brokerage account or API token required.
- Optional `practice-http` mode targets OANDA v20 Practice endpoints (`api-fxpractice.oanda.com`, `stream-fxpractice.oanda.com`) only. Before connecting to an external practice account, operators must verify current OANDA v20 API schemas, FCA/jurisdictional permissions, rate limits, and terms of service.
- This project is an unofficial engineering prototype and **not** a production trading service or investment advice.
