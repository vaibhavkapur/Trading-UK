"""Instrument-specific CFD and spread-bet exposure, margin, stop-risk, and P&L model."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Dict, Iterable, Optional

from .errors import EngineError
from .types import (
    Direction,
    ExposureBreakdown,
    Instrument,
    MarginFactorUnit,
    Position,
    PositionStatus,
    quantize_money,
)


@dataclass(frozen=True)
class PortfolioExposureSummary:
    account_currency: str
    open_position_count: int
    total_gross_notional_gbp: Decimal
    total_margin_gbp: Decimal
    total_stop_risk_gbp: Decimal
    by_epic_notional_gbp: Dict[str, Decimal]


class ExposureCalculator:
    """Exact-decimal exposure, margin, and P&L calculator for IG CFDs and spread bets.

    Quote convention (matching IG REST API):
      - All instrument prices are in IG quote points/pips (e.g. GBP/USD quoted as
        ``12750.0`` with ``scaling_factor = 10000`` and ``value_of_one_pip = 1.00 USD``
        for Mini CFD or ``1.00 GBP`` for Spread Bet; FTSE 100 quoted as ``8250.0`` with
        ``scaling_factor = 1`` and ``value_of_one_pip = 10.00 GBP`` for Cash CFD or
        ``1.00 GBP`` for Daily Funded Spread Bet).
      - ``notional_quote_ccy = size * value_of_one_pip * reference_price``
      - ``notional_account_ccy = notional_quote_ccy * fx_rate(quote_ccy -> account_ccy)``
      - ``margin_account_ccy``:
          * PERCENTAGE: ``notional_account_ccy * margin_factor / 100``
          * POINTS: ``size * value_of_one_pip * margin_factor * fx_rate``
      - ``stop_risk_account_ccy = size * value_of_one_pip * stop_distance_points * fx_rate``
    """

    def __init__(
        self,
        fx_rates_to_account: Dict[str, Decimal],
        account_currency: str = "GBP",
    ) -> None:
        self.account_currency = account_currency.upper()
        self.fx_rates = {k.upper(): Decimal(str(v)) for k, v in fx_rates_to_account.items()}
        self.fx_rates.setdefault(self.account_currency, Decimal("1.000000"))

    def fx_rate(self, currency_code: str) -> Decimal:
        ccy = currency_code.upper()
        if ccy not in self.fx_rates:
            raise EngineError(
                f"No FX conversion rate configured for {ccy!r} -> {self.account_currency!r}"
            )
        rate = self.fx_rates[ccy]
        if rate <= Decimal("0"):
            raise EngineError(f"FX rate for {ccy!r} must be positive, got {rate}")
        return rate

    def calculate_exposure(
        self,
        instrument: Instrument,
        direction: Direction,
        size: Decimal,
        reference_price: Decimal,
        stop_level: Optional[Decimal] = None,
    ) -> ExposureBreakdown:
        rate = self.fx_rate(instrument.currency_code)
        notional_quote = quantize_money(size * instrument.value_of_one_pip * reference_price)
        notional_account = quantize_money(notional_quote * rate)

        if instrument.margin_factor_unit is MarginFactorUnit.PERCENTAGE:
            margin_account = quantize_money(
                notional_account * instrument.margin_factor / Decimal("100")
            )
        else:
            margin_quote = size * instrument.value_of_one_pip * instrument.margin_factor
            margin_account = quantize_money(margin_quote * rate)

        stop_distance: Optional[Decimal] = None
        stop_risk_account: Optional[Decimal] = None
        if stop_level is not None:
            stop_distance = abs(reference_price - stop_level)
            stop_risk_quote = size * instrument.value_of_one_pip * stop_distance
            stop_risk_account = quantize_money(stop_risk_quote * rate)

        return ExposureBreakdown(
            epic=instrument.epic,
            product_type=instrument.product_type,
            direction=direction,
            size=size,
            reference_price=reference_price,
            quote_currency=instrument.currency_code,
            account_currency=self.account_currency,
            fx_rate_to_account=rate,
            notional_quote_ccy=notional_quote,
            notional_account_ccy=notional_account,
            required_margin_account_ccy=margin_account,
            stop_distance_points=stop_distance,
            stop_risk_account_ccy=stop_risk_account,
        )

    def calculate_realized_pnl(
        self,
        instrument: Instrument,
        position_direction: Direction,
        closed_size: Decimal,
        open_level: Decimal,
        close_level: Decimal,
    ) -> Decimal:
        """Calculate realized P&L in account currency using exact decimals."""
        rate = self.fx_rate(instrument.currency_code)
        if position_direction is Direction.BUY:
            price_delta = close_level - open_level
        else:
            price_delta = open_level - close_level
        pnl_quote = closed_size * instrument.value_of_one_pip * price_delta
        return quantize_money(pnl_quote * rate)

    def summarize_portfolio(
        self, positions: Iterable[Position]
    ) -> PortfolioExposureSummary:
        open_positions = [p for p in positions if p.status is PositionStatus.OPEN]
        total_notional = Decimal("0.00")
        total_margin = Decimal("0.00")
        total_stop_risk = Decimal("0.00")
        by_epic: Dict[str, Decimal] = {}

        for pos in open_positions:
            total_notional += pos.notional_gbp
            total_margin += pos.margin_gbp
            if pos.stop_risk_gbp is not None:
                total_stop_risk += pos.stop_risk_gbp
            by_epic[pos.epic] = quantize_money(by_epic.get(pos.epic, Decimal("0.00")) + pos.notional_gbp)

        return PortfolioExposureSummary(
            account_currency=self.account_currency,
            open_position_count=len(open_positions),
            total_gross_notional_gbp=quantize_money(total_notional),
            total_margin_gbp=quantize_money(total_margin),
            total_stop_risk_gbp=quantize_money(total_stop_risk),
            by_epic_notional_gbp=by_epic,
        )
