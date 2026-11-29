# Assumptions, Conventions & Numerical Tolerances

## Currency, Rounding & Timestamp Semantics

- **Base Currency:** `GBP` (British Pound Sterling). Raw LSE quotes in pence (`GBX`) are converted exactly via `GBP = GBX / 100`.
- **Rounding Policy:** `Decimal` with `ROUND_HALF_EVEN`:
  - Cash, PnL, commissions, stamp duty, borrow accruals: `0.01 GBP`.
  - Share prices (raw and adjusted): `0.0001 GBP` (`0.01p` precision).
  - Share quantities: whole integer shares.
- **Timezone & Bar Semantics:** Market calendar follows London weekday sessions excluding UK Bank Holidays (`Europe/London`). Daily closing auction bars (16:30 UK) are recorded as UTC ISO-8601 `as_of_ts`.
- **Execution Timing:** Signals computed at close of bar `t` are scheduled for execution at `raw_open_gbp` of bar `t + execution_delay_bars` (`>= 1`).

## Corporate Action Adjustment Conventions

- **Research Series (`adj_open_gbp`, `adj_close_gbp`):** Backwards-adjusted total-return series anchored to the final trading bar.
  - **Split (`ratio = new / old`):** Prices strictly prior to `ex_date` are divided by `ratio`.
  - **Cash Dividend (`D`):** Prices strictly prior to `ex_date` are multiplied by `(P_{t-1} - D) / P_{t-1}`.
- **Execution & Accounting (`raw_open_gbp`, `raw_close_gbp`):** Orders fill at raw prices; open positions adjust share count and average cost across splits, and receive/pay cash dividends on `ex_date` (longs receive `+shares * D`, shorts pay `-|shares| * D`).

## UK Transaction Cost & Securities Lending Model

- **Brokerage Commission:** `2.0 bps` of gross filled notional per leg.
- **UK Stamp Duty Reserve Tax (SDRT):** `50.0 bps` (`0.50%`) applied on non-exempt equity `BUY` fills when `apply_stamp_duty_on_long_buys = true`.
- **Spread & Market Impact Slippage:** Half bid-ask spread (`bid_ask_spread_bps / 2`) plus linear participation impact (`impact_bps_per_pct_adv * (filled_shares / volume_shares * 100)`).
- **Short Borrow Accrual:** Daily accrual at close: `|short_shares| * raw_close_gbp * (borrow_fee_bps / 10000) / 365`, rounded via `q_cash`.
- **No-Trade Baseline:** Cash-only `£1,000,000.00` portfolio earning `0%` interest (`£0.00` net PnL, `0.00%` drawdown).

## Statistical Methods & Numerical Tolerances

| Calculation | Pure-Python Implementation | Optional Backend | Documented Tolerance |
|---|---|---|---|
| Simple OLS (`alpha`, `beta`) | Closed-form centered covariance | `statsmodels` / `numpy` | `<= 1e-9` absolute |
| Engle-Granger ADF t-stat | Multi-regressor OLS with AIC lag selection (`0..max_lags`) | `statsmodels.tsa.stattools.coint` | `<= 1e-6` absolute |
| Engle-Granger p-value (`N=2, trend='c'`) | MacKinnon (2010) finite-sample critical values + probit interpolation | `statsmodels` MacKinnon surface | `<= 1.5e-2` across `(0.001, 0.99)` |
| OU Half-Life | AR(1) on spread residuals: `-ln(2) / ln(1 + lambda)` | Same | `<= 1e-9` absolute |
| Multiple Testing | Exact Bonferroni and Benjamini-Hochberg step-up FDR | Same | `<= 1e-12` absolute |

## Data Provenance & Licensing

- All committed fixtures under `fixtures/ftse250_synthetic_v1/` are **100% synthetic** (`licence: MIT-SYNTHETIC-ONLY`) generated deterministically from seed `20250250` with SHA-256 checksums in `provenance.json`.
- Real LSEG / FTSE Russell constituent and price datasets require separate commercial licensing and must never be redistributed in this repository without explicit permission.
