# Risk Methodology, Mathematical Conventions & Limitations

## 1. Monetary Valuation, Rounding & Timestamp Semantics

- **Base Currency:** `GBP`
- **Valuation Timezone:** `Europe/London` (explicit ISO-8601 timezone offsets required on all timestamps; naive timestamps are rejected)
- **Arithmetic & Rounding:** Exact `decimal.Decimal` arithmetic with `2` decimal places and `ROUND_HALF_EVEN` (bankers' rounding) for all GBP/local monetary quantities.
- **Position Market Value (GBP):**
  $$\text{MV}_{\text{GBP},i} = \text{round}\left(Q_i \times P_{\text{local},i} \times M_i \times \text{FX}_{c_i \to \text{GBP}}\right)$$
- **Total GBP NAV:**
  $$\text{NAV}_{\text{GBP}} = \sum_{c} \text{Cash}_{\text{GBP},c} + \sum_{i} \text{MV}_{\text{GBP},i}$$
- **Reconciliation Invariants:** Every `COMPLETE` report verifies to £0.00 tolerance:
  1. `sum(positions_mv_gbp) + sum(cash_gbp) == nav_gbp`
  2. `long_exposure_gbp + |short_exposure_gbp| == gross_exposure_gbp`
  3. `long_exposure_gbp + short_exposure_gbp == net_exposure_gbp`
  4. `sum(by_asset_class.gross) == gross_exposure_gbp` and `sum(by_currency.net) == nav_gbp`

## 2. Exposure, Concentration & Factor Sensitivities

- **Gross / Net Leverage:** $\text{Gross} / \text{NAV}$ and $\text{Net} / \text{NAV}$.
- **Currency Exposure:** Combines both funded positions and cash balances in each currency so funding cash offsets (e.g., short USD cash against long US equities) reflect true economic FX exposure.
- **Concentration:** Single-name exposure as `% NAV`, Top-5 share of gross exposure, and Herfindahl-Hirschman Index $\text{HHI} = \sum_i (|\text{MV}_i| / \text{Gross})^2$.
- **Equity Factor Exposures:** $\sum_i \text{Exposure}_i \cdot \beta_{i,f}$ (using delta-adjusted exposure for options).
- **Rate DV01:** GBP P&L impact for a parallel `+1bp` yield increase: $\sum_i \text{MV}_{\text{GBP},i} \cdot (-\text{ModifiedDuration}_i / 10000)$.

## 3. Historical & Parametric VaR / Expected Shortfall

- **Loss Sign Convention:** Positive VaR and ES values represent **losses in GBP** ($L_t = -P_t$).
- **Common Horizon & Confidence:** Both methods evaluate the same confidence levels (default `95%` and `99%`) and horizon (`1` trading day, scaling via $\sqrt{h}$ when $h > 1$).
- **Numerical Tolerance:** Statistical reconciliation tolerance is `1e-6` relative (and `£1.00` GBP for rounded Euler Component VaR sums).
- **Historical VaR:** Linear-interpolation quantile (Hyndman-Fan Type 7) on empirical 1-day GBP losses across positions and non-GBP cash FX legs.
- **Historical ES:** Exact continuous empirical tail expectation (Rockafellar-Uryasev):
  $$\text{ES}_\alpha = \frac{1}{1-\alpha}\left(\frac{1}{N}\sum_{L_t > \text{VaR}_\alpha} L_t + \left((1-\alpha) - \frac{\#\{L_t > \text{VaR}_\alpha\}}{N}\right)\text{VaR}_\alpha\right)$$
  This guarantees $\text{ES}_\alpha \ge \text{VaR}_\alpha$ on all sample sizes.
- **Parametric Normal VaR & ES (zero-mean short-horizon):**
  $$\text{VaR}_\alpha = z_\alpha \sigma_P \sqrt{h}, \qquad \text{ES}_\alpha = \frac{\phi(z_\alpha)}{1-\alpha} \sigma_P \sqrt{h}, \qquad \sigma_P = \sqrt{w^\top \Sigma w}$$
  Supports sample covariance (`ddof=1`, default) and EWMA covariance (`lambda = 0.94`).
- **Component & Marginal VaR:** Euler decomposition $\text{CVaR}_i = w_i \cdot z_{0.99}\sqrt{h}\frac{(\Sigma w)_i}{\sigma_P}$ satisfies $\sum_i \text{CVaR}_i = \text{Parametric VaR}_{99}$.

### Nonlinear Position Limitations

Positions flagged `is_nonlinear=True` or with non-zero `gamma` (such as `UKX_DEC26_P8000`) are explicitly detected and disclosed in `VarEsSummary.nonlinear_warnings` and `assumption_metadata`:
- Linear variance-covariance VaR/ES does **not** capture option convexity (gamma), implied volatility changes (vega), or time decay (theta).
- Stress testing applies a second-order **delta-gamma approximation** ($\Delta \cdot \Delta S + \frac{1}{2}\Gamma (\Delta S)^2$, floored at $-100\%$ of long option market value), which captures directional convexity under large equity shocks but still omits volatility-surface shifts and cross-gammas. Full Black-Scholes / Monte Carlo repricing is required before production use on option-heavy books.

## 4. Stress Scenarios & Liquidity Proxies

- **Compounded FX + Local Factor Shock:** $(1 + r_{\text{local}})(1 + r_{\text{FX}}) - 1$ for linear assets, plus direct FX translation P&L on non-GBP cash balances.
- **Liquidity Proxy (ADV Days-to-Liquidate):**
  $$\text{DTL}_i = \frac{|Q_i|}{\text{ADV}_i \times \text{participation\_rate}}$$
  Normal exit friction combines half bid-ask spread plus a linear market-impact haircut for positions exceeding 1 day to liquidate, scaled by `liquidity_spread_multiplier` under each stress scenario.

## 5. VaR Backtesting

- **Rolling Out-of-Sample Window:** For each day $t \ge W$, 1-day historical VaR is computed strictly from `[t - W, t - 1]` (zero look-ahead) and compared against realized loss $L_t$.
- **Kupiec POF Test:** Likelihood-ratio test of unconditional coverage evaluated against $\chi^2_1$ using exact survival function $P(\chi^2_1 \ge y) = \operatorname{erfc}(\sqrt{y/2})$.
- **Basel Traffic-Light Zones:** 250-day scaled exception counts at 99% confidence (`<= 4.5`: `GREEN`, `<= 9.5`: `AMBER`, `> 9.5`: `RED`).
