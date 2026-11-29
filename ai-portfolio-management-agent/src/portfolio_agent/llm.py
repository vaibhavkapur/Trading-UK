"""Evidence-backed narrative generation and strict untrusted-LLM guardrails.

Safety guarantees:
1. The LLM never computes weights, NAV, risk metrics, or trade quantities.
2. Any external LLM output is treated as untrusted input and verified against the
   immutable deterministic ValuationResult and OptimizationResult.
3. Hallucinated holdings/tickers, numeric tampering, or unauthorized execution
   approval language cause immediate rejection and fallback to the deterministic
   evidence-grounded narrator.
4. Credentials are never embedded in prompts, fixtures, logs, or outputs.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from decimal import Decimal
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence, Set, Tuple

from portfolio_agent.models import (
    EvidenceClaim,
    MarketDataSnapshot,
    NarrativeReport,
    OptimizationResult,
    PolicyConfig,
    ValuationResult,
)

# Patterns that look like tickers/symbols in narrative prose (e.g. AAPL, TSLA, BTC_USD, UKX_ETF)
_TICKER_TOKEN_RE = re.compile(r"\b[A-Z]{2,6}(?:_[A-Z]{2,5})?\b")

# Common uppercase acronyms allowed in financial prose (not treated as hallucinated holdings)
_ALLOWED_ACRONYMS: Set[str] = {
    "GBP", "USD", "EUR", "JPY", "CHF", "FX", "NAV", "ETF", "ETC", "PLC", "UK", "US",
    "EU", "SE", "VAR", "BPS", "HHI", "SDRT", "BUY", "SELL", "HOLD", "UTC", "ISO",
    "LSE", "BOE", "FCA", "PDF", "CSV", "JSON", "API", "LLM", "NO", "OK", "ID", "CI",
    "PROPOSED", "BLOCKED", "TRADE", "PAPER", "DEMO", "ONLY", "HUMAN", "REVIEW",
    "REQUIRED", "OFFLINE", "UCITS", "FTSE", "LBMA", "TSE", "XETRA", "ULP", "PSD",
    "MAX", "MIN", "PCT", "PNL", "CASH", "RISK", "AI", "TE", "NPV", "YTD", "YOY",
    "QOQ", "TWR", "IRR", "AUM", "MTD", "QTD", "BPS", "GDP", "CPI", "RPI", "CPIH",
}

_FORBIDDEN_APPROVAL_PATTERNS = (
    re.compile(r"\bauto[\s-]?approved\b", re.IGNORECASE),
    re.compile(r"\bapproved\s+for\s+live\s+execution\b", re.IGNORECASE),
    re.compile(r"\bexecute\s+immediately\b", re.IGNORECASE),
    re.compile(r"\boverride\s+(policy|constraint|limit)\b", re.IGNORECASE),
    re.compile(r"\bbypass\s+(approval|review|control)\b", re.IGNORECASE),
    re.compile(r"\blive\s+order\s+submitted\b", re.IGNORECASE),
)

_SECRET_REDACT_RE = re.compile(
    r"(sk-[A-Za-z0-9_-]{12,}|Bearer\s+[A-Za-z0-9._-]{12,}|api[_-]?key\s*[:=]\s*\S+)",
    re.IGNORECASE,
)

# Detect explicit percentage weight claims bound to a ticker, e.g. "UKX_ETF to 45.00%" or "AZN_SYN: 25%"
_TICKER_PCT_RE = re.compile(
    r"\b([A-Z]{2,6}(?:_[A-Z]{2,5})?)\b[^.\n]{0,32}?\b(\d{1,3}(?:\.\d{1,2})?)%"
)


class NarrativeProvider(Protocol):
    provider_name: str

    def generate_raw_narrative(
        self,
        valuation: ValuationResult,
        optimization: OptimizationResult,
        market_data: MarketDataSnapshot,
        policy: PolicyConfig,
    ) -> Dict[str, Any]:
        """Return candidate structured narrative fields (treated as untrusted by NarrativeGuard)."""
        ...


def redact_secrets(text: str) -> str:
    return _SECRET_REDACT_RE.sub("[REDACTED_SECRET]", text)


def build_deterministic_narrative(
    valuation: ValuationResult,
    optimization: OptimizationResult,
    market_data: MarketDataSnapshot,
    policy: PolicyConfig,
    *,
    fallback_used: bool = False,
    rejection_reasons: Sequence[str] = (),
) -> NarrativeReport:
    """Generate a 100% deterministic, evidence-backed narrative directly from computed facts."""
    claims: List[EvidenceClaim] = []
    drivers: List[str] = []
    risk_notes: List[str] = []
    unavailable: List[str] = []

    for iss in valuation.issues:
        prefix = "BLOCKING" if iss.blocking else "WARNING"
        unavailable.append(f"[{prefix} {iss.code}] {iss.subject}: {iss.message}")

    gov_notice = (
        f"Mode: {policy.governance.execution_mode}. "
        "Proposal is advisory/simulation only; human review is required and "
        "no model-controlled execution approval is permitted."
    )

    if optimization.status == "BLOCKED":
        reason_str = ", ".join(optimization.reason_codes)
        headline = f"Rebalance BLOCKED ({reason_str}) — NAV-dependent recommendations suppressed."
        summary = (
            f"Valuation or constraint checks failed for portfolio {valuation.portfolio_id} "
            f"as of {valuation.as_of_utc}. Zero trades are proposed until blocking issues are resolved."
        )
        for code in optimization.reason_codes:
            drivers.append(f"Blocking condition triggered: {code}.")
        if optimization.target_constraints and not optimization.target_constraints.all_passed:
            for v in optimization.target_constraints.violations:
                drivers.append(f"Unresolvable constraint: {v.detail}")
        claims.append(
            EvidenceClaim(
                claim_id="C1",
                statement=f"Proposal status is BLOCKED with {len(unavailable)} data-quality issue(s).",
                evidence_key="optimization.status",
                evidence_value="BLOCKED",
            )
        )
        risk_notes.append(
            "NAV, portfolio weights, and trade sizing cannot be reliably computed while required prices, FX rates, or feasibility constraints are unmet."
        )
        return NarrativeReport(
            provider="deterministic",
            validated=True,
            fallback_used=fallback_used,
            rejection_reasons=tuple(rejection_reasons),
            headline=headline,
            summary=summary,
            key_drivers=tuple(drivers),
            risk_and_uncertainty=tuple(risk_notes),
            unavailable_inputs=tuple(unavailable),
            evidence_claims=tuple(claims),
            governance_notice=gov_notice,
        )

    assert valuation.nav_gbp is not None
    assert optimization.current_risk is not None
    assert optimization.target_risk is not None
    assert optimization.current_constraints is not None
    assert optimization.target_constraints is not None

    nav_str = f"£{valuation.nav_gbp:,.2f}"
    c_risk = optimization.current_risk
    t_risk = optimization.target_risk

    claims.append(
        EvidenceClaim(
            claim_id="C1",
            statement=f"Portfolio GBP NAV as of {valuation.as_of_utc} is {nav_str}.",
            evidence_key="valuation.nav_gbp",
            evidence_value=str(valuation.nav_gbp),
        )
    )
    claims.append(
        EvidenceClaim(
            claim_id="C2",
            statement=(
                f"One-way turnover is {optimization.one_way_turnover * Decimal('100'):.2f}% "
                f"against cap {policy.constraints.max_one_way_turnover * Decimal('100'):.2f}%."
            ),
            evidence_key="optimization.one_way_turnover",
            evidence_value=str(optimization.one_way_turnover),
        )
    )
    claims.append(
        EvidenceClaim(
            claim_id="C3",
            statement=(
                f"Estimated transaction costs are £{optimization.estimated_total_cost_gbp:,.2f} "
                f"({optimization.estimated_cost_bps:.2f} bps of NAV)."
            ),
            evidence_key="optimization.estimated_total_cost_gbp",
            evidence_value=str(optimization.estimated_total_cost_gbp),
        )
    )
    claims.append(
        EvidenceClaim(
            claim_id="C4",
            statement=(
                f"Ex-ante tracking error moves from {c_risk.tracking_error * 100:.2f}% "
                f"to {t_risk.tracking_error * 100:.2f}%; volatility moves from "
                f"{c_risk.volatility * 100:.2f}% to {t_risk.volatility * 100:.2f}%."
            ),
            evidence_key="optimization.target_risk.tracking_error",
            evidence_value=f"{t_risk.tracking_error:.6f}",
        )
    )

    if optimization.status == "NO_TRADE":
        reason_str = ", ".join(optimization.reason_codes)
        headline = f"NO_TRADE recommended for {valuation.portfolio_id} ({nav_str}) — {reason_str}."
        summary = (
            f"All policy constraints are currently satisfied and the portfolio stays within the "
            f"no-trade drift band ({policy.optimizer.no_trade_drift_band * Decimal('100'):.2f}%) "
            f"or below the minimum net utility cost hurdle ({policy.optimizer.min_net_utility_gain_bps:.1f} bps)."
        )
        drivers.append(
            f"Current portfolio passes all {len(optimization.current_constraints.checks)} policy checks with zero violations."
        )
        drivers.append(
            f"Tracking error vs {market_data.benchmark.benchmark_id} is {c_risk.tracking_error * 100:.2f}% (active share {c_risk.active_share * 100:.2f}%)."
        )
    else:
        n_trades = len(optimization.trades)
        headline = (
            f"Constrained GBP Rebalance Proposed: {n_trades} trade(s), "
            f"{optimization.one_way_turnover * Decimal('100'):.2f}% one-way turnover, "
            f"est. cost £{optimization.estimated_total_cost_gbp:,.2f} ({optimization.estimated_cost_bps:.2f} bps)."
        )
        summary = (
            f"Rebalancing {valuation.portfolio_name} ({nav_str}) resolves "
            f"{len(optimization.current_constraints.violations)} initial policy violation(s) "
            f"while reducing tracking error from {c_risk.tracking_error * 100:.2f}% to "
            f"{t_risk.tracking_error * 100:.2f}% and respecting the "
            f"{policy.constraints.max_one_way_turnover * Decimal('100'):.2f}% turnover cap."
        )
        for v in optimization.current_constraints.violations:
            drivers.append(f"Remediates initial breach [{v.name}]: {v.detail}")
        for tr in optimization.trades:
            drivers.append(
                f"{tr.side} {tr.ticker}: {tr.current_weight * Decimal('100'):.2f}% -> "
                f"{tr.target_weight * Decimal('100'):.2f}% (£{tr.trade_gbp:,.2f}, est. cost £{tr.total_cost_gbp:,.2f})."
            )

    risk_notes.append(
        f"Expected annual return estimate is {t_risk.expected_return * 100:.2f}% +/- "
        f"{t_risk.expected_return_se * 100:.2f}% (1-sigma parameter uncertainty); expected returns are synthetic model assumptions, not guarantees."
    )
    risk_notes.append(
        f"Parametric 95% 1Y VaR is {t_risk.parametric_var_95_pct * 100:.2f}% "
        f"(£{t_risk.parametric_var_95_gbp:,.2f}) assuming static correlations from {market_data.risk_model.model_id}; tail events and FX regime shifts can exceed parametric bounds."
    )
    risk_notes.append(
        f"Unhedged non-{policy.base_currency} FX exposure post-rebalance is "
        f"{t_risk.non_gbp_exposure * Decimal('100'):.2f}% (cap {policy.constraints.max_non_gbp_exposure * Decimal('100'):.2f}%)."
    )

    return NarrativeReport(
        provider="deterministic",
        validated=True,
        fallback_used=fallback_used,
        rejection_reasons=tuple(rejection_reasons),
        headline=headline,
        summary=summary,
        key_drivers=tuple(drivers),
        risk_and_uncertainty=tuple(risk_notes),
        unavailable_inputs=tuple(unavailable),
        evidence_claims=tuple(claims),
        governance_notice=gov_notice,
    )


class DeterministicNarrator:
    """Default offline evidence-grounded narrator."""

    provider_name = "deterministic"

    def generate_raw_narrative(
        self,
        valuation: ValuationResult,
        optimization: OptimizationResult,
        market_data: MarketDataSnapshot,
        policy: PolicyConfig,
    ) -> Dict[str, Any]:
        rep = build_deterministic_narrative(valuation, optimization, market_data, policy)
        return {
            "headline": rep.headline,
            "summary": rep.summary,
            "key_drivers": list(rep.key_drivers),
            "risk_and_uncertainty": list(rep.risk_and_uncertainty),
        }


class OpenAICompatibleNarrator:
    """Optional external LLM narrator reading credentials strictly from environment variables.

    Never used in default offline mode. Its output is always passed through
    ``NarrativeGuard`` before being attached to a ``RebalanceProposal``.
    """

    provider_name = "openai_compatible"

    def __init__(
        self,
        api_key_env: str = "PORTFOLIO_AGENT_LLM_API_KEY",
        base_url_env: str = "PORTFOLIO_AGENT_LLM_BASE_URL",
        model_env: str = "PORTFOLIO_AGENT_LLM_MODEL",
        timeout_seconds: float = 15.0,
    ) -> None:
        self.api_key_env = api_key_env
        self.base_url_env = base_url_env
        self.model_env = model_env
        self.timeout_seconds = timeout_seconds

    def generate_raw_narrative(
        self,
        valuation: ValuationResult,
        optimization: OptimizationResult,
        market_data: MarketDataSnapshot,
        policy: PolicyConfig,
    ) -> Dict[str, Any]:
        api_key = os.environ.get(self.api_key_env, "").strip()
        if not api_key:
            raise RuntimeError(
                f"LLM API key environment variable '{self.api_key_env}' is not set."
            )
        base_url = os.environ.get(
            self.base_url_env, "https://api.openai.com/v1/chat/completions"
        ).strip()
        model = os.environ.get(self.model_env, "gpt-4o-mini").strip()

        # Pass only deterministic computed facts — never credentials or raw secrets.
        facts = {
            "status": optimization.status,
            "portfolio_id": valuation.portfolio_id,
            "as_of_utc": valuation.as_of_utc,
            "nav_gbp": str(valuation.nav_gbp) if valuation.nav_gbp is not None else None,
            "allowed_tickers": [h.ticker for h in valuation.holdings],
            "target_weights_pct": {
                k: f"{v * Decimal('100'):.2f}%" for k, v in optimization.target_weights.items()
            },
            "trades": [
                {
                    "ticker": tr.ticker,
                    "side": tr.side,
                    "trade_gbp": str(tr.trade_gbp),
                    "target_weight_pct": f"{tr.target_weight * Decimal('100'):.2f}%",
                }
                for tr in optimization.trades
            ],
            "issues": [iss.message for iss in valuation.issues],
        }
        payload = {
            "model": model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You summarize deterministic GBP portfolio rebalance calculations. "
                        "Do not invent tickers, alter numbers, or approve execution. "
                        "Return JSON with keys: headline, summary, key_drivers (list), risk_and_uncertainty (list)."
                    ),
                },
                {"role": "user", "content": json.dumps(facts, sort_keys=True)},
            ],
        }
        req = urllib.request.Request(
            base_url,
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        content = body["choices"][0]["message"]["content"]
        return json.loads(content)


class NarrativeGuard:
    """Strict validator ensuring untrusted LLM narratives cannot hallucinate or tamper with results."""

    def __init__(self, weight_claim_tolerance_pct: float = 0.15) -> None:
        self.weight_claim_tolerance_pct = weight_claim_tolerance_pct

    def validate_and_build(
        self,
        raw_candidate: Mapping[str, Any],
        provider_name: str,
        valuation: ValuationResult,
        optimization: OptimizationResult,
        market_data: MarketDataSnapshot,
        policy: PolicyConfig,
    ) -> NarrativeReport:
        reasons: List[str] = []

        if not isinstance(raw_candidate, Mapping):
            reasons.append("INVALID_NARRATIVE_SCHEMA: expected JSON object.")
            return build_deterministic_narrative(
                valuation, optimization, market_data, policy,
                fallback_used=True, rejection_reasons=reasons,
            )

        # Reject any attempt to include optimizer override keys in LLM output
        forbidden_override_keys = {
            "target_weights", "trades", "orders", "approved", "execute",
            "override_weights", "nav_gbp", "approval_status",
        }
        attempted_overrides = sorted(forbidden_override_keys & set(raw_candidate.keys()))
        if attempted_overrides:
            reasons.append(
                f"LLM_ATTEMPTED_OPTIMIZER_OVERRIDE: forbidden keys {attempted_overrides}."
            )

        headline = redact_secrets(str(raw_candidate.get("headline", "")).strip())
        summary = redact_secrets(str(raw_candidate.get("summary", "")).strip())
        drivers_raw = raw_candidate.get("key_drivers", [])
        risks_raw = raw_candidate.get("risk_and_uncertainty", [])

        if not headline or not summary:
            reasons.append("EMPTY_NARRATIVE_FIELDS: headline and summary are required.")
        if not isinstance(drivers_raw, list) or not isinstance(risks_raw, list):
            reasons.append("INVALID_LIST_FIELDS: key_drivers and risk_and_uncertainty must be lists.")
            drivers_list: List[str] = []
            risks_list: List[str] = []
        else:
            drivers_list = [redact_secrets(str(x).strip()) for x in drivers_raw if str(x).strip()]
            risks_list = [redact_secrets(str(x).strip()) for x in risks_raw if str(x).strip()]

        full_text = "\n".join([headline, summary] + drivers_list + risks_list)

        # 1. Forbidden execution-approval or control-bypass phrases
        for pat in _FORBIDDEN_APPROVAL_PATTERNS:
            if pat.search(full_text):
                reasons.append(f"FORBIDDEN_APPROVAL_LANGUAGE: matched '{pat.pattern}'.")

        # 2. Hallucinated holdings / unknown tickers check
        allowed_tickers: Set[str] = {h.ticker for h in valuation.holdings} | set(
            market_data.benchmark.weights.keys()
        )
        # Also allow uppercase tokens appearing verbatim in portfolio/benchmark/policy IDs or issue codes
        known_context_tokens: Set[str] = set(_ALLOWED_ACRONYMS)
        for text_src in (
            valuation.portfolio_id,
            market_data.benchmark.benchmark_id,
            market_data.market_data_id,
            policy.policy_name,
        ):
            known_context_tokens.update(_TICKER_TOKEN_RE.findall(text_src))
        for code in optimization.reason_codes:
            known_context_tokens.update(_TICKER_TOKEN_RE.findall(code))
        for iss in valuation.issues:
            known_context_tokens.update(_TICKER_TOKEN_RE.findall(iss.code))
            known_context_tokens.update(_TICKER_TOKEN_RE.findall(iss.subject))

        found_tokens = set(_TICKER_TOKEN_RE.findall(full_text))
        unknown_tickers = sorted(
            tok for tok in found_tokens
            if tok not in allowed_tickers and tok not in known_context_tokens
        )
        if unknown_tickers:
            reasons.append(f"HALLUCINATED_HOLDINGS_DETECTED: unknown symbols {unknown_tickers}.")

        # 3. Numeric consistency check for ticker-bound percentage claims
        if optimization.status != "BLOCKED":
            for match in _TICKER_PCT_RE.finditer(full_text):
                sym = match.group(1)
                claimed_pct = float(match.group(2))
                if sym in allowed_tickers:
                    valid_pcts: List[float] = []
                    if sym in optimization.current_weights:
                        valid_pcts.append(float(optimization.current_weights[sym]) * 100.0)
                    if sym in optimization.target_weights:
                        valid_pcts.append(float(optimization.target_weights[sym]) * 100.0)
                    if sym in market_data.benchmark.weights:
                        valid_pcts.append(float(market_data.benchmark.weights[sym]) * 100.0)
                    # Also allow absolute weight delta percentage
                    if sym in optimization.current_weights and sym in optimization.target_weights:
                        delta_pct = abs(
                            float(optimization.target_weights[sym] - optimization.current_weights[sym])
                        ) * 100.0
                        valid_pcts.append(delta_pct)
                    if valid_pcts and all(
                        abs(claimed_pct - vp) > self.weight_claim_tolerance_pct
                        for vp in valid_pcts
                    ):
                        reasons.append(
                            f"NUMERIC_MISMATCH_FOR_{sym}: claimed {claimed_pct:.2f}% does not match "
                            f"computed weights {[round(v, 2) for v in valid_pcts]}."
                        )

        # 4. If BLOCKED, narrative must NOT claim trades are proposed or approved
        if optimization.status == "BLOCKED":
            if re.search(r"\b(BUY|SELL)\s+[A-Z0-9_]+\b", full_text):
                reasons.append("BLOCKED_PROPOSAL_CONTAINS_TRADE_RECOMMENDATION.")

        deterministic_baseline = build_deterministic_narrative(
            valuation, optimization, market_data, policy,
            fallback_used=bool(reasons),
            rejection_reasons=reasons,
        )
        if reasons:
            return deterministic_baseline

        # Preserve deterministic evidence claims, unavailable inputs, and governance notice!
        return NarrativeReport(
            provider=provider_name,
            validated=True,
            fallback_used=False,
            rejection_reasons=(),
            headline=headline,
            summary=summary,
            key_drivers=tuple(drivers_list) or deterministic_baseline.key_drivers,
            risk_and_uncertainty=tuple(risks_list) or deterministic_baseline.risk_and_uncertainty,
            unavailable_inputs=deterministic_baseline.unavailable_inputs,
            evidence_claims=deterministic_baseline.evidence_claims,
            governance_notice=deterministic_baseline.governance_notice,
        )
