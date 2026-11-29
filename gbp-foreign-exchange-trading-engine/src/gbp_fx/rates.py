from __future__ import annotations

from decimal import Decimal
from typing import Dict, Mapping, Optional, Tuple

from gbp_fx.models import FXQuote, QuoteType, get_pair_spec, quantize_money


DEFAULT_CROSS_TOLERANCE_REL = Decimal("0.0005")  # 5 bps default cross-rate arbitrage tolerance


def invert_quote(quote: FXQuote) -> FXQuote:
    """Compute exact reciprocal bid/ask quote for QUOTE/BASE from BASE/QUOTE.

    By no-arbitrage FX market convention:
      bid(QUOTE/BASE) = 1 / ask(BASE/QUOTE)
      ask(QUOTE/BASE) = 1 / bid(BASE/QUOTE)
    ensuring inverted bid <= inverted ask.
    """
    if quote.bid <= Decimal("0") or quote.ask <= Decimal("0"):
        raise ValueError(f"Non-positive quote cannot be inverted: {quote}")
    parts = quote.pair.replace("_", "/").upper().split("/")
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise ValueError(f"Invalid currency pair format for inversion: {quote.pair!r}")
    base, quote_ccy = parts
    inv_pair = f"{quote_ccy}/{base}"
    inv_bid = Decimal("1") / quote.ask
    inv_ask = Decimal("1") / quote.bid
    return FXQuote(
        pair=inv_pair,
        timestamp_utc=quote.timestamp_utc,
        bid=inv_bid,
        ask=inv_ask,
        quote_type=quote.quote_type,
        source=f"reciprocal({quote.source})",
    )


def derive_cross_quote(leg1: FXQuote, leg2: FXQuote) -> FXQuote:
    """Derive synthetic cross-rate bid/ask quote from two FX quotes sharing a pivot currency.

    Supports all four orientations:
      1) A/P and P/B  -> A/B: bid = bid1 * bid2, ask = ask1 * ask2
      2) A/P and B/P  -> A/B: bid = bid1 / ask2, ask = ask1 / bid2
      3) P/A and P/B  -> A/B: bid = bid2 / ask1, ask = ask2 / bid1
      4) P/A and B/P  -> A/B: bid = 1 / (ask1 * ask2), ask = 1 / (bid1 * bid2)
    """
    b1, q1 = leg1.pair.split("/")
    b2, q2 = leg2.pair.split("/")
    quote_type = (
        QuoteType.EXECUTABLE
        if leg1.is_executable and leg2.is_executable
        else QuoteType.REFERENCE
    )
    ts = max(leg1.timestamp_utc, leg2.timestamp_utc)
    src = f"cross({leg1.pair},{leg2.pair})"

    if q1 == b2 and b1 != q2:
        # (A/P) * (P/B) = A/B
        return FXQuote(
            pair=f"{b1}/{q2}",
            timestamp_utc=ts,
            bid=leg1.bid * leg2.bid,
            ask=leg1.ask * leg2.ask,
            quote_type=quote_type,
            source=src,
        )
    if q1 == q2 and b1 != b2:
        # (A/P) / (B/P) = A/B
        return FXQuote(
            pair=f"{b1}/{b2}",
            timestamp_utc=ts,
            bid=leg1.bid / leg2.ask,
            ask=leg1.ask / leg2.bid,
            quote_type=quote_type,
            source=src,
        )
    if b1 == b2 and q1 != q2:
        # (P/B) / (P/A) = A/B
        return FXQuote(
            pair=f"{q1}/{q2}",
            timestamp_utc=ts,
            bid=leg2.bid / leg1.ask,
            ask=leg2.ask / leg1.bid,
            quote_type=quote_type,
            source=src,
        )
    if b1 == q2 and q1 != b2:
        # 1 / ((P/A) * (B/P)) = A/B
        return FXQuote(
            pair=f"{q1}/{b2}",
            timestamp_utc=ts,
            bid=Decimal("1") / (leg1.ask * leg2.ask),
            ask=Decimal("1") / (leg1.bid * leg2.bid),
            quote_type=quote_type,
            source=src,
        )
    raise ValueError(f"Pairs {leg1.pair} and {leg2.pair} do not share a valid pivot currency")


def check_cross_rate_consistency(
    direct_rate: Decimal,
    implied_rate: Decimal,
    rel_tolerance: Decimal = DEFAULT_CROSS_TOLERANCE_REL,
) -> Tuple[bool, Decimal]:
    """Verify relative difference between a direct quote and an implied cross/reciprocal rate."""
    if direct_rate <= Decimal("0") or implied_rate <= Decimal("0"):
        raise ValueError("Rates must be strictly positive")
    rel_diff = abs(direct_rate - implied_rate) / direct_rate
    return (rel_diff <= rel_tolerance, rel_diff)


def rate_to_gbp(currency: str, quotes: Mapping[str, FXQuote], use_side: str = "mid") -> Decimal:
    """Return value of 1 unit of `currency` expressed in GBP.

    Supported currencies: GBP, USD, EUR, JPY (directly from GBP/USD, EUR/GBP, GBP/JPY
    or via USD pivot if needed).
    `use_side`: 'mid' (for MTM valuation), 'bid' (conservative sell-to-GBP), or 'ask'.
    """
    ccy = currency.upper()
    if ccy == "GBP":
        return Decimal("1")

    def _pick(q: FXQuote, side: str) -> Decimal:
        if side == "bid":
            return q.bid
        if side == "ask":
            return q.ask
        return q.mid

    # Direct CCY/GBP pair (e.g., EUR/GBP)
    direct = f"{ccy}/GBP"
    if direct in quotes:
        return _pick(quotes[direct], use_side)

    # Inverse GBP/CCY pair (e.g., GBP/USD, GBP/JPY)
    inverse = f"GBP/{ccy}"
    if inverse in quotes:
        q = quotes[inverse]
        # Selling CCY to buy GBP crosses GBP/CCY ask -> 1 / ask
        if use_side == "bid":
            return Decimal("1") / q.ask
        if use_side == "ask":
            return Decimal("1") / q.bid
        return Decimal("1") / q.mid

    # Fallback cross via USD
    if "GBP/USD" in quotes:
        gbp_usd = quotes["GBP/USD"]
        ccy_usd_pair = f"{ccy}/USD"
        usd_ccy_pair = f"USD/{ccy}"
        if ccy_usd_pair in quotes:
            cross = derive_cross_quote(quotes[ccy_usd_pair], gbp_usd)
            return _pick(cross, use_side)
        if usd_ccy_pair in quotes:
            # GBP/CCY = (GBP/USD) * (USD/CCY)
            gbp_ccy = derive_cross_quote(gbp_usd, quotes[usd_ccy_pair])
            inv = invert_quote(gbp_ccy)
            return _pick(inv, use_side)

    raise KeyError(f"Cannot convert {ccy} to GBP from available quotes: {sorted(quotes.keys())}")


def convert_amount_to_gbp(
    amount: Decimal,
    currency: str,
    quotes: Mapping[str, FXQuote],
    use_side: str = "mid",
    quantize: bool = True,
) -> Decimal:
    """Convert an amount in `currency` to GBP using exact Decimal arithmetic."""
    factor = rate_to_gbp(currency, quotes, use_side=use_side)
    raw = amount * factor
    return quantize_money(raw) if quantize else raw


def position_notional_gbp(
    pair: str,
    units: Decimal,
    quotes: Mapping[str, FXQuote],
) -> Decimal:
    """Return absolute GBP notional value of `units` in `pair`."""
    spec = get_pair_spec(pair)
    abs_units = abs(units)
    if abs_units == Decimal("0"):
        return Decimal("0.00")
    return convert_amount_to_gbp(abs_units, spec.base, quotes, use_side="mid", quantize=True)


def compute_currency_exposures(
    positions: Mapping[str, Decimal],
    quotes: Mapping[str, FXQuote],
) -> Dict[str, Tuple[Decimal, Decimal]]:
    """Decompose open FX pair positions into net per-currency native & GBP exposures.

    A position of +Q units in BASE/QUOTE yields:
      +Q units of BASE
      -Q * mid(BASE/QUOTE) units of QUOTE
    Returns mapping: currency -> (native_amount, gbp_equivalent).
    """
    native: Dict[str, Decimal] = {}
    for pair, units in positions.items():
        if units == Decimal("0"):
            continue
        spec = get_pair_spec(pair)
        q = quotes[pair]
        native[spec.base] = native.get(spec.base, Decimal("0")) + units
        quote_amt = -units * q.mid
        native[spec.quote] = native.get(spec.quote, Decimal("0")) + quote_amt

    result: Dict[str, Tuple[Decimal, Decimal]] = {}
    for ccy in sorted(native.keys()):
        amt = native[ccy]
        gbp_eq = convert_amount_to_gbp(amt, ccy, quotes, use_side="mid", quantize=True)
        result[ccy] = (quantize_money(amt), gbp_eq)
    return result
