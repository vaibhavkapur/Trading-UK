# Modeling Assumptions, Data Provenance & Limitations

## 1. Data Provenance & Synthetic Fixture Conventions

- **Source:** Deterministic synthetic UK large-cap generator (`seed=42`, 24 securities across 8 sectors, 1,286 synthetic LSE trading sessions from `2020-01-02` to `2024-12-31`).
- **Licence:** `SYNTHETIC-CC0-1.0` (`is_synthetic=True`). No proprietary LSEG / FTSE Russell data is redistributed.
- **Currency:** Canonical currency is `GBP` (pounds sterling). A helper `gbx_to_gbp()` is provided for converting London Stock Exchange pence (`GBX`) quotes if integrating permitted external data later.
- **Time zone & session timestamps:** Market sessions follow `Europe/London` (`08:00` open, `16:30` close), stored as UTC ISO-8601 timestamps (automatically accounting for GMT/BST daylight savings).
- **Corporate action & adjustment convention:**
  - Raw unadjusted OHLCV bars are stored in `price_bars`.
  - Backward split-adjusted and total-return-adjusted close series are computed on demand strictly from events with `ex_date <= as_of_date`, ensuring future splits or dividends never alter past signals.
  - Universe membership uses half-open intervals `[effective_from, effective_to)` so delisted (`SYN_CARL`, `SYN_DEBN`) and demoted (`SYN_PRUD`) names remain in historical snapshots without survivorship bias.

## 2. Numerical Precision & Statistical Tolerances

- **Money & execution:** `decimal.Decimal` with `ROUND_HALF_EVEN`:
  - Cash, notional, dividends, and fees quantized to `GBP 0.01` (`MONEY_QUANT`).
  - Share prices quantized to `GBP 0.0001` (`PRICE_QUANT`).
  - Whole-share execution quantities (`int`); fractional reverse-split remainders settled as cash-in-lieu.
- **Statistical analytics:** IEEE-754 `float` with `STAT_TOLERANCE = 1e-9` guarding against zero-variance or short-sample division instabilities; annualization assumes `252` trading days per year and `0.0` risk-free rate by default.

## 3. UK Equity Transaction Cost Assumptions

All cost parameters are configurable via JSON configs (`configs/`):

| Component | Zero Cost | UK Institutional | UK Base (Default) | High Cost (Stress) |
| --- | ---: | ---: | ---: | ---: |
| Half-spread slippage (bps, asymmetric on open) | 0.0 | 2.5 | 5.0 | 25.0 |
| Broker commission (bps) | 0.0 | 2.0 | 5.0 | 20.0 |
| Minimum commission per order (GBP) | £0.00 | £2.00 | £5.00 | £15.00 |
| UK SDRT on qualifying UK equity BUYs (bps) | 0.0 | 50.0 | 50.0 | 50.0 |
| PTM levy on trades > £10,000 (GBP) | £0.00 | £1.00 | £1.00 | £1.00 |

- SDRT applies **only on `BUY` fills** where `security.sdrt_eligible` is `True` (non-UK-domiciled CREST/SDRT-exempt equities such as `SYN_GLEN` incur £0.00 SDRT).
- Forced delisting cash settlements do not incur half-spread or SDRT.

## 4. Known Limitations

- **Synthetic data only:** Synthetic factor/regime series are designed to test pipeline correctness, corporate actions, survivorship-bias handling, and cost sensitivity — **not** to forecast live FTSE 100 returns.
- **No market impact or intraday order book:** Fills execute completely at next-session open adjusted by configurable half-spread bps; ADV participation limits and multi-day TWAP/VWAP slicing are not modeled.
- **No shorting, leverage, or financing:** Long-only GBP cash account with a hard cash non-negativity invariant.
- **Ex-date cash dividend credit:** Dividends are credited on `ex_date` rather than `pay_date` (ignoring the ~2-3 week settlement receivable timing).
- **No production brokerage connectivity:** Execution is strictly offline simulation; any future external adapter must remain isolated from domain logic and keep credentials outside Git and logs.
