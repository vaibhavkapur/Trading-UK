# Assumptions, Methodology & Data Restrictions

## 1. UK Conventional Gilt Conventions (DMO Aligned)

The engine models standard **conventional fixed-rate UK Government Gilts** following UK Debt Management Office (DMO) conventions:

- **Currency & Quote Basis:** GBP, clean prices quoted per £100 nominal (`price_per_100_dp = 6` for internal precision; GBP monetary values quantized to `2` decimal places using `ROUND_HALF_UP`).
- **Coupon Frequency:** Semi-annual (`frequency = 2`), unadjusted accrual dates rolled backward from maturity (preserving end-of-month where maturity is month-end).
- **Payment Date Adjustment:** Following London business day (`UK_LONDON` calendar) for actual cash receipt; accrual remains unadjusted.
- **Day-Count Convention:** **Actual/Actual (ICMA)** for gilt accrued interest and quasi-coupon period fractions; **Actual/365 Fixed** (`ACT/365F`) for Treasury bills and zero-curve discounting times.
- **Settlement Convention:** **T+1 UK London business day** (skipping weekends and England & Wales statutory bank holidays).
- **Ex-Dividend Period:** **7 UK London business days** prior to the coupon due date.
  - **Cum-dividend** (`settlement < ex_dividend_date`): buyer receives the upcoming coupon; accrued interest is positive:
    $$\text{AI} = \frac{100 \cdot C}{f} \cdot \frac{r}{s}$$
  - **Ex-dividend** (`ex_dividend_date <= settlement < coupon_date`): seller retains the upcoming coupon; accrued interest is **negative**:
    $$\text{AI} = -\frac{100 \cdot C}{f} \cdot \frac{t}{s}, \quad t = s - r$$
    and the upcoming coupon is excluded from the buyer's discounted cash flows, so $P_{\text{clean}} > P_{\text{dirty}}$.
- **Dirty Price & Yield-to-Maturity (YTM):** Semi-annual compounded yield $y$ with periodic discount factor $v = (1 + y/f)^{-1}$ and fractional quasi-period to next coupon $w = t/s \in (0, 1]$:
  $$P_{\text{dirty}}(y) = \sum_{k} \text{CF}_k \cdot v^{w + k}$$
  This matches `QuantLib.FixedRateBond` (`ActualActual.ISMA`, `Semiannual`, `Compounded`) to machine precision (`< 1e-8`).
  - *Note on final coupon period:* For conventional gilts in their very last coupon period ($n=1$), DMO's official formula uses simple-interest discounting on the final period while standard ICMA/QuantLib uses compounded $v^w$. This prototype uses $v^w$ consistently for exact QuantLib parity; production treasury desks pricing ultra-short gilts (< 6 months to maturity) should enable the DMO final-period simple-yield switch.
- **Risk Metrics & Tolerances:**
  - Analytic Modified Duration, Convexity, and DV01 are computed from exact first and second yield derivatives of $P_{\text{dirty}}(y)$ and cross-checked against central finite differences ($\pm 0.5\text{bp}$, relative tolerance `< 5e-4`).
  - Key-rate DV01s use Ho (1992) triangular tent weights across `[2Y, 5Y, 10Y, 20Y, 30Y]`, which form an exact partition of unity ($\sum_j w_j(t) = 1.0\ \forall t \ge 0$), ensuring $\sum_j \text{KRDV01}_j \approx \text{Parallel Curve DV01}$.
  - Curve stress scenarios hold each gilt's constant continuous **Z-spread** fixed while shifting the GBP nominal zero curve.

## 2. Separate Treatment Required for Index-Linked Gilts (UKTI / Linkers)

Index-linked UK gilts (`GiltType.INDEX_LINKED`) are **explicitly rejected** (`UnsupportedInstrumentError`, HTTP 422) by default because conventional nominal gilt models produce materially incorrect prices and risk for linkers:

1. **Inflation Indexation Ratio:** Every coupon and redemption principal is scaled by $\text{Index Ratio}(d) = \text{Ref RPI}(d) / \text{Base RPI}$ using linearly interpolated daily UK Retail Prices Index (RPI) figures published by the ONS.
2. **Dual Lag Regimes:** Post-2005 UK index-linked gilts use a **3-month indexation lag** (Canadian model) with daily interpolation; legacy pre-2005 linkers use an **8-month lag** without daily interpolation, creating distinct real-yield / inflation-accrual dynamics.
3. **Real Yield vs. Nominal Curve:** Linkers trade on **real yield** (not nominal YTM). Valuing them off a nominal zero curve requires both a nominal discount curve and an RPI inflation swap / breakeven curve, plus seasonality adjustments and floor-at-par (deflation protection) conventions where applicable.
4. **Risk Decomposition:** Linkers require separate **real DV01 (RDV01)** and **inflation breakeven sensitivity (IE01)** rather than a single nominal DV01.
5. **RPI-to-CPIH Reform (2030):** UK RPI methodology aligns with CPIH from February 2030, creating a structural kink in the long-end UK inflation curve that must be modelled explicitly for maturities beyond 2030.

## 3. Data Provenance & Reuse / Licensing Restrictions

- **All bundled fixtures in `fixtures/` are 100% synthetic** (`licence: CC0-1.0` for synthetic market/curve/portfolio datasets; UK bank holiday dates follow statutory England & Wales calendar rules under OGL v3.0 / public domain).
- **No proprietary, paid, or unverified redistributed data is included.**
- Before integrating live external feeds in any downstream deployment, confirm current terms of use:
  - **UK Debt Management Office (DMO):** Official gilt-in-issue tables and historical close-of-business reference prices/yields are published on `dmo.gov.uk`. Check Crown Copyright / Open Government Licence terms and note that official end-of-day gilt reference prices are jointly governed by Tradeweb/FTSE Russell/DMO licensing rules (redistribution of commercial benchmark close prices generally requires a licence).
  - **Bank of England (BoE):** Published UK nominal and real government liability yield curve series (`bankofengland.co.uk/statistics/yield-curves`) are subject to Bank of England website terms and attribution requirements; verify permitted automated scraping/redistribution limits before building a live ingestion job.
- **No Investment Advice / Backtest Disclaimer:** Offline scenario P&L figures illustrate deterministic rate-sensitivity mechanics only and do not represent forecasts, expected returns, or production trading signals.
