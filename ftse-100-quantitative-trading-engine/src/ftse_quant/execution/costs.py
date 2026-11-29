"""Configurable UK equity transaction cost calculator using exact Decimal math.

Models:
- Asymmetric half-spread slippage applied to the reference open price
- Broker commission (bps + minimum fee in GBP)
- UK Stamp Duty Reserve Tax (SDRT, default 0.50% on qualifying UK equity buys)
- Panel on Takeovers and Mergers (PTM) levy (GBP 1.00 on trades > GBP 10,000)
"""

from __future__ import annotations

from decimal import Decimal
from typing import Tuple

from ftse_quant.config import CostConfig
from ftse_quant.models import (
    BPS_DIVISOR,
    CostBreakdown,
    Side,
    quantize_money,
    quantize_price,
)


def calculate_execution_costs(
    side: Side,
    quantity: int,
    reference_open_price: Decimal,
    sdrt_eligible: bool,
    config: CostConfig,
    is_delisting_settlement: bool = False,
) -> Tuple[Decimal, Decimal, CostBreakdown]:
    """Return ``(fill_price, gross_notional, cost_breakdown)`` in exact GBP Decimal.

    For forced cash delisting settlements, half-spread and SDRT do not apply.
    """
    if quantity <= 0:
        raise ValueError(f"Quantity must be positive, got {quantity}.")
    if reference_open_price <= Decimal("0"):
        raise ValueError(f"Reference price must be positive, got {reference_open_price}.")

    if is_delisting_settlement:
        fill_price = quantize_price(reference_open_price)
        gross_notional = quantize_money(fill_price * Decimal(quantity))
        return (
            fill_price,
            gross_notional,
            CostBreakdown(
                spread_cost=Decimal("0.00"),
                commission=Decimal("0.00"),
                sdrt_tax=Decimal("0.00"),
                ptm_levy=Decimal("0.00"),
            ),
        )

    spread_mult = config.half_spread_bps / BPS_DIVISOR
    if side == Side.BUY:
        fill_price = quantize_price(reference_open_price * (Decimal("1") + spread_mult))
    else:
        fill_price = quantize_price(reference_open_price * (Decimal("1") - spread_mult))
        if fill_price <= Decimal("0"):
            fill_price = Decimal("0.0001")

    gross_notional = quantize_money(fill_price * Decimal(quantity))
    ref_notional = quantize_money(reference_open_price * Decimal(quantity))
    spread_cost = quantize_money(abs(gross_notional - ref_notional))

    if config.commission_bps > Decimal("0") or config.min_commission_gbp > Decimal("0"):
        pct_comm = gross_notional * (config.commission_bps / BPS_DIVISOR)
        commission = quantize_money(max(config.min_commission_gbp, pct_comm))
    else:
        commission = Decimal("0.00")

    if side == Side.BUY and sdrt_eligible and config.sdrt_bps > Decimal("0"):
        sdrt_tax = quantize_money(gross_notional * (config.sdrt_bps / BPS_DIVISOR))
    else:
        sdrt_tax = Decimal("0.00")

    if config.ptm_levy_gbp > Decimal("0") and gross_notional > config.ptm_threshold_gbp:
        ptm_levy = quantize_money(config.ptm_levy_gbp)
    else:
        ptm_levy = Decimal("0.00")

    return (
        fill_price,
        gross_notional,
        CostBreakdown(
            spread_cost=spread_cost,
            commission=commission,
            sdrt_tax=sdrt_tax,
            ptm_levy=ptm_levy,
        ),
    )
