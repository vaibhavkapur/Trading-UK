# Daily Portfolio Risk Report — Thames Multi-Asset L/S Master Fund (Synthetic)

- **Status:** `COMPLETE` — All valuation, exposure, VaR/ES, stress, backtest, and limit checks completed.
- **As-Of Date / Timestamp:** `2026-06-15` (`2026-06-15T16:30:00+01:00`, TZ: `Europe/London`)
- **Base Currency:** `GBP`
- **Correlation ID:** `DEMO-20260615-DAILY`
- **Config Version / Hash:** `1.0.0` / `2431a4378aa03c34`
- **Generated At (UTC):** `2026-11-28T14:49:47.855811+00:00`

## 1. Input Provenance & Data Quality

| Input Artifact | SHA-256 Prefix |
|---|---|
| `historical_returns` | `f4e0f3d06294b3c0` |
| `market_snapshot` | `00469ab58375344c` |
| `positions` | `4efd62a360ac2e5c` |
| `stress_scenarios` | `2ac0b7e6b41ca91e` |

All position prices and FX quotes passed completeness and staleness checks.

## 2. GBP Valuation & Exposure Reconciliation

| Metric | GBP Value | % of NAV |
|---|---:|---:|
| **Total GBP NAV** | **£24,717,621.50** | **100.00%** |
| Total Cash (GBP equiv.) | £7,806,100.00 | 31.58% |
| Total Positions MV | £16,911,521.50 | 68.42% |
| Long Exposure | £27,081,751.50 | 109.56% |
| Short Exposure | -£10,170,230.00 | -41.15% |
| Gross Exposure (Leverage) | £37,251,981.50 | 1.51x |
| Net Exposure | £16,911,521.50 | 68.42% |
| Delta-Adjusted Net Exposure | £14,470,521.50 | 58.54% |
| Non-GBP Net Currency Exposure | £3,811,621.50 | 15.42% |
| Concentration HHI (Gross) | 0.1007 | Top-5 Gross: 58.96% |

### Exposure by Asset Class

| Asset Class | Long (GBP) | Short (GBP) | Gross (GBP) | Net (GBP) | Net % NAV |
|---|---:|---:|---:|---:|---:|
| `equity` | £21,026,751.50 | -£6,764,900.00 | £27,791,651.50 | £14,261,851.50 | 57.70% |
| `rates` | £5,910,000.00 | -£3,405,330.00 | £9,315,330.00 | £2,504,670.00 | 10.13% |
| `equity_option` | £145,000.00 | £0.00 | £145,000.00 | £145,000.00 | 0.59% |

### Exposure by Currency (Positions + Cash)

| Currency | Long (GBP) | Short (GBP) | Gross (GBP) | Net (GBP) | Net % NAV |
|---|---:|---:|---:|---:|---:|
| `GBP` | £25,363,000.00 | -£4,457,000.00 | £29,820,000.00 | £20,906,000.00 | 84.58% |
| `USD` | £6,449,167.50 | -£6,890,730.00 | £13,339,897.50 | -£441,562.50 | -1.79% |
| `EUR` | £4,253,184.00 | £0.00 | £4,253,184.00 | £4,253,184.00 | 17.21% |

### Factor Sensitivities & Rate DV01

| Factor / Rate Bucket | Sensitivity (GBP) | Definition |
|---|---:|---|
| `EU_EQUITY` | £3,467,005.78 | Beta-weighted GBP exposure |
| `TECH_GROWTH` | £9,171,848.22 | Beta-weighted GBP exposure |
| `UK_EQUITY` | £5,500,980.15 | Beta-weighted GBP exposure |
| `US_EQUITY` | £6,158,382.28 | Beta-weighted GBP exposure |
| `UK_RATES_BP` | -£4,255.20 | GBP P&L per +1bp yield move (DV01) |
| `US_RATES_BP` | £2,554.00 | GBP P&L per +1bp yield move (DV01) |

## 3. Value at Risk (VaR) & Expected Shortfall (ES)

- **Portfolio Daily Volatility:** `0.93%` (Annualised: `14.77%`)
- **Loss Sign Convention:** `positive_values_represent_losses_in_GBP`

| Method | Horizon | Confidence | VaR (GBP) | VaR (% NAV) | ES (GBP) | ES (% NAV) | Sample Days |
|---|---:|---:|---:|---:|---:|---:|---:|
| `historical` | 1d | 95% | £396,029.47 | 1.60% | £532,186.17 | 2.15% | 260 |
| `parametric_normal` | 1d | 95% | £378,165.52 | 1.53% | £474,234.81 | 1.92% | 260 |
| `historical` | 1d | 99% | £565,493.78 | 2.29% | £751,793.96 | 3.04% | 260 |
| `parametric_normal` | 1d | 99% | £534,846.71 | 2.16% | £612,754.90 | 2.48% | 260 |

### Nonlinear Position Limitations

- **Warning:** Position UKX_DEC26_P8000 (equity_option, delta=-0.280, gamma=0.00035) is nonlinear: parametric variance-covariance VaR/ES uses a linear return approximation and omits full option revaluation (gamma/vega/theta).

## 4. Stress Scenarios (Equity, GBP & Rate Shocks)

| Scenario | Category | Market P&L (GBP) | Stressed Liq. Cost | Total Stressed P&L | % NAV | Worst Contributor |
|---|---|---:|---:|---:|---:|---|
| Global Equity Selloff (-15%) | `synthetic` | -£3,874,281.45 | -£19,766.76 | -£3,894,048.21 | -15.75% | `NVDA.US` (-£1,498,518.53) |
| Sterling Depreciation (-10% GBP vs USD/EUR) | `synthetic` | -£21,968.78 | -£14,825.07 | -£36,793.85 | -0.15% | `UST_450_2034` (-£326,486.01) |
| Sterling Rally (+10% GBP vs USD/EUR) | `synthetic` | -£601,349.93 | -£14,825.07 | -£616,175.00 | -2.49% | `MSFT.US` (-£323,240.92) |
| Sovereign Rates Bear Steepener (+150bp) | `synthetic` | -£2,435,751.13 | -£24,708.45 | -£2,460,459.58 | -9.95% | `NVDA.US` (-£841,767.18) |
| Historical Replay: Sept 2022 UK Gilt & GBP Crisis | `historical` | -£1,637,589.42 | -£29,650.14 | -£1,667,239.56 | -6.75% | `UKT_425_2034` (-£510,624.00) |
| Historical Replay: Mar 2020 Liquidity & Equity Shock | `historical` | -£4,418,960.95 | -£39,533.52 | -£4,458,494.47 | -18.04% | `NVDA.US` (-£1,601,959.67) |

## 5. Liquidity Profile

- **Gross-Weighted Avg Days-to-Liquidate (DTL):** `0.22d` | **Max DTL:** `7.14d` | **>5d Illiquid (% Gross):** `0.39%` | **Normal Exit Cost Proxy:** `£9,883.38`

## 6. VaR Exception Backtesting

- **Confidence:** `99%` | **Rolling Window:** `120d` | **Tested Days:** `140` | **Exceptions:** `3` (Expected: `1.40`)
- **Kupiec POF LR:** `1.3914` (p-value `0.2382`, rejected=`False`) | **Basel Zone:** `AMBER` | **Max Consecutive Exceptions:** `2`

## 7. Risk Limits & Breach Escalation

| Limit ID | Name | Observed | Soft | Hard | Util. | Status | Owner |
|---|---|---:|---:|---:|---:|---|---|
| `LIM_GROSS_LEV` | Gross Leverage Ratio | 1.51x | 1.60x | 2.00x | 75.4% | `OK` | Head of Risk |
| `LIM_NET_EXP` | Absolute Net Exposure (% NAV) | 68.42% | 65.00% | 80.00% | 85.5% | `WARNING` | Chief Investment Officer |
| `LIM_SINGLE_NAME_EQ` | Max Single-Name Equity Concentration (% NAV) | 20.14% | 18.00% | 22.00% | 91.5% | `WARNING` | Portfolio Manager |
| `LIM_VAR_99_1D` | 1-Day 99% Historical VaR (% NAV) | 2.29% | 2.50% | 3.50% | 65.4% | `OK` | Chief Risk Officer |
| `LIM_ES_99_1D` | 1-Day 99% Historical ES (% NAV) | 3.04% | 3.50% | 5.00% | 60.8% | `OK` | Chief Risk Officer |
| `LIM_STRESS_WORST` | Worst Stress Scenario Loss (% NAV) | 18.04% | 8.00% | 12.00% | 150.3% | `BREACH` | Risk Committee |
| `LIM_FX_NON_GBP` | Net Non-GBP Currency Exposure (% NAV) | 15.42% | 30.00% | 45.00% | 34.3% | `OK` | Head of Treasury & FX |
| `LIM_ILLIQUID_5D` | Positions Requiring >5 Days to Liquidate (% Gross) | 0.39% | 15.00% | 25.00% | 1.6% | `OK` | Head of Trading |

### Active Escalations (Requires Separate Acknowledgement)

- `BR-20260615-LIM_NET_EXP-457DC9` [WARNING] `Absolute Net Exposure (% NAV)`: observed `0.6842` vs threshold `0.6500` — **OPEN (SLA: 60m -> Chief Investment Officer)**
- `BR-20260615-LIM_SINGLE_NAME_EQ-821469` [WARNING] `Max Single-Name Equity Concentration (% NAV)`: observed `0.2014` vs threshold `0.1800` — **OPEN (SLA: 30m -> Portfolio Manager)**
- `BR-20260615-LIM_STRESS_WORST-26DDDF` [BREACH] `Worst Stress Scenario Loss (% NAV)`: observed `0.1804` vs threshold `0.1200` — **OPEN (SLA: 15m -> Risk Committee)**

## 8. Reconciliation, Methodology & Uncertainty Disclosures

### Reconciliation Checks

- `valuation_complete`: `True`
- `nav_reconciliation_diff_gbp`: `0.00`
- `nav_reconciled`: `True`
- `gross_reconciliation_diff_gbp`: `0.00`
- `gross_reconciled`: `True`
- `net_reconciliation_diff_gbp`: `0.00`
- `net_reconciled`: `True`
- `component_var_99_sum_gbp`: `534846.73`
- `parametric_var_99_gbp`: `534846.71`
- `component_var_euler_reconciled`: `True`

### Methodology Notes

- GBP valuation uses exact Decimal arithmetic (2dp, ROUND_HALF_EVEN) at Europe/London close.
- Currency exposures combine funded positions and cash balances to capture full economic FX risk.
- Historical VaR uses Hyndman-Fan Type 7 linear interpolation; Historical ES uses the Rockafellar-Uryasev empirical tail expectation (guaranteeing ES >= VaR).
- Parametric VaR/ES uses multivariate normal zero-mean short-horizon variance-covariance with Euler component VaR decomposition.
- Stress scenarios apply multi-factor equity/rate shocks compounded with FX shocks, delta-gamma revaluation for nonlinear options, and stressed spread/impact liquidity haircuts.
- VaR backtesting runs strict out-of-sample rolling historical windows with Kupiec POF unconditional coverage testing and Basel 250-day traffic-light classification.

### Model Uncertainty & Limitations

- Synthetic offline fixture data is used for educational/prototype demonstration; outputs are not investment advice or production regulatory filings.
- Historical VaR/ES assumes future loss distributions resemble the lookback sample and can understate regime shifts or liquidity dry-ups.
- Parametric Normal VaR/ES understates fat tails (leptokurtosis), tail dependence, and option convexity.
- ADV days-to-liquidate proxies assume constant market participation and can deteriorate sharply during market stress.
- Position UKX_DEC26_P8000 (equity_option, delta=-0.280, gamma=0.00035) is nonlinear: parametric variance-covariance VaR/ES uses a linear return approximation and omits full option revaluation (gamma/vega/theta).
