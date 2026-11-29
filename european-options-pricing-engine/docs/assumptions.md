# Mathematical Assumptions, Conventions & Numerical Tolerances

## 1. Pricing Models

### 1.1 Black–Scholes–Merton (Spot Equities & Equity Indices)
For spot $S > 0$, strike $K > 0$, time to expiry $T > 0$, continuous risk-free rate $r$, continuous dividend yield $q$, and volatility $\sigma > 0$:

$$
d_1 = \frac{\ln(S / K) + \left(r - q + \tfrac{1}{2}\sigma^2\right)T}{\sigma\sqrt{T}}, \qquad d_2 = d_1 - \sigma\sqrt{T}
$$

$$
C = S e^{-qT}\Phi(d_1) - K e^{-rT}\Phi(d_2), \qquad P = K e^{-rT}\Phi(-d_2) - S e^{-qT}\Phi(-d_1)
$$

Put-call parity: $C - P = S e^{-qT} - K e^{-rT}$.

### 1.2 Black-76 (Futures Options)
For futures price $F > 0$, strike $K > 0$, time to expiry $T > 0$, continuous discount rate $r$, and volatility $\sigma > 0$:

$$
d_1 = \frac{\ln(F / K) + \tfrac{1}{2}\sigma^2 T}{\sigma\sqrt{T}}, \qquad d_2 = d_1 - \sigma\sqrt{T}
$$

$$
C = e^{-rT}\left[F\Phi(d_1) - K\Phi(d_2)\right], \qquad P = e^{-rT}\left[K\Phi(-d_2) - F\Phi(-d_1)\right]
$$

Because $F$ is held fixed with respect to $r$ in Black-76:
- $\rho = \partial V / \partial r = -T \cdot V$ (for both calls and puts).
- $\Theta = -\partial V / \partial T = -\frac{F e^{-rT}\phi(d_1)\sigma}{2\sqrt{T}} + rV$.

### 1.3 Defined Edge Cases
- **Expired / At-expiry ($T \le 0$)**: Returns exact expiry intrinsic payoff ($\max(S-K,0)$ or $\max(K-S,0)$), step delta ($1/0/0.5$ for calls, $-1/0/-0.5$ for puts), and zero higher-order Greeks. Implied volatility is rejected as undefined.
- **Zero volatility ($T > 0, \sigma = 0$)**: Returns deterministic discounted forward intrinsic payoff ($\max(Se^{-qT} - Ke^{-rT}, 0)$ for BSM call; $e^{-rT}\max(F-K,0)$ for Black-76 call), analytic delta/theta/rho, and zero gamma/vega/vanna/volga.

## 2. Implied Volatility & No-Arbitrage Bounds

For $T > 0$, valid European option prices must satisfy:
- **BSM Call**: $\max(Se^{-qT} - Ke^{-rT}, 0) \le C < Se^{-qT}$
- **BSM Put**: $\max(Ke^{-rT} - Se^{-qT}, 0) \le P < Ke^{-rT}$
- **Black-76 Call**: $e^{-rT}\max(F - K, 0) \le C < e^{-rT}F$
- **Black-76 Put**: $e^{-rT}\max(K - F, 0) \le P < e^{-rT}K$

Quotes outside these bounds raise `NoArbitrageViolationError`. Quotes at the exact lower bound return $\sigma = 0.0$ (`intrinsic_boundary`). Interior quotes are solved via safeguarded Newton-Raphson seeded by Manaster–Koehler with automatic fallback to Brent–Dekker on a verified sign-change bracket.

## 3. Volatility Surface Interpolation & Static-Arbitrage Checks

- **Interpolation**: Operates in total implied variance $w(k, T) = \sigma^2(k, T) T$ over log-moneyness $k = \ln(K / F(T))$. Linear interpolation in $w$ across $T$ at fixed $k$ preserves calendar-arbitrage freedom between arbitrage-free slices. Extrapolation beyond the quoted strike or expiry range uses flat wings/vol and explicitly sets `extrapolated_strike` / `extrapolated_expiry`.
- **Static-arbitrage diagnostics**:
  1. **Put-call parity**: $|(C - P) - \text{RHS}| \le 10^{-8}$.
  2. **Strike monotonicity / vertical spread bounds**: $-e^{-rT} \le \frac{C(K_2) - C(K_1)}{K_2 - K_1} \le 0$ and $P(K_1) \le P(K_2)$.
  3. **Butterfly convexity**: $\frac{C(K_3) - C(K_2)}{K_3 - K_2} - \frac{C(K_2) - C(K_1)}{K_2 - K_1} \ge -\text{tol}$ (non-negative risk-neutral density).
  4. **Calendar spread**: $w(k, T_2) \ge w(k, T_1) - \text{tol}$ for $T_2 > T_1$ across log-moneyness grid.

## 4. Time, Day Count, Currency & Rounding Conventions

- **Timezone**: All contract expiries, market data `as_of` timestamps, and `valuation_time` inputs MUST be timezone-aware and are normalized to **UTC**. Naive datetimes are rejected.
- **Day count**: Default `ACT/365F` (`365.0` days/year); `ACT/360` and `ACT/365.25` also supported per contract.
- **Money quantities**: Unit prices rounded to 6 decimal places (`Decimal`, `ROUND_HALF_EVEN`); currency cash values (contract value, portfolio market value, cash Greeks, scenario P&L) rounded to currency minor units (2 decimal places for `GBP`, `EUR`, `USD`).
- **Multi-currency aggregation**: Positions are grouped strictly by currency (`GBP`, `EUR`, etc.); no unhedged or implicit FX summation is performed.

## 5. Documented Numerical Tolerances (`configs/default.json`)

| Parameter | Tolerance | Purpose |
|---|---:|---|
| `price_abs_tol` | `1e-9` | Price comparison baseline |
| `parity_abs_tol` | `1e-8` | Put-call parity check |
| `iv_price_tol` | `1e-10` | IV solver price residual convergence |
| `iv_vol_tol` | `1e-10` | IV bracket convergence |
| `fd_delta_rel_tol` / `fd_vega_rel_tol` / `fd_rho_rel_tol` | `1e-4` | First-order Greek central finite-difference agreement |
| `fd_gamma_rel_tol` / `fd_theta_rel_tol` | `1e-3` | Second-order / time Greek central finite-difference agreement |
| `arbitrage_tol` | `1e-8` | Static-arbitrage diagnostic threshold |
| `quantlib_price_abs_tol` / `quantlib_greek_abs_tol` | `1e-6` / `1e-5` | Benchmark / QuantLib cross-check tolerances |

## 6. Known Limitations

- **European exercise only**: American and Bermudan options are intentionally rejected; early-exercise premium modeling (binomial/trinomial trees, Crank–Nicolson PDE, Longstaff–Schwartz MC) is out of scope.
- **Continuous dividend yield**: Discrete cash dividends are approximated by a continuous yield $q$ in BSM; single-name equities with large ex-dividend jumps near expiry would require discrete dividend schedules.
- **Constant flat rates per slice**: Term structures of discount rates are linearly interpolated between slice rates rather than bootstrapped from SONIA/ESTR OIS curves.
- **Offline prototype**: Uses synthetic redistributable fixtures; not connected to live exchange feeds or order-routing venues.
