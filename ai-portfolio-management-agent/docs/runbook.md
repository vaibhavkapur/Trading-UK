# Operations Runbook, Assumptions & Failure Recovery

## 1. Key Assumptions & Limitations

- **Offline synthetic fixtures**: Default fixtures (`fixtures/*.json`) contain synthetic UK/global GBP portfolio holdings, synthetic prices, BoE-style FX rates, and synthetic risk model parameters. No live brokerage or paid market-data feed is connected.
- **Static parametric risk model**: Ex-ante volatility, tracking error, and 95% parametric 1Y VaR assume a static correlation matrix and normal returns. Tail events, liquidity gaps, and FX regime shifts can materially exceed parametric estimates.
- **Fractional quantity estimates**: Proposed trades estimate `estimated_quantity_delta` to 4 decimal places for ETF/fund modeling; whole-share lot sizing, corporate actions, settlement T+1/T+2 cash timing, and tax-lot optimization are out of scope for this prototype.
- **UK SDRT approximation**: Stamp Duty Reserve Tax (`50 bps`) is applied only to BUY trades on positions flagged `uk_stamp_duty_applicable: true` (e.g., UK ordinary shares), and `0 bps` on UCITS ETFs/gilts/cash.
- **External data licensing**: If integrating external FX rates (e.g., Bank of England Interactive Statistical Database), verify current access terms, attribution, and licensing before production use.

## 2. Failure & Recovery Playbook

| Failure Mode | Trigger | System Behavior | Recovery Action |
|---|---|---|---|
| **Missing FX Rate** | Non-GBP holding lacks `fx_rates_to_gbp[CCY]` | `valuation.is_valid_for_nav=False`, `status="BLOCKED"`, 0 trades, `paper_order_intent=None`, logged to JSONL audit trail with `MISSING_FX_RATE`. | Supply fresh verified FX quote for the missing currency, re-run proposal, verify `is_valid_for_nav=True` and new `input_digest_sha256`. |
| **Stale Price / FX** | Quote timestamp age exceeds `max_price_age_hours` or `max_fx_age_hours` (default `24h`) | `status="BLOCKED"` (`STALE_PRICE` / `STALE_FX_RATE`), 0 trades, NAV suppressed. | Refresh market snapshot from authoritative close/spot source and re-run with new `correlation_id`. |
| **Infeasible Constraints** | E.g. turnover cap too tight to remediate existing concentration breaches | `status="BLOCKED"` (`INFEASIBLE_CONSTRAINTS`), 0 trades, offending constraints listed in narrative & audit log. | Review policy constraints with human risk committee (e.g., stage rebalance across two periods or raise turnover cap explicitly in versioned policy config). |
| **Hallucinated / Tampering LLM Output** | External narrator mentions unknown tickers, alters numbers, adds override keys, or emits approval language | `NarrativeGuard` rejects output, records `rejection_reasons`, preserves untouched deterministic optimizer weights, and falls back to `DeterministicNarrator`. | Inspect `audit_log.jsonl` `narrative_rejection_reasons`; keep `llm_provider="deterministic"` until prompt/provider issue is resolved. |
| **LLM Outage / Missing API Key** | Network error or unset `PORTFOLIO_AGENT_LLM_API_KEY` | Caught gracefully; falls back to `DeterministicNarrator` with `NARRATOR_EXCEPTION` logged. | Operate offline in deterministic mode or verify environment variable injection outside Git/logs. |

## 3. Documented Failure/Recovery Walkthrough

Reproducible directly via the local fixtures:

1. **Failure (`market_data_missing_fx.json`)**:
   ```bash
   PYTHONPATH=src python3 -m portfolio_agent.cli propose \
     --portfolio fixtures/portfolio_base.json \
     --market-data fixtures/market_data_missing_fx.json
   ```
   - Outcome: `Status: BLOCKED | Reasons: MISSING_FX_RATE`, `GBP NAV: BLOCKED (unavailable)`, `0 trades`, explicit blocking issue reported for `USD` (`SPX_ETF`, `GLD_ETC`).
2. **Recovery (`market_data_base.json`)**:
   ```bash
   PYTHONPATH=src python3 -m portfolio_agent.cli propose \
     --portfolio fixtures/portfolio_base.json \
     --market-data fixtures/market_data_base.json \
     --scenarios fixtures/scenarios.json
   ```
   - Outcome: `Status: PROPOSED`, `GBP NAV: £248,987.92`, `6 -> 0` policy violations resolved across `5` constrained trades (`21.99%` turnover, `£62.76` est. cost).

## 4. Governance & Credential Hygiene

- Never commit API keys or secrets to configs, fixtures, prompts, or Git.
- Optional LLM credentials are read exclusively from environment variables (`PORTFOLIO_AGENT_LLM_API_KEY`, `PORTFOLIO_AGENT_LLM_BASE_URL`, `PORTFOLIO_AGENT_LLM_MODEL`), and secret-like strings are redacted if echoed by any provider.
- Audit records (`audit_log.jsonl`) capture `correlation_id`, `proposal_id`, `config_version`, `input_digest_sha256`, UTC timestamp, status, and guardrail outcomes for reproducible post-trade/pre-trade review.
