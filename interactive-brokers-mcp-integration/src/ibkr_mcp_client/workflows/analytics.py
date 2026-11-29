"""Deterministic exact-Decimal portfolio summary, exposure, and concentration analytics."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_EVEN
from typing import Dict, List, Sequence, Tuple

from ibkr_mcp_client.config import RiskPolicyConfig
from ibkr_mcp_client.models import (
    AccountSummary,
    ConcentrationBreach,
    HoldingValuation,
    MarketSnapshotBundle,
    PortfolioAnalyticsReport,
    Position,
    ProvenanceCitation,
    canonical_sha256,
    quantize_money,
    quantize_weight,
)


def _compute_hhi(weights: Sequence[Decimal]) -> Decimal:
    total = sum((w * w for w in weights), Decimal("0"))
    return quantize_weight(total)


def analyze_portfolio(
    account: AccountSummary,
    positions: Sequence[Position],
    positions_citation: ProvenanceCitation,
    positions_as_of_utc: str,
    market: MarketSnapshotBundle,
    policy: RiskPolicyConfig,
    evaluated_at_utc: str,
) -> PortfolioAnalyticsReport:
    """Compute base-currency portfolio valuation, concentration metrics, and policy breaches."""
    base_ccy = account.base_currency
    if market.base_currency != base_ccy:
        raise ValueError(
            f"Base currency mismatch: account uses {base_ccy}, market bundle uses {market.base_currency}."
        )

    raw_valuations: List[Tuple[Position, Decimal, Decimal, Decimal, Decimal, str]] = []
    invested_base = Decimal("0.00")

    for pos in positions:
        if pos.symbol not in market.snapshots:
            raise ValueError(f"Missing market snapshot for held symbol '{pos.symbol}'.")
        snap = market.snapshots[pos.symbol]
        if snap.currency != pos.currency:
            raise ValueError(
                f"Currency mismatch for '{pos.symbol}': position is {pos.currency}, quote is {snap.currency}."
            )
        if pos.currency not in market.fx_rates_to_base:
            raise ValueError(f"Missing FX rate to {base_ccy} for currency '{pos.currency}'.")
        fx = market.fx_rates_to_base[pos.currency]
        mv_local = quantize_money(pos.quantity * snap.last_price)
        mv_base = quantize_money(pos.quantity * snap.last_price * fx)
        cost_base = quantize_money(pos.quantity * pos.average_cost * fx)
        pnl_base = quantize_money(mv_base - cost_base)
        invested_base += mv_base
        raw_valuations.append((pos, snap.last_price, fx, mv_local, mv_base, snap.as_of_utc))
        # pnl_base recalculated cleanly below

    # Cash valued from per-currency breakdown when available, else reported base cash
    if account.cash_balances_by_currency:
        cash_base = Decimal("0.00")
        for ccy, bal in account.cash_balances_by_currency.items():
            if ccy not in market.fx_rates_to_base:
                raise ValueError(f"Missing FX rate to {base_ccy} for cash currency '{ccy}'.")
            cash_base += quantize_money(bal * market.fx_rates_to_base[ccy])
        cash_base = quantize_money(cash_base)
    else:
        cash_base = quantize_money(account.cash_balance)

    nav_base = quantize_money(invested_base + cash_base)
    if nav_base <= 0:
        raise ValueError("Portfolio NAV must be positive for concentration analysis.")

    holdings: List[HoldingValuation] = []
    sector_totals: Dict[str, Decimal] = {}
    region_totals: Dict[str, Decimal] = {}
    currency_totals: Dict[str, Decimal] = {}

    for pos, price_local, fx, mv_local, mv_base, price_ts in raw_valuations:
        cost_base = quantize_money(pos.quantity * pos.average_cost * fx)
        pnl_base = quantize_money(mv_base - cost_base)
        w_nav = quantize_weight(mv_base / nav_base)
        w_inv = quantize_weight(mv_base / invested_base) if invested_base > 0 else Decimal("0.0000")
        holdings.append(
            HoldingValuation(
                symbol=pos.symbol,
                name=pos.name,
                asset_class=pos.asset_class,
                sector=pos.sector,
                region=pos.region,
                currency=pos.currency,
                quantity=pos.quantity,
                price_local=price_local,
                fx_rate_to_base=fx,
                market_value_local=mv_local,
                market_value_base=mv_base,
                weight_of_nav=w_nav,
                weight_of_invested=w_inv,
                unrealized_pnl_base=pnl_base,
                price_as_of_utc=price_ts,
            )
        )
        sector_totals[pos.sector] = sector_totals.get(pos.sector, Decimal("0.00")) + mv_base
        region_totals[pos.region] = region_totals.get(pos.region, Decimal("0.00")) + mv_base
        currency_totals[pos.currency] = currency_totals.get(pos.currency, Decimal("0.00")) + mv_base

    # Add cash currency exposure
    if account.cash_balances_by_currency:
        for ccy, bal in account.cash_balances_by_currency.items():
            ccy_base = quantize_money(bal * market.fx_rates_to_base[ccy])
            currency_totals[ccy] = currency_totals.get(ccy, Decimal("0.00")) + ccy_base
    else:
        currency_totals[base_ccy] = currency_totals.get(base_ccy, Decimal("0.00")) + cash_base

    holdings.sort(key=lambda h: (-h.weight_of_nav, h.symbol))

    cash_weight = quantize_weight(cash_base / nav_base)
    sector_weights = {
        k: quantize_weight(v / nav_base)
        for k, v in sorted(sector_totals.items(), key=lambda kv: (-kv[1], kv[0]))
    }
    region_weights = {
        k: quantize_weight(v / nav_base)
        for k, v in sorted(region_totals.items(), key=lambda kv: (-kv[1], kv[0]))
    }
    currency_weights = {
        k: quantize_weight(v / nav_base)
        for k, v in sorted(currency_totals.items(), key=lambda kv: (-kv[1], kv[0]))
    }

    exact_nav_weights = [h.market_value_base / nav_base for h in holdings]
    exact_inv_weights = [
        (h.market_value_base / invested_base) if invested_base > 0 else Decimal("0")
        for h in holdings
    ]
    hhi_nav_exact = sum((w * w for w in exact_nav_weights), Decimal("0"))
    hhi_nav = quantize_weight(hhi_nav_exact)
    hhi_invested = _compute_hhi(exact_inv_weights)
    effective_holdings_nav = (
        (Decimal("1") / hhi_nav_exact).quantize(Decimal("0.01"), rounding=ROUND_HALF_EVEN)
        if hhi_nav_exact > 0
        else Decimal("0.00")
    )

    top1 = quantize_weight(sum((h.weight_of_nav for h in holdings[:1]), Decimal("0")))
    top3 = quantize_weight(sum((h.weight_of_nav for h in holdings[:3]), Decimal("0")))
    top5 = quantize_weight(sum((h.weight_of_nav for h in holdings[:5]), Decimal("0")))

    breaches = evaluate_concentration_breaches(
        holding_weights={h.symbol: h.weight_of_nav for h in holdings},
        sector_weights=sector_weights,
        cash_weight=cash_weight,
        hhi_nav=hhi_nav,
        policy=policy,
    )

    state_snapshot = {
        "account_id": account.account_id,
        "portfolio_as_of_utc": positions_as_of_utc,
        "market_as_of_utc": market.as_of_utc,
        "cash_base": str(cash_base),
        "holdings": [
            {
                "symbol": h.symbol,
                "quantity": str(h.quantity),
                "price_local": str(h.price_local),
                "fx": str(h.fx_rate_to_base),
            }
            for h in holdings
        ],
    }

    return PortfolioAnalyticsReport(
        account_id=account.account_id,
        base_currency=base_ccy,
        evaluated_at_utc=evaluated_at_utc,
        portfolio_as_of_utc=positions_as_of_utc,
        market_as_of_utc=market.as_of_utc,
        nav_base=nav_base,
        invested_value_base=quantize_money(invested_base),
        cash_value_base=cash_base,
        cash_weight=cash_weight,
        hhi_nav=hhi_nav,
        hhi_invested=hhi_invested,
        effective_holdings_nav=effective_holdings_nav,
        top1_weight=top1,
        top3_weight=top3,
        top5_weight=top5,
        holdings=tuple(holdings),
        sector_weights=sector_weights,
        region_weights=region_weights,
        currency_weights=currency_weights,
        breaches=breaches,
        citations=(account.citation, positions_citation, market.citation),
        state_snapshot_hash=canonical_sha256(state_snapshot),
    )


def evaluate_concentration_breaches(
    holding_weights: Dict[str, Decimal],
    sector_weights: Dict[str, Decimal],
    cash_weight: Decimal,
    hhi_nav: Decimal,
    policy: RiskPolicyConfig,
) -> Tuple[ConcentrationBreach, ...]:
    """Check single-name, sector, HHI, and cash buffer concentration limits."""
    breaches: List[ConcentrationBreach] = []

    for sym, weight in sorted(holding_weights.items()):
        if weight > policy.max_single_name_weight:
            breaches.append(
                ConcentrationBreach(
                    rule_id="SINGLE_NAME_CONCENTRATION",
                    subject=sym,
                    observed_value=weight,
                    limit_value=policy.max_single_name_weight,
                    severity="HIGH",
                    message=(
                        f"Holding {sym} weight {weight * 100:.2f}% exceeds "
                        f"max single-name limit {policy.max_single_name_weight * 100:.2f}%."
                    ),
                )
            )

    for sector, weight in sorted(sector_weights.items()):
        if weight > policy.max_sector_weight:
            breaches.append(
                ConcentrationBreach(
                    rule_id="SECTOR_CONCENTRATION",
                    subject=sector,
                    observed_value=weight,
                    limit_value=policy.max_sector_weight,
                    severity="HIGH",
                    message=(
                        f"Sector '{sector}' weight {weight * 100:.2f}% exceeds "
                        f"max sector limit {policy.max_sector_weight * 100:.2f}%."
                    ),
                )
            )

    if hhi_nav > policy.max_hhi:
        breaches.append(
            ConcentrationBreach(
                rule_id="PORTFOLIO_HHI",
                subject="PORTFOLIO",
                observed_value=hhi_nav,
                limit_value=policy.max_hhi,
                severity="MEDIUM",
                message=(
                    f"Portfolio HHI {hhi_nav:.4f} exceeds max HHI threshold {policy.max_hhi:.4f}."
                ),
            )
        )

    if cash_weight < policy.min_cash_weight:
        breaches.append(
            ConcentrationBreach(
                rule_id="CASH_BUFFER_LOW",
                subject="CASH",
                observed_value=cash_weight,
                limit_value=policy.min_cash_weight,
                severity="MEDIUM",
                message=(
                    f"Cash buffer {cash_weight * 100:.2f}% is below "
                    f"minimum cash reserve {policy.min_cash_weight * 100:.2f}%."
                ),
            )
        )

    return tuple(breaches)
