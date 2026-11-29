# Observable Indicators, Benign Mitigations, and Analytical Limitations

> **Scope notice:** All rules in this prototype surface **observable screening indicators** for human review. They are educational engineering heuristics and do **not** establish manipulative intent, market abuse, or regulatory non-compliance.

## 1. Indicator Catalog

| ID | Indicator | Observable Signals | Benign Mitigations Built-In |
|---|---|---|---|
| `IND-UCR-01` | Unusual Cancellation Ratio | High cancel-to-order ratio (`>= 0.85`), low fill ratio (`<= 0.10`), high share of short-lived cancels (`<= 500 ms`), minimum order count (`>= 8`) within 60 s. | Suppresses risk-control / `KILL_SWITCH` mass cancels; exempts `AUCTION_OPEN`, `AUCTION_CLOSE`, and `VOLATILITY_INTERRUPTION` states; applies relaxed two-sided quoting thresholds for `REGISTERED_MM` / `LIQUIDITY_PROVIDER`; raises thresholds during volatility spikes (`volatility_bps > 35`). |
| `IND-PST-02` | Potential Self-Trading / Wash-Like Indicator | Opposing `BUY`/`SELL` fills on the same instrument within `2500 ms` with explicit counterparty/execution link or matching price, shared `beneficial_owner_id`/`account_id`/`trader_id`, and matched notional `>= £1,000`. | Does **not** infer self-trading when identity fields are absent (records a data-quality observation instead of inflating alerts); applies a `20%` score dampener and benign context note when opposing orders originate from distinct `desk_id` and `algo_id`. |
| `IND-LAY-03` | Layering / Spoofing-Like Pattern | `>= 4` non-executing orders across `>= 3` distinct price levels on the opposite side of an execution, layered-to-executed quantity ratio `>= 3.0x`, and `>= 80%` canceled within `3000 ms` after the fill. | Suppresses symmetric two-sided quote ladders by `REGISTERED_MM`/`LIQUIDITY_PROVIDER` and risk-control mass cancels. |

## 2. Explicit Analytical Limitations

1. **No intent inference:** Order logs alone cannot prove intent or absence of legitimate economic rationale.
2. **Single-firm visibility:** Without consolidated L3 market-wide order-book data and cross-venue feeds, genuine price-impact causality cannot be established.
3. **Synthetic calibration:** Thresholds in `configs/surveillance_config_v1.json` are calibrated for synthetic UK equity fixtures. Real deployment requires instrument-tier liquidity bucketing, historical backtesting on real order books, and formal model-risk governance.
4. **Identifier completeness:** Omnibus accounts or truncated client IDs limit self-trade attribution. By design, missing identifiers reduce confidence or block attribution rather than fabricating false alerts.

## 3. Reference Starting Points

- FCA Market Abuse overview: https://www.fca.org.uk/markets/market-abuse
- FCA Algorithmic Trading Controls review: https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations
