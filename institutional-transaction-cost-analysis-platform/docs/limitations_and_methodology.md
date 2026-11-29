# TCA Methodology, Numerical Semantics, and Causal Limitations

## 1. Sign Convention

All slippage and implementation shortfall metrics follow the institutional **cost-positive** sign convention:

- **Positive (`+bps`)**: adverse cost / shortfall (buying above benchmark or selling below benchmark).
- **Negative (`-bps`)**: price improvement / savings (buying below benchmark or selling above benchmark).

Let side sign $s = +1$ for `BUY` and $s = -1$ for `SELL`. For any execution price $P_{exec}$ and reference benchmark $P_{bench} > 0$:

$$\text{Slippage}_{\text{bps}} = s \cdot \frac{P_{exec} - P_{bench}}{P_{bench}} \times 10{,}000$$

## 2. Exact Perold Implementation Shortfall Decomposition

For a parent order with target quantity $Q$, executed quantity $Q_f$, unfilled quantity $Q_u = Q - Q_f$, decision price $P_d$, arrival price $P_a$, volume-weighted average execution price $P_{exec}$, closing price $P_c$, and reconciled explicit fees $F \ge 0$:

- **Benchmark Notional:** $N_d = Q \cdot P_d$
- **Delay Cost:** $C_{\text{delay}} = s \cdot Q_f \cdot (P_a - P_d)$
- **Execution / Market Impact Cost:** $C_{\text{exec}} = s \cdot Q_f \cdot (P_{exec} - P_a)$
- **Explicit Fees & Taxes:** $C_{\text{fees}} = F$ (commission + venue fee + stamp duty/SDRT + clearing fee + other)
- **Opportunity Cost (Unfilled Shares):** $C_{\text{opp}} = s \cdot Q_u \cdot (P_c - P_d)$ (exact `0` when $Q_u = 0$; flagged `INSUFFICIENT_DATA` if $Q_u > 0$ and $P_c$ is unavailable)
- **Total Implementation Shortfall:**

$$C_{\text{IS}} = C_{\text{delay}} + C_{\text{exec}} + C_{\text{fees}} + C_{\text{opp}} = s \cdot Q_f \cdot (P_{exec} - P_d) + s \cdot Q_u \cdot (P_c - P_d) + F$$

Each component in basis points is $\frac{C_k}{N_d} \times 10{,}000$. All components convert into the configured reporting currency (`GBP`) via strictly as-of FX rates at `arrival_ts`.

## 3. Reference Prices and Timestamp Semantics

- **Time Zones:** All timestamps must include an explicit timezone offset (ISO-8601 with `Z`/offset or FIX UTC `YYYYMMDD-HH:MM:SS(.sss)`) and are normalized to UTC. Naive timestamps are rejected.
- **Decision & Arrival Price:** Latest top-of-book mid `(bid + ask) / 2` with `quote.ts <= target_ts` and age $\le$ `max_quote_age_seconds` (default 60s). Future quotes are strictly blocked (`NO_PRIOR_QUOTE_LOOKAHEAD_BLOCKED`).
- **Interval VWAP:** Volume-weighted average of market tape trades in `[arrival_ts, completion_ts]`, requiring at least `min_vwap_trades` (default 3) prints.
- **Interval TWAP:** Piecewise-constant time-weighted average of top-of-book mid prices over `[arrival_ts, completion_ts]`, requiring at least `min_twap_quotes` (default 2) observations.
- **Close Price:** Official closing auction trade (`is_close_auction=True`) on the UTC trading date. If absent, falls back to the last same-day quote at/after `completion_ts` and marks the benchmark `DEGRADED` (`CLOSE_FALLBACK_TO_LAST_QUOTE`); if none exists, emits `INSUFFICIENT_DATA`.
- **Child Fill Markout:** For horizon $h \in \{60\text{s}, 300\text{s}\}$, $\text{Markout}_{h} = s \cdot \frac{\text{mid}_{t+h} - P_{fill}}{P_{fill}} \times 10{,}000$, requiring tape updates strictly after `exec_ts`.

## 4. Currencies, Precision, and Tolerances

- **Minor Currency Scaling:** UK equities quoted in pence (`GBX` / `GBp`) are normalized to major currency `GBP` by dividing prices by `100` before notional and FX calculations; fees default to major currency unless `fee_currency` specifies a minor unit.
- **Rounding:** Exact `decimal.Decimal` arithmetic throughout; quantized at output boundaries using `ROUND_HALF_EVEN` (4 decimal places for bps, 6 for prices and money).
- **Numerical Tolerances:** Realized volatility uses IEEE-754 `math.sqrt` over Decimal-derived mid-returns; golden-case verification enforces `bps_abs_tolerance = 0.0005` bps and `money_abs_tolerance = 0.0001`.

## 5. Sample-Selection and Causal Inference Limitations

1. **Adverse Selection in Passive Fills:** Passive limit orders fill preferentially when short-term price moves cross the trader's limit against them. Comparing only filled prices without opportunity cost on unfilled quantity systematically understates passive execution cost.
2. **Urgency / Alpha Endogeneity:** In real institutional desks, portfolio managers assign urgent orders with decaying alpha to aggressive IS algorithms and patient orders to passive VWAP algorithms. Comparing historical schedules without randomized A/B assignment confounds schedule choice with underlying alpha drift.
3. **Opportunity Cost Noise:** Measuring opportunity cost to the daily closing auction injects end-of-day market beta noise that can swamp intraday routing differences on volatile days.
4. **Small-Sample Variance:** Buckets with fewer than `min_bucket_sample_size` valid orders (default 3) are explicitly flagged `[LOW_N]` and marked `DEGRADED`; single-day institutional TCA cannot establish statistical significance without multi-month panels and standard errors clustered by day/instrument.
5. **Educational Prototype Scope:** Synthetic market data and illustrative UK SDRT/fee parameters are used for offline verification. Live regulatory best-execution reporting (e.g., FCA COBS 11.2A / RTS 27-28 style reviews) requires licensed market data, verified broker drop-copies, and independent compliance sign-off.
