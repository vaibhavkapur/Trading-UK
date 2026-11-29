"""Explicit FX quote conventions and home-currency conversion with path provenance."""

from __future__ import annotations

from decimal import Decimal
from typing import Mapping, Optional

from oanda_engine.models import ConversionFactor, PriceQuote
from oanda_engine.types import ConversionError, RATE_QUANT, round_money


class FXConverter:
    """Converts amounts between currencies using live/fixture quotes and explicit conventions.

    Quote convention:
      For an instrument `BASE_QUOTE` quoted at rate `R`, `1 BASE = R QUOTE`.
      - `bid`: price at which the dealer buys BASE (client sells BASE / buys QUOTE).
      - `ask`: price at which the dealer sells BASE (client buys BASE / sells QUOTE).
      - `mid`: `(bid + ask) / 2` for symmetric exposure valuation.

    For P&L conversion (OANDA `homeConversionFactors` convention):
      - Positive quote P&L -> convert QUOTE to HOME at the side receiving HOME (`bid` on `QUOTE_HOME`, or `1 / ask` on `HOME_QUOTE`).
      - Negative quote P&L -> convert QUOTE to HOME at the side paying HOME (`ask` on `QUOTE_HOME`, or `1 / bid` on `HOME_QUOTE`).
      - Mid valuation (`side="mid"`) -> uses `mid` for symmetric notional/margin valuation.
    """

    BRIDGE_CURRENCIES = ("USD", "EUR", "GBP")

    def __init__(self, quotes: Mapping[str, PriceQuote]) -> None:
        self._quotes = quotes

    def conversion_factor(
        self,
        from_currency: str,
        to_currency: str,
        *,
        mode: str = "mid",
    ) -> ConversionFactor:
        src = from_currency.upper()
        dst = to_currency.upper()
        if src == dst:
            return ConversionFactor(
                from_currency=src,
                to_currency=dst,
                rate=Decimal("1"),
                path=(),
                convention="identity",
            )

        direct_rate = self._single_leg_rate(src, dst, mode=mode)
        if direct_rate is not None:
            pair, rate, convention = direct_rate
            return ConversionFactor(
                from_currency=src,
                to_currency=dst,
                rate=rate,
                path=(pair,),
                convention=convention,
            )

        # Triangulate via bridge currency (e.g., JPY -> USD -> GBP)
        for bridge in self.BRIDGE_CURRENCIES:
            if bridge in (src, dst):
                continue
            leg1 = self._single_leg_rate(src, bridge, mode=mode)
            leg2 = self._single_leg_rate(bridge, dst, mode=mode)
            if leg1 is not None and leg2 is not None:
                pair1, rate1, _ = leg1
                pair2, rate2, _ = leg2
                combined = (rate1 * rate2).quantize(RATE_QUANT)
                return ConversionFactor(
                    from_currency=src,
                    to_currency=dst,
                    rate=combined,
                    path=(pair1, pair2),
                    convention="triangulated",
                )

        raise ConversionError(
            f"No FX conversion path found from {src} to {dst} using available quotes {sorted(self._quotes)}."
        )

    def convert(
        self,
        amount: Decimal,
        from_currency: str,
        to_currency: str,
        *,
        mode: str = "mid",
        quantize_result: bool = True,
    ) -> tuple[Decimal, ConversionFactor]:
        factor = self.conversion_factor(from_currency, to_currency, mode=mode)
        converted = amount * factor.rate
        if quantize_result:
            converted = round_money(converted)
        return converted, factor

    def convert_pnl(
        self,
        quote_pnl: Decimal,
        quote_currency: str,
        home_currency: str,
        *,
        override_pair_price: Optional[tuple[str, Decimal]] = None,
    ) -> tuple[Decimal, ConversionFactor]:
        """Convert quote-currency P&L to home currency.

        If `override_pair_price` is supplied (e.g. an execution fill price on `GBP_USD`),
        prefer that exact fill rate when the fill pair directly connects quote and home.
        """
        src = quote_currency.upper()
        dst = home_currency.upper()
        if src == dst:
            factor = ConversionFactor(src, dst, Decimal("1"), (), "identity")
            return round_money(quote_pnl), factor

        if override_pair_price is not None:
            pair, px = override_pair_price
            base, quote = pair.upper().split("_")
            if base == src and quote == dst:
                factor = ConversionFactor(src, dst, px, (pair.upper(),), "direct_fill")
                return round_money(quote_pnl * px), factor
            if base == dst and quote == src:
                rate = Decimal("1") / px
                factor = ConversionFactor(src, dst, rate.quantize(RATE_QUANT), (pair.upper(),), "inverse_fill")
                return round_money(quote_pnl / px), factor

        mode = "positive_pnl" if quote_pnl >= 0 else "negative_pnl"
        return self.convert(quote_pnl, src, dst, mode=mode, quantize_result=True)

    def _single_leg_rate(
        self,
        src: str,
        dst: str,
        *,
        mode: str,
    ) -> Optional[tuple[str, Decimal, str]]:
        direct_pair = f"{src}_{dst}"
        if direct_pair in self._quotes:
            q = self._quotes[direct_pair]
            rate = self._select_direct_price(q, mode)
            return direct_pair, rate, "direct"

        inverse_pair = f"{dst}_{src}"
        if inverse_pair in self._quotes:
            q = self._quotes[inverse_pair]
            denom = self._select_inverse_denom(q, mode)
            rate = (Decimal("1") / denom).quantize(RATE_QUANT)
            return inverse_pair, rate, "inverse"

        return None

    @staticmethod
    def _select_direct_price(quote: PriceQuote, mode: str) -> Decimal:
        if mode == "mid":
            return quote.mid
        if mode == "positive_pnl":
            return quote.bid
        if mode == "negative_pnl":
            return quote.ask
        if mode == "bid":
            return quote.bid
        if mode == "ask":
            return quote.ask
        raise ValueError(f"Unsupported conversion mode: {mode!r}")

    @staticmethod
    def _select_inverse_denom(quote: PriceQuote, mode: str) -> Decimal:
        if mode == "mid":
            return quote.mid
        if mode == "positive_pnl":
            return quote.ask
        if mode == "negative_pnl":
            return quote.bid
        if mode == "bid":
            return quote.ask
        if mode == "ask":
            return quote.bid
        raise ValueError(f"Unsupported conversion mode: {mode!r}")
