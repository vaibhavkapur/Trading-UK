"""Market-data subscription manager, quote normalizer, and stale-quote gate."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ib_engine.clock import Clock, SystemClock, ensure_utc, parse_utc
from ib_engine.config import MarketDataConfig
from ib_engine.models import ContractSpec, NormalizedQuote, RawQuote


class MarketDataError(Exception):
    """Base error for market data subscription or quote validation failures."""


class QuoteValidationError(MarketDataError):
    """Raised when a quote is invalid (crossed, non-positive, currency mismatch)."""


class StaleQuoteError(MarketDataError):
    """Raised when a quote is missing, stale, or lacks data entitlement."""


class SubscriptionLimitError(MarketDataError):
    """Raised when active market-data subscriptions exceed IBKR line limits."""


def load_quotes_fixture(path: str | Path) -> List[RawQuote]:
    """Load synthetic RawQuote fixtures from JSON."""
    with Path(path).open("r", encoding="utf-8") as handle:
        raw_items = json.load(handle)

    quotes: List[RawQuote] = []
    for item in raw_items:
        quotes.append(
            RawQuote(
                con_id=int(item["con_id"]),
                bid=Decimal(str(item["bid"])) if item.get("bid") is not None else None,
                ask=Decimal(str(item["ask"])) if item.get("ask") is not None else None,
                last=Decimal(str(item["last"])) if item.get("last") is not None else None,
                bid_size=Decimal(str(item.get("bid_size", "0"))),
                ask_size=Decimal(str(item.get("ask_size", "0"))),
                timestamp=parse_utc(str(item["timestamp"])),
                currency=str(item["currency"]).upper(),
                source=str(item.get("source", "FIXTURE")),
            )
        )
    return quotes


class QuoteNormalizer:
    """Normalizes raw broker/fixture quotes into settlement currency with sanity checks."""

    def normalize(self, raw: RawQuote, contract: ContractSpec) -> NormalizedQuote:
        if raw.con_id != contract.con_id:
            raise QuoteValidationError(
                f"Quote conId={raw.con_id} does not match contract conId={contract.con_id}."
            )
        if raw.currency.upper() != contract.currency.upper():
            raise QuoteValidationError(
                f"Quote currency {raw.currency} does not match contract currency {contract.currency}."
            )
        if raw.bid is None or raw.ask is None:
            raise QuoteValidationError(f"Incomplete top-of-book quote for {contract.symbol}: missing bid/ask.")
        if raw.bid <= 0 or raw.ask <= 0:
            raise QuoteValidationError(f"Non-positive bid/ask ({raw.bid}/{raw.ask}) for {contract.symbol}.")
        if raw.bid > raw.ask:
            raise QuoteValidationError(
                f"Crossed book for {contract.symbol}: bid={raw.bid} > ask={raw.ask}."
            )

        mid_quote = ((raw.bid + raw.ask) / Decimal("2")).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
        last_quote = raw.last if (raw.last is not None and raw.last > 0) else mid_quote
        spread_bps = (((raw.ask - raw.bid) / mid_quote) * Decimal("10000")).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

        return NormalizedQuote(
            con_id=contract.con_id,
            symbol=contract.symbol,
            quote_currency=contract.currency,
            settlement_currency=contract.settlement_currency,
            bid_quote=raw.bid,
            ask_quote=raw.ask,
            last_quote=last_quote,
            mid_quote=mid_quote,
            bid_settlement=contract.quote_to_settlement_price(raw.bid),
            ask_settlement=contract.quote_to_settlement_price(raw.ask),
            mid_settlement=contract.quote_to_settlement_price(mid_quote),
            bid_size=raw.bid_size,
            ask_size=raw.ask_size,
            spread_bps=spread_bps,
            timestamp=ensure_utc(raw.timestamp),
            source=raw.source,
        )


@dataclass
class SubscriptionRecord:
    req_id: int
    contract: ContractSpec
    subscribed_at: datetime


class MarketDataManager:
    """Manages market-data subscriptions, normalized quote cache, and stale-quote gate."""

    def __init__(
        self,
        config: MarketDataConfig,
        *,
        clock: Optional[Clock] = None,
        max_lines: int = 100,
        normalizer: Optional[QuoteNormalizer] = None,
    ) -> None:
        self._config = config
        self._clock = clock or SystemClock()
        self._max_lines = max_lines
        self._normalizer = normalizer or QuoteNormalizer()
        self._next_req_id = 5000
        self._subs_by_con_id: Dict[int, SubscriptionRecord] = {}
        self._con_id_by_req_id: Dict[int, int] = {}
        self._quotes: Dict[int, NormalizedQuote] = {}

    def subscribe(self, contract: ContractSpec) -> int:
        """Subscribe to market data for a contract; blocks if unentitled or over line cap."""
        if self._config.require_entitlement and not contract.market_data_entitled:
            raise StaleQuoteError(
                f"Cannot subscribe to {contract.symbol}(conId={contract.con_id}): missing market-data entitlement."
            )
        if contract.con_id in self._subs_by_con_id:
            return self._subs_by_con_id[contract.con_id].req_id
        if len(self._subs_by_con_id) >= self._max_lines:
            raise SubscriptionLimitError(
                f"Market-data subscription cap reached ({self._max_lines} active lines)."
            )
        req_id = self._next_req_id
        self._next_req_id += 1
        rec = SubscriptionRecord(req_id=req_id, contract=contract, subscribed_at=self._clock.now())
        self._subs_by_con_id[contract.con_id] = rec
        self._con_id_by_req_id[req_id] = contract.con_id
        return req_id

    def unsubscribe(self, con_id: int) -> Optional[int]:
        rec = self._subs_by_con_id.pop(con_id, None)
        if rec is None:
            return None
        self._con_id_by_req_id.pop(rec.req_id, None)
        return rec.req_id

    def active_subscriptions(self) -> List[SubscriptionRecord]:
        return list(self._subs_by_con_id.values())

    def on_quote(self, raw: RawQuote, contract: ContractSpec) -> NormalizedQuote:
        """Normalize and cache an incoming quote."""
        normalized = self._normalizer.normalize(raw, contract)
        self._quotes[contract.con_id] = normalized
        return normalized

    def get_latest_quote(self, con_id: int) -> Optional[NormalizedQuote]:
        return self._quotes.get(con_id)

    def check_fresh_quote(self, contract: ContractSpec) -> Tuple[bool, Optional[NormalizedQuote], str]:
        """Stale-quote gate: returns (ok, quote, reason)."""
        if self._config.require_entitlement and not contract.market_data_entitled:
            return (
                False,
                None,
                f"Missing market-data entitlement for {contract.symbol}(conId={contract.con_id})",
            )

        quote = self._quotes.get(contract.con_id)
        if quote is None:
            return (
                False,
                None,
                f"No market-data quote available for {contract.symbol}(conId={contract.con_id})",
            )

        now = self._clock.now()
        age_seconds = (now - quote.timestamp).total_seconds()
        if age_seconds < -1.0:
            return (
                False,
                quote,
                f"Quote timestamp is in the future ({age_seconds:.2f}s) for {contract.symbol}",
            )
        if age_seconds > self._config.max_quote_age_seconds:
            return (
                False,
                quote,
                (
                    f"Stale quote for {contract.symbol}: age={age_seconds:.2f}s "
                    f"> max={self._config.max_quote_age_seconds:.2f}s"
                ),
            )
        if quote.spread_bps > self._config.max_spread_bps:
            return (
                False,
                quote,
                (
                    f"Quote spread too wide for {contract.symbol}: "
                    f"{quote.spread_bps} bps > max {self._config.max_spread_bps} bps"
                ),
            )
        return (True, quote, "OK")

    def require_fresh_quote(self, contract: ContractSpec) -> NormalizedQuote:
        """Return a fresh quote or raise StaleQuoteError."""
        ok, quote, reason = self.check_fresh_quote(contract)
        if not ok or quote is None:
            raise StaleQuoteError(reason)
        return quote
