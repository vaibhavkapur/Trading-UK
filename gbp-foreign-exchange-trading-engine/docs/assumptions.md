# Modeling Assumptions & Conventions — GBP FX Trading Engine

## 1. Currency Conventions & Rounding

- **Account Currency:** `GBP` (`£`).
- **Primary Tradable Universe:**
  - `GBP/USD`: base `GBP`, quote `USD`, pip `0.0001`, 5 price decimals, 3.33% margin (30:1).
  - `EUR/GBP`: base `EUR`, quote `GBP`, pip `0.0001`, 5 price decimals, 3.33% margin (30:1).
  - `GBP/JPY`: base `GBP`, quote `JPY`, pip `0.01`, 3 price decimals, 3.33% margin (30:1).
- **Monetary Rounding:** All GBP account quantities (`cash_gbp`, `realized_pnl_gbp`, `rollover_pnl_gbp`, `spread_cost_gbp`, `used_margin_gbp`) are quantized to `Decimal("0.01")` using `ROUND_HALF_EVEN`.
- **Order Quantities:** Rounded down to whole micro-lots (`1,000` base-currency units) to prevent sub-minimum dust orders.

---

## 2. Timestamps, Time Zones & DST Semantics

- All persisted and in-memory timestamps are **UTC-aware** (`ISO-8601` with trailing `Z`, representing bar open time). Naive `datetime` instances raise `ValueError`.
- **Global FX Weekend Closure:** Friday `17:00 America/New_York` through Sunday `17:00 America/New_York`. Evaluating in `America/New_York` via stdlib `zoneinfo` handles US EST (`UTC-5` -> `22:00 UTC`) and EDT (`UTC-4` -> `21:00 UTC`) automatically, including the US/UK DST mismatch weeks in March and October.
- **Daily Rollover Cutoff:** `17:00 America/New_York` (10-minute blackout window `[16:50, 17:10)` NY local time).
- **Wednesday Triple Rollover:** Positions open across Wednesday `17:00 America/New_York` accrue `3x` daily financing to reflect spot FX `T+2` weekend settlement (total 7 financing days per trading week: Mon 1, Tue 1, Wed 3, Thu 1, Fri 1).

---

## 3. Bid/Ask Execution, Spread & Rollover Accounting

- **Executable Fill Pricing:**
  - `BUY` executes at `mid + effective_half_spread + slippage`
  - `SELL` executes at `mid - effective_half_spread - slippage`
  - `effective_half_spread = ((ask - bid) / 2) * spread_multiplier * session_multiplier`
  - Setting `spread_multiplier = 0`, `slippage_pips = 0`, and `enable_rollover = False` yields the zero-cost reference baseline.
- **Mark-to-Market & Exact Cash Reconciliation:**
  - Open positions mark to `mid` quote; unrealized P&L in quote currency is converted to GBP via `rate_to_gbp(quote_ccy, quotes, use_side="mid")`.
  - Because bid/ask spread and slippage are embedded directly in `execution_price`, realized P&L on closing trades automatically reflects round-trip execution friction without double-counting. Separate `spread_cost_gbp` and `slippage_cost_gbp` fields provide transparent attribution.
  - **Accounting Identity:** `final_cash_gbp == initial_cash_gbp + sum(fill.realized_pnl_gbp) + sum(rollover.rollover_pnl_gbp)` holds to exact `£0.00`.
- **Financing / Rollover Formula:**
  - Long base (`units > 0`): `effective_rate = (rate[BASE] - rate[QUOTE]) - markup`
  - Short base (`units < 0`): `effective_rate = (rate[QUOTE] - rate[BASE]) - markup`
  - `rollover_pnl_gbp = quantize_money(notional_gbp * effective_rate * swap_days / 365)`
  - Broker financing markup (`broker_financing_markup_bps`) always acts as a cost drag regardless of position direction.

---

## 4. Numerical Tolerances

- **Reciprocal Round-Trip Tolerance:** `|mid - invert(invert(mid))| / mid <= 1e-6` (0.01 bps).
- **Cross-Rate Triangulation Tolerance:** Default `5 bps` (`0.0005`) relative deviation between direct cross mid and implied triangular cross mid; synthetic fixture verification measures `< 0.05 bps`.
- **Annualization:** 4-hour trading bars use `bars_per_year = 1560` (`6 bars/day * 260 weekdays`) for realized volatility, Sharpe, and Sortino ratios.

---

## 5. Synthetic Data & Non-Advisory Disclaimer

- All fixtures under `fixtures/synth_gbp_fx/` are 100% deterministically generated (`seed=42`, `licence: SYNTHETIC-CC0-1.0`).
- Backtest and walk-forward metrics validate engineering correctness, cost sensitivity, and operational risk controls only; they **must not** be interpreted as expected live trading performance.
