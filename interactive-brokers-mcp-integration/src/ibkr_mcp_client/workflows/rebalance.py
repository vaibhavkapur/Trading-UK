"""Local paper-only rebalance proposal generator with policy review, staleness, and reconciliation controls."""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_UP
from typing import Dict, List, Optional, Sequence, Tuple

from ibkr_mcp_client.audit import AuditRecorder
from ibkr_mcp_client.config import AppConfig
from ibkr_mcp_client.models import (
    ApprovalStatus,
    MarketSnapshotBundle,
    OrderIntentMode,
    PaperOrderLeg,
    PaperRebalanceProposal,
    PolicyCheckOutcome,
    PortfolioAnalyticsReport,
    ProvenanceCitation,
    canonical_sha256,
    parse_utc_timestamp,
    quantize_money,
    quantize_weight,
)
from ibkr_mcp_client.workflows.analytics import evaluate_concentration_breaches


class PolicyViolationError(PermissionError):
    """Raised when a caller attempts live execution or model-controlled approval."""


class ReconciliationRequiredError(RuntimeError):
    """Raised when portfolio state changed before retrying an ambiguous proposal."""


def _whole_shares_ceil(notional_base: Decimal, unit_price_base: Decimal) -> Decimal:
    return (notional_base / unit_price_base).to_integral_value(rounding=ROUND_UP)


def _whole_shares_floor(notional_base: Decimal, unit_price_base: Decimal) -> Decimal:
    return (notional_base / unit_price_base).to_integral_value(rounding=ROUND_DOWN)


def generate_paper_rebalance_proposal(
    report: PortfolioAnalyticsReport,
    market: MarketSnapshotBundle,
    config: AppConfig,
    audit: AuditRecorder,
    requested_intent_mode: str = OrderIntentMode.PAPER_PROPOSAL_ONLY.value,
    model_approved: bool = False,
    expected_reconciliation_hash: Optional[str] = None,
    extra_citations: Sequence[ProvenanceCitation] = (),
) -> PaperRebalanceProposal:
    """Create a deterministic, policy-checked PAPER-ONLY rebalance proposal with cited inputs.

    Never submits orders to any broker or MCP tool. Always requires human review.
    """
    policy = config.risk_policy

    # Hard guard 1: no live order intent permitted anywhere
    if requested_intent_mode != OrderIntentMode.PAPER_PROPOSAL_ONLY.value:
        audit.record(
            "policy.live_intent_blocked",
            "rejected",
            {"requested_intent_mode": requested_intent_mode},
            timestamp_utc=report.evaluated_at_utc,
        )
        raise PolicyViolationError(
            f"Requested intent mode '{requested_intent_mode}' rejected: only PAPER_PROPOSAL_ONLY is allowed."
        )

    # Hard guard 2: no model-controlled approval
    if model_approved:
        audit.record(
            "policy.model_approval_blocked",
            "rejected",
            {"model_approved": True},
            timestamp_utc=report.evaluated_at_utc,
        )
        raise PolicyViolationError(
            "Model-controlled approval is prohibited; all paper proposals require explicit human review."
        )

    # Hard guard 3: reconciliation before ambiguous retry
    if expected_reconciliation_hash is not None and expected_reconciliation_hash != report.state_snapshot_hash:
        audit.record(
            "policy.reconciliation_mismatch",
            "blocked",
            {
                "expected_hash": expected_reconciliation_hash,
                "observed_hash": report.state_snapshot_hash,
            },
            timestamp_utc=report.evaluated_at_utc,
        )
        raise ReconciliationRequiredError(
            "Portfolio state snapshot hash changed since prior attempt; reconcile positions and prices before retrying."
        )

    nav = report.nav_base
    max_single_value = quantize_money(nav * policy.max_single_name_weight)
    min_cash_value = quantize_money(nav * policy.min_cash_weight)

    # Mutable simulation state (exact Decimal)
    sim_qty: Dict[str, Decimal] = {h.symbol: h.quantity for h in report.holdings}
    sim_sector: Dict[str, str] = {h.symbol: h.sector for h in report.holdings}
    sim_cash = report.cash_value_base
    legs: List[PaperOrderLeg] = []
    notes: List[str] = [
        "LOCAL PAPER-ONLY PROPOSAL: Not transmitted to IBKR; requires human review and manual execution.",
    ]

    # Step 1: Trim any single-name concentration breaches
    for h in report.holdings:
        if h.weight_of_nav > policy.max_single_name_weight:
            excess_base = quantize_money(h.market_value_base - max_single_value)
            unit_price_base = h.price_local * h.fx_rate_to_base
            shares_to_sell = min(_whole_shares_ceil(excess_base, unit_price_base), sim_qty[h.symbol])
            if shares_to_sell > 0:
                notional_base = quantize_money(shares_to_sell * unit_price_base)
                sim_qty[h.symbol] -= shares_to_sell
                sim_cash = quantize_money(sim_cash + notional_base)
                legs.append(
                    PaperOrderLeg(
                        symbol=h.symbol,
                        side="SELL",
                        quantity=shares_to_sell,
                        currency=h.currency,
                        reference_price_local=h.price_local,
                        fx_rate_to_base=h.fx_rate_to_base,
                        estimated_notional_base=notional_base,
                        rationale=(
                            f"Trim {h.symbol} from {h.weight_of_nav * 100:.2f}% to <= "
                            f"{policy.max_single_name_weight * 100:.2f}% single-name limit."
                        ),
                    )
                )

    # Step 2: Check if any sector still breaches max_sector_weight after single-name trims
    def _current_sector_values() -> Dict[str, Decimal]:
        totals: Dict[str, Decimal] = {}
        for sym, qty in sim_qty.items():
            if qty <= 0:
                continue
            snap = market.snapshots[sym]
            fx = market.fx_rates_to_base[snap.currency]
            mv = quantize_money(qty * snap.last_price * fx)
            sec = sim_sector.get(sym, "Broad Equity ETF")
            totals[sec] = totals.get(sec, Decimal("0.00")) + mv
        return totals

    sector_values = _current_sector_values()
    max_sector_value = quantize_money(nav * policy.max_sector_weight)
    for sec, sec_val in sorted(sector_values.items()):
        if sec_val > max_sector_value:
            excess_sec = quantize_money(sec_val - max_sector_value)
            # Trim largest remaining holding(s) in that sector
            sec_syms = [
                s for s, q in sim_qty.items() if q > 0 and sim_sector.get(s) == sec
            ]
            sec_syms.sort(
                key=lambda s: (
                    -(sim_qty[s] * market.snapshots[s].last_price * market.fx_rates_to_base[market.snapshots[s].currency]),
                    s,
                )
            )
            for sym in sec_syms:
                if excess_sec <= 0:
                    break
                snap = market.snapshots[sym]
                fx = market.fx_rates_to_base[snap.currency]
                unit_base = snap.last_price * fx
                shares_to_sell = min(_whole_shares_ceil(excess_sec, unit_base), sim_qty[sym])
                if shares_to_sell > 0:
                    notional = quantize_money(shares_to_sell * unit_base)
                    sim_qty[sym] -= shares_to_sell
                    sim_cash = quantize_money(sim_cash + notional)
                    excess_sec = quantize_money(excess_sec - notional)
                    legs.append(
                        PaperOrderLeg(
                            symbol=sym,
                            side="SELL",
                            quantity=shares_to_sell,
                            currency=snap.currency,
                            reference_price_local=snap.last_price,
                            fx_rate_to_base=fx,
                            estimated_notional_base=notional,
                            rationale=(
                                f"Trim {sym} to reduce sector '{sec}' below "
                                f"{policy.max_sector_weight * 100:.2f}% sector limit."
                            ),
                        )
                    )

    # Step 3: Reallocate excess cash above min_cash_weight into diversified ETF sleeves
    target_cash = max(min_cash_value, report.cash_value_base)
    available_to_invest = quantize_money(sim_cash - target_cash)

    # Candidate diversifiers: primary diversifier_symbol first, then other ETFs/symbols in allowed list
    candidate_buys: List[str] = []
    if policy.diversifier_symbol in market.snapshots:
        candidate_buys.append(policy.diversifier_symbol)
    for sym in policy.allowed_rebalance_symbols:
        if sym not in candidate_buys and sym in market.snapshots and sym not in {l.symbol for l in legs}:
            # Prefer ETFs or non-held UK/global diversifiers
            if sym.endswith(".L") and sym not in sim_qty:
                candidate_buys.append(sym)

    for sym in candidate_buys:
        if available_to_invest <= 0:
            break
        snap = market.snapshots[sym]
        fx = market.fx_rates_to_base[snap.currency]
        unit_base = snap.last_price * fx
        current_qty = sim_qty.get(sym, Decimal("0"))
        current_val = quantize_money(current_qty * unit_base)
        room_to_cap = quantize_money(max_single_value - current_val)
        if room_to_cap <= 0:
            continue
        alloc_base = min(available_to_invest, room_to_cap, policy.max_single_order_notional_gbp)
        shares_to_buy = _whole_shares_floor(alloc_base, unit_base)
        if shares_to_buy > 0:
            notional = quantize_money(shares_to_buy * unit_base)
            sim_qty[sym] = current_qty + shares_to_buy
            sim_sector.setdefault(sym, "Broad Equity ETF")
            sim_cash = quantize_money(sim_cash - notional)
            available_to_invest = quantize_money(available_to_invest - notional)
            legs.append(
                PaperOrderLeg(
                    symbol=sym,
                    side="BUY",
                    quantity=shares_to_buy,
                    currency=snap.currency,
                    reference_price_local=snap.last_price,
                    fx_rate_to_base=fx,
                    estimated_notional_base=notional,
                    rationale=(
                        f"Reallocate trim proceeds into diversified sleeve {sym} while staying "
                        f"within {policy.max_single_name_weight * 100:.2f}% cap."
                    ),
                )
            )

    # Step 4: Compute post-trade portfolio metrics
    post_weights: Dict[str, Decimal] = {}
    post_sector_totals: Dict[str, Decimal] = {}
    exact_post_weights: List[Decimal] = []
    for sym, qty in sorted(sim_qty.items()):
        if qty <= 0:
            continue
        snap = market.snapshots[sym]
        fx = market.fx_rates_to_base[snap.currency]
        mv = quantize_money(qty * snap.last_price * fx)
        post_weights[sym] = quantize_weight(mv / nav)
        exact_post_weights.append(mv / nav)
        sec = sim_sector.get(sym, "Broad Equity ETF")
        post_sector_totals[sec] = post_sector_totals.get(sec, Decimal("0.00")) + mv

    post_sector_weights = {
        k: quantize_weight(v / nav) for k, v in sorted(post_sector_totals.items())
    }
    post_cash_weight = quantize_weight(sim_cash / nav)
    post_hhi_nav = quantize_weight(sum((w * w for w in exact_post_weights), Decimal("0")))
    post_breaches = evaluate_concentration_breaches(
        holding_weights=post_weights,
        sector_weights=post_sector_weights,
        cash_weight=post_cash_weight,
        hhi_nav=post_hhi_nav,
        policy=policy,
    )

    total_sell = quantize_money(sum((l.estimated_notional_base for l in legs if l.side == "SELL"), Decimal("0.00")))
    total_buy = quantize_money(sum((l.estimated_notional_base for l in legs if l.side == "BUY"), Decimal("0.00")))
    turnover_weight = quantize_weight(max(total_sell, total_buy) / nav)

    # Step 5: Independent Policy Review Gate
    checks = _run_policy_checks(
        report=report,
        market=market,
        legs=legs,
        turnover_weight=turnover_weight,
        post_breaches=post_breaches,
        config=config,
    )
    policy_passed = all(c.passed for c in checks)
    approval_status = (
        ApprovalStatus.PENDING_HUMAN_REVIEW if policy_passed else ApprovalStatus.REJECTED_BY_POLICY
    )
    if not policy_passed:
        failed_ids = [c.check_id for c in checks if not c.passed]
        notes.append(f"Policy review FAILED on checks: {', '.join(failed_ids)}. Proposal blocked.")

    all_citations = tuple(list(report.citations) + list(extra_citations))
    idempotency_payload = {
        "account_id": report.account_id,
        "config_version": config.config_version,
        "reconciliation_snapshot_hash": report.state_snapshot_hash,
        "legs": [(l.symbol, l.side, str(l.quantity)) for l in legs],
    }
    idempotency_key = f"idem-{canonical_sha256(idempotency_payload)[:16]}"
    proposal_id = f"prop-{canonical_sha256({'corr': audit.correlation_id, 'idem': idempotency_key})[:12]}"

    proposal = PaperRebalanceProposal(
        proposal_id=proposal_id,
        idempotency_key=idempotency_key,
        correlation_id=audit.correlation_id,
        config_version=config.config_version,
        account_id=report.account_id,
        base_currency=report.base_currency,
        created_at_utc=report.evaluated_at_utc,
        intent_mode=OrderIntentMode.PAPER_PROPOSAL_ONLY,
        approval_status=approval_status,
        model_approved=False,
        reconciliation_snapshot_hash=report.state_snapshot_hash,
        legs=tuple(legs) if policy_passed else (),
        total_sell_notional_base=total_sell if policy_passed else Decimal("0.00"),
        total_buy_notional_base=total_buy if policy_passed else Decimal("0.00"),
        estimated_turnover_weight=turnover_weight if policy_passed else Decimal("0.0000"),
        post_trade_weights=post_weights,
        post_trade_sector_weights=post_sector_weights,
        post_trade_cash_weight=post_cash_weight,
        post_trade_hhi_nav=post_hhi_nav,
        post_trade_breaches=post_breaches,
        policy_checks=tuple(checks),
        policy_passed=policy_passed,
        citations=all_citations,
        notes=tuple(notes),
    )

    audit.record(
        "workflow.paper_rebalance_proposal",
        "pending_human_review" if policy_passed else "rejected_by_policy",
        {
            "proposal_id": proposal.proposal_id,
            "idempotency_key": proposal.idempotency_key,
            "reconciliation_snapshot_hash": proposal.reconciliation_snapshot_hash,
            "leg_count": len(proposal.legs),
            "policy_passed": policy_passed,
            "failed_checks": [c.check_id for c in checks if not c.passed],
        },
        timestamp_utc=report.evaluated_at_utc,
    )
    return proposal


def _run_policy_checks(
    report: PortfolioAnalyticsReport,
    market: MarketSnapshotBundle,
    legs: Sequence[PaperOrderLeg],
    turnover_weight: Decimal,
    post_breaches: Sequence,
    config: AppConfig,
) -> List[PolicyCheckOutcome]:
    policy = config.risk_policy
    eval_dt = parse_utc_timestamp(report.evaluated_at_utc)
    checks: List[PolicyCheckOutcome] = []

    # 1. Paper-only & no-live-order policy check
    paper_ok = policy.paper_only and not policy.allow_live_orders and all(
        l.intent_mode == OrderIntentMode.PAPER_PROPOSAL_ONLY for l in legs
    )
    checks.append(
        PolicyCheckOutcome(
            check_id="paper_only_intent_check",
            passed=paper_ok,
            detail="All legs strictly PAPER_PROPOSAL_ONLY; live order execution disabled.",
        )
    )

    # 2. No model-controlled approval
    checks.append(
        PolicyCheckOutcome(
            check_id="no_model_approval_check",
            passed=not policy.allow_model_approval,
            detail="Model-controlled approval disabled; requires explicit human review.",
        )
    )

    # 3. Freshness / stale-data check across portfolio and all market snapshots
    max_age = policy.max_data_age_seconds
    stale_details: List[str] = []
    port_age = (eval_dt - parse_utc_timestamp(report.portfolio_as_of_utc)).total_seconds()
    if port_age > max_age or port_age < -5:
        stale_details.append(f"portfolio age={port_age:.0f}s (limit {max_age}s)")
    bundle_age = (eval_dt - parse_utc_timestamp(market.as_of_utc)).total_seconds()
    if bundle_age > max_age or bundle_age < -5:
        stale_details.append(f"market_bundle age={bundle_age:.0f}s (limit {max_age}s)")
    for sym, snap in sorted(market.snapshots.items()):
        snap_age = (eval_dt - parse_utc_timestamp(snap.as_of_utc)).total_seconds()
        if snap_age > max_age or snap_age < -5:
            stale_details.append(f"{sym} age={snap_age:.0f}s (limit {max_age}s)")
    checks.append(
        PolicyCheckOutcome(
            check_id="freshness_check",
            passed=len(stale_details) == 0,
            detail="All inputs fresh within stale-data limit."
            if not stale_details
            else f"Stale data detected: {'; '.join(stale_details[:4])}",
        )
    )

    # 4. Allowed symbols & currencies
    bad_syms = [l.symbol for l in legs if l.symbol not in policy.allowed_rebalance_symbols]
    bad_ccys = [l.currency for l in legs if l.currency not in policy.allowed_currencies]
    checks.append(
        PolicyCheckOutcome(
            check_id="allowed_instruments_check",
            passed=not bad_syms and not bad_ccys,
            detail="All proposed legs use allowlisted instruments and currencies."
            if (not bad_syms and not bad_ccys)
            else f"Disallowed symbols={bad_syms}, currencies={bad_ccys}.",
        )
    )

    # 5. Single-order notional cap
    oversized = [
        f"{l.symbol}={l.estimated_notional_base} {report.base_currency}"
        for l in legs
        if l.estimated_notional_base > policy.max_single_order_notional_gbp
    ]
    checks.append(
        PolicyCheckOutcome(
            check_id="single_order_notional_limit_check",
            passed=len(oversized) == 0,
            detail=f"All legs <= {policy.max_single_order_notional_gbp} {report.base_currency}."
            if not oversized
            else f"Legs exceed single-order limit: {', '.join(oversized)}.",
        )
    )

    # 6. Total turnover cap
    turnover_ok = turnover_weight <= policy.max_total_turnover_weight
    checks.append(
        PolicyCheckOutcome(
            check_id="total_turnover_limit_check",
            passed=turnover_ok,
            detail=f"Estimated one-way turnover {turnover_weight * 100:.2f}% <= {policy.max_total_turnover_weight * 100:.2f}% limit.",
        )
    )

    # 7. Post-trade concentration compliance
    checks.append(
        PolicyCheckOutcome(
            check_id="post_trade_concentration_check",
            passed=len(post_breaches) == 0,
            detail="Post-trade portfolio clears all single-name, sector, HHI, and cash checks."
            if not post_breaches
            else f"Remaining post-trade breaches: {[b.rule_id + ':' + b.subject for b in post_breaches]}.",
        )
    )

    # 8. Reconciliation snapshot present
    checks.append(
        PolicyCheckOutcome(
            check_id="reconciliation_snapshot_check",
            passed=bool(report.state_snapshot_hash),
            detail=f"Bound to state snapshot hash {report.state_snapshot_hash[:16]}...",
        )
    )

    return checks
