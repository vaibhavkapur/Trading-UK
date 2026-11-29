"""Portfolio exposure, concentration, leverage, factor, and reconciliation analytics."""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from typing import Callable, Dict, List, Tuple

from .models import (
    ExposureSummary,
    GroupExposure,
    SingleNameConcentration,
    ValuationSnapshot,
    ValuedPosition,
    round_money,
)


def _aggregate_groups(
    items: List[Tuple[str, Decimal]],
    nav_gbp: Decimal,
) -> Tuple[GroupExposure, ...]:
    longs: Dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    shorts: Dict[str, Decimal] = defaultdict(lambda: Decimal("0.00"))
    groups = set()

    for key, val in items:
        groups.add(key)
        if val >= Decimal("0"):
            longs[key] += val
        else:
            shorts[key] += val

    nav_float = float(nav_gbp)
    result: List[GroupExposure] = []
    for grp in sorted(groups):
        l_val = round_money(longs[grp])
        s_val = round_money(shorts[grp])
        gross = round_money(l_val + abs(s_val))
        net = round_money(l_val + s_val)
        result.append(
            GroupExposure(
                group=grp,
                long_gbp=l_val,
                short_gbp=s_val,
                gross_gbp=gross,
                net_gbp=net,
                gross_pct_nav=(float(gross) / nav_float) if nav_float != 0.0 else 0.0,
                net_pct_nav=(float(net) / nav_float) if nav_float != 0.0 else 0.0,
            )
        )
    result.sort(key=lambda g: abs(g.gross_gbp), reverse=True)
    return tuple(result)


def compute_exposure_summary(snapshot: ValuationSnapshot) -> ExposureSummary:
    """Compute gross/net, leverage, asset/currency/sector/factor exposures and reconcile to GBP NAV."""
    nav_gbp = snapshot.nav_gbp
    if nav_gbp <= Decimal("0"):
        raise ValueError(f"Portfolio NAV must be strictly positive for exposure ratios; got {nav_gbp}")
    nav_float = float(nav_gbp)

    long_gbp = Decimal("0.00")
    short_gbp = Decimal("0.00")
    delta_gross_gbp = Decimal("0.00")
    delta_net_gbp = Decimal("0.00")

    for vp in snapshot.valued_positions:
        mv = vp.market_value_gbp
        if mv >= Decimal("0"):
            long_gbp += mv
        else:
            short_gbp += mv
        delta_gross_gbp += abs(vp.delta_exposure_gbp)
        delta_net_gbp += vp.delta_exposure_gbp

    long_gbp = round_money(long_gbp)
    short_gbp = round_money(short_gbp)
    gross_gbp = round_money(long_gbp + abs(short_gbp))
    net_gbp = round_money(long_gbp + short_gbp)
    delta_gross_gbp = round_money(delta_gross_gbp)
    delta_net_gbp = round_money(delta_net_gbp)

    # Group breakdowns (positions)
    by_asset_class = _aggregate_groups(
        [(vp.position.asset_class, vp.market_value_gbp) for vp in snapshot.valued_positions],
        nav_gbp,
    )
    by_sector = _aggregate_groups(
        [(vp.position.sector, vp.market_value_gbp) for vp in snapshot.valued_positions],
        nav_gbp,
    )
    by_region = _aggregate_groups(
        [(vp.position.region, vp.market_value_gbp) for vp in snapshot.valued_positions],
        nav_gbp,
    )
    by_strategy_book = _aggregate_groups(
        [(vp.position.strategy_book, vp.market_value_gbp) for vp in snapshot.valued_positions],
        nav_gbp,
    )

    # Currency exposure includes BOTH positions and cash balances to reflect true FX economic exposure
    currency_items: List[Tuple[str, Decimal]] = [
        (vp.position.currency, vp.market_value_gbp) for vp in snapshot.valued_positions
    ]
    currency_items.extend((vc.currency, vc.gbp_value) for vc in snapshot.valued_cash)
    by_currency = _aggregate_groups(currency_items, nav_gbp)

    non_gbp_net = Decimal("0.00")
    for grp in by_currency:
        if grp.group != snapshot.base_currency:
            non_gbp_net += grp.net_gbp
    non_gbp_net = round_money(non_gbp_net)

    # Factor exposures (GBP sensitivity for 100% factor move on equity factors; DV01 per +1bp for rate factors)
    factor_exposures: Dict[str, float] = defaultdict(float)
    dv01_gbp: Dict[str, float] = defaultdict(float)
    for vp in snapshot.valued_positions:
        # Use delta-adjusted exposure for equity/option factor sensitivities so hedges show economically
        base_exp = float(vp.delta_exposure_gbp)
        mv_float = float(vp.market_value_gbp)
        for factor_name, beta in vp.quote.factor_betas.items():
            if factor_name.endswith("_BP"):
                # beta is price return per +1bp (e.g., -modified_duration / 10000)
                dv01_gbp[factor_name] += mv_float * beta
            else:
                if vp.position.is_nonlinear:
                    # delta_exposure_gbp already carries signed delta * underlying exposure; apply |beta|
                    factor_exposures[factor_name] += base_exp * abs(beta)
                else:
                    factor_exposures[factor_name] += mv_float * beta

    # Single-name concentration and Herfindahl-Hirschman Index (HHI) on gross position weights
    gross_float = float(gross_gbp)
    concentrations: List[SingleNameConcentration] = []
    hhi = 0.0
    max_single_pct = 0.0
    max_equity_pct = 0.0

    for vp in snapshot.valued_positions:
        abs_mv = abs(vp.market_value_gbp)
        pct_nav = float(vp.market_value_gbp) / nav_float
        abs_pct_nav = float(abs_mv) / nav_float
        pct_gross = (float(abs_mv) / gross_float) if gross_float > 0.0 else 0.0
        hhi += pct_gross ** 2
        if abs_pct_nav > max_single_pct:
            max_single_pct = abs_pct_nav
        if vp.position.asset_class == "equity" and abs_pct_nav > max_equity_pct:
            max_equity_pct = abs_pct_nav
        concentrations.append(
            SingleNameConcentration(
                instrument_id=vp.position.instrument_id,
                name=vp.position.name,
                asset_class=vp.position.asset_class,
                market_value_gbp=vp.market_value_gbp,
                abs_exposure_gbp=abs_mv,
                pct_nav=pct_nav,
                abs_pct_nav=abs_pct_nav,
                pct_gross=pct_gross,
            )
        )

    concentrations.sort(key=lambda c: c.abs_exposure_gbp, reverse=True)
    top_5_gross_pct = sum(c.pct_gross for c in concentrations[:5])

    # Explicit reconciliation invariants
    sum_pos_mv = round_money(sum((vp.market_value_gbp for vp in snapshot.valued_positions), Decimal("0.00")))
    sum_cash = round_money(sum((vc.gbp_value for vc in snapshot.valued_cash), Decimal("0.00")))
    reconciled_nav = round_money(sum_pos_mv + sum_cash)
    recon_nav_diff = round_money(reconciled_nav - nav_gbp)

    sum_asset_gross = round_money(sum((g.gross_gbp for g in by_asset_class), Decimal("0.00")))
    sum_asset_net = round_money(sum((g.net_gbp for g in by_asset_class), Decimal("0.00")))
    recon_gross_diff = round_money(sum_asset_gross - gross_gbp)
    recon_net_diff = round_money(sum_asset_net - net_gbp)

    return ExposureSummary(
        nav_gbp=nav_gbp,
        total_cash_gbp=snapshot.total_cash_gbp,
        total_positions_mv_gbp=snapshot.total_positions_mv_gbp,
        long_exposure_gbp=long_gbp,
        short_exposure_gbp=short_gbp,
        gross_exposure_gbp=gross_gbp,
        net_exposure_gbp=net_gbp,
        delta_adjusted_gross_gbp=delta_gross_gbp,
        delta_adjusted_net_gbp=delta_net_gbp,
        gross_leverage=float(gross_gbp) / nav_float,
        net_leverage=float(net_gbp) / nav_float,
        abs_net_exposure_pct_nav=abs(float(net_gbp)) / nav_float,
        by_asset_class=by_asset_class,
        by_currency=by_currency,
        by_sector=by_sector,
        by_region=by_region,
        by_strategy_book=by_strategy_book,
        factor_exposures_gbp={k: round(v, 2) for k, v in sorted(factor_exposures.items())},
        dv01_gbp={k: round(v, 2) for k, v in sorted(dv01_gbp.items())},
        single_name_concentrations=tuple(concentrations),
        max_single_name_pct_nav=max_single_pct,
        max_single_name_equity_pct_nav=max_equity_pct,
        hhi_gross=hhi,
        top_5_gross_pct=top_5_gross_pct,
        non_gbp_net_exposure_gbp=non_gbp_net,
        abs_non_gbp_net_pct_nav=abs(float(non_gbp_net)) / nav_float,
        reconciliation_nav_diff_gbp=recon_nav_diff,
        reconciliation_gross_diff_gbp=recon_gross_diff,
        reconciliation_net_diff_gbp=recon_net_diff,
    )
