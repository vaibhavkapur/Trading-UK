"""Project 21 adapter: GBP foreign exchange trading engine (``gbp_fx``).

Translates between flagship contracts and the sibling's offline FX research
stack: the SQLite quote store, the strictly causal ``FXBacktestSimulator``
(local paper broker with bid/ask fills, slippage and NY 17:00 rollover
financing), the chronological walk-forward evaluator and the Decimal
cross-rate helpers in ``gbp_fx.rates``.

The adapter never re-implements FX arithmetic: fills, cost attribution,
financing, currency-exposure decomposition, reciprocal quotes and triangular
crosses all come from sibling callables. Only the synthetic fixtures shipped
with the sibling are replayed; nothing is written anywhere.

Note: this module is ``uk_trading.integrations.research.gbp_fx``; the absolute
imports below resolve to the *sibling* top-level package ``gbp_fx``.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional, Sequence

from gbp_fx.analytics.metrics import compute_performance_metrics
from gbp_fx.analytics.walk_forward import default_cost_regimes, run_walk_forward
from gbp_fx.config import EngineConfig, load_config
from gbp_fx.data.store import FXQuoteStore
from gbp_fx.data.validation import validate_candles, validate_reference_rates
from gbp_fx.execution.brokers import LocalPaperFXBroker
from gbp_fx.execution.simulator import FXBacktestSimulator, SimulationResult
from gbp_fx.models import (
    FillRecord,
    FXQuote,
    OrderIntent,
    OrderSide,
    PortfolioSnapshot,
    QuoteType,
    RiskDecision,
    format_utc,
    get_pair_spec,
    parse_utc,
    quantize_money,
    quantize_rate,
)
from gbp_fx.rates import derive_cross_quote, invert_quote, rate_to_gbp
from gbp_fx.signals.pipeline import SUPPORTED_STRATEGIES

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingFX,
    MissingMarketData,
    PlatformError,
    PolicyDenied,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import AdapterEvidence, FXRate, StrategyRun
from uk_trading.domain.money import to_decimal
from uk_trading.integrations.base import IntegrationAdapter

_CONFIG_FILE = ("configs", "default_gbp_fx.json")
_FIXTURE_DIR = ("fixtures", "synth_gbp_fx")
_FIXTURE_FILES = ("executable_candles.csv", "reference_rates.csv", "cross_quotes.csv", "metadata.json")
_CORRELATION_ID = "flagship-replay"
_SIDES = ("mid", "bid", "ask")
_PAIR_RE = re.compile(r"^[A-Za-z]{3}[/_][A-Za-z]{3}$")
_CCY_RE = re.compile(r"^[A-Z]{3}$")
_MAX_WALK_FORWARD_FOLDS = 8
_QUOTE_LOOKBACK = timedelta(days=10)
_SIBLING_ERRORS = (ValueError, KeyError, ArithmeticError, RuntimeError, OSError, sqlite3.Error)


def _sibling_revision(sibling_root: Path) -> str:
    """Trading-UK HEAD commit read from .git with pathlib only (no subprocess)."""
    git_dir = sibling_root / ".git"
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
        if not head.startswith("ref:"):
            return head or "unknown"
        ref = head.split(":", 1)[1].strip()
        ref_file = git_dir / ref
        if ref_file.is_file():
            return ref_file.read_text(encoding="utf-8").strip() or "unknown"
        packed = git_dir / "packed-refs"
        if packed.is_file():
            for line in packed.read_text(encoding="utf-8").splitlines():
                if line.endswith(" " + ref):
                    return line.split(" ", 1)[0]
    except OSError:
        pass
    return "unknown"


def _plain(value: Any) -> Any:
    """Sibling dataclass payload -> JSON-safe structure (Decimal as string)."""
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return format_utc(value)
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def _utc(value: Any, field: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.tzinfo.utcoffset(value) is None:
        raise ValidationFailure(f"{field} must be a timezone-aware datetime")
    return value.astimezone(timezone.utc)


def _currency(value: Any, field: str) -> str:
    if not isinstance(value, str) or not _CCY_RE.match(value.strip().upper()):
        raise ValidationFailure(f"{field} must be a 3-letter ISO currency code", details={"value": repr(value)})
    return value.strip().upper()


@dataclass(frozen=True)
class _QuoteBook:
    """Sibling quotes usable at one clock, plus the pairs rejected as stale."""

    clock: Optional[datetime]
    quotes: dict[str, FXQuote]
    stale_age_seconds: dict[str, int]
    source: str


@dataclass(frozen=True)
class _ResolvedRate:
    bid: Decimal
    mid: Decimal
    ask: Decimal
    executable: bool
    timestamp: datetime
    source: str
    path: list[str]


class FXResearchAdapter(IntegrationAdapter):
    project_number = 21
    project_dir = "gbp-foreign-exchange-trading-engine"
    capability = "FXResearchAdapter"
    responsibility = "GBP FX strategy and exposure research"
    required_proof = "native pair units, transaction costs and strategy replay"
    operations = ["run_strategy", "quote_round_trip", "fx_rate", "convert"]
    limitations = [
        "replays only the sibling's synthetic 4-hour fixture (GBP/USD, EUR/GBP, GBP/JPY, "
        "2023-01-02T00:00Z to 2024-12-31T20:00Z, seed 42); flagship market snapshots cannot be replayed",
        "strategies (trend_following, mean_reversion, hybrid_regime) use fixed configuration parameters; "
        "the walk-forward 'training' window is expanding history, nothing is fitted on it",
        "sibling walk-forward always spans the whole fixture, so it is unavailable for a start/end sub-window",
        "fills are at bar-open bid/ask with configured spread widening and slippage; no order book, "
        "market impact or latency; policy rates are static per run",
        "fx_rate/convert know GBP, USD, EUR and JPY from the fixture (or whatever pairs the caller supplies); "
        "any other currency raises MissingFX",
        "all money is quantised to 0.01 by the sibling (ROUND_HALF_EVEN), including JPY amounts",
        "the sibling's OANDA practice transport and HTTP API are never constructed",
    ]

    # -- sibling plumbing --------------------------------------------------

    def _dataset_files(self) -> dict[str, str]:
        files = {"/".join(_CONFIG_FILE): file_sha256(self.fixture_path(*_CONFIG_FILE))}
        for name in _FIXTURE_FILES:
            files["/".join(_FIXTURE_DIR + (name,))] = file_sha256(self.fixture_path(*_FIXTURE_DIR, name))
        return dict(sorted(files.items()))

    def _base_config(self) -> EngineConfig:
        try:
            return load_config(self.fixture_path(*_CONFIG_FILE))
        except _SIBLING_ERRORS as exc:
            raise IntegrationFailure(f"{self.capability}: sibling config could not be loaded: {exc}") from exc

    def _config(self, cost_regime: str, pairs: Optional[Sequence[str]] = None) -> EngineConfig:
        cfg = self._base_config()
        regimes = {r.regime_name: r for r in default_cost_regimes(cfg.costs)}
        if not isinstance(cost_regime, str) or cost_regime not in regimes:
            raise ValidationFailure(
                f"unknown cost regime {cost_regime!r}",
                details={"supported": sorted(regimes)},
            )
        cfg = replace(cfg, costs=regimes[cost_regime])
        if pairs is not None:
            cfg = replace(cfg, pairs=self._tradable_pairs(cfg, pairs))
        return cfg

    @staticmethod
    def _tradable_pairs(cfg: EngineConfig, pairs: Sequence[str]) -> tuple[str, ...]:
        if isinstance(pairs, str) or not pairs:
            raise ValidationFailure("pairs must be a non-empty sequence of pair symbols such as 'GBP/USD'")
        wanted: list[str] = []
        for pair in pairs:
            if not isinstance(pair, str) or not _PAIR_RE.match(pair.strip()):
                raise ValidationFailure(f"malformed currency pair {pair!r}; expected BASE/QUOTE")
            symbol = pair.strip().replace("_", "/").upper()
            if symbol not in cfg.pairs:
                raise CapabilityUnsupported(
                    f"pair {symbol} has no executable candles in the sibling fixture",
                    details={"supported": list(cfg.pairs)},
                )
            if symbol in wanted:
                raise ValidationFailure(f"duplicate pair {symbol}")
            wanted.append(symbol)
        # Config order keeps the replay independent of the caller's ordering.
        return tuple(p for p in cfg.pairs if p in wanted)

    def _open_store(self) -> FXQuoteStore:
        fixture_dir = self.fixture_path(*_FIXTURE_DIR)
        for name in _FIXTURE_FILES:
            self.fixture_path(*_FIXTURE_DIR, name)
        store = FXQuoteStore()
        try:
            store.load_fixture_directory(fixture_dir)
        except _SIBLING_ERRORS as exc:
            store.close()
            raise IntegrationFailure(f"{self.capability}: sibling fixture could not be loaded: {exc}") from exc
        return store

    @staticmethod
    def _fixture_clock(store: FXQuoteStore) -> datetime:
        try:
            return parse_utc(str(store.metadata["as_of_utc"]))
        except (KeyError, ValueError) as exc:
            raise IntegrationFailure("sibling fixture metadata has no usable as_of_utc") from exc

    # -- quote books -------------------------------------------------------

    def _fixture_book(self, store: FXQuoteStore, cfg: EngineConfig, as_of: datetime) -> _QuoteBook:
        """Executable bar-OPEN quotes known at ``as_of`` (never the bar close)."""
        limit = cfg.risk.max_quote_staleness_seconds
        quotes: dict[str, FXQuote] = {}
        stale: dict[str, int] = {}
        for pair in cfg.pairs:
            candles = store.get_executable_candles(pair, start_utc=as_of - _QUOTE_LOOKBACK, as_of_utc=as_of)
            if not candles:
                candles = store.get_executable_candles(pair, as_of_utc=as_of)
            if not candles:
                continue
            latest = candles[-1]
            age = int((as_of - latest.timestamp_utc).total_seconds())
            if age > limit:
                stale[pair] = age
                continue
            quotes[pair] = FXQuote(
                pair=pair,
                timestamp_utc=latest.timestamp_utc,
                bid=latest.bid_open,
                ask=latest.ask_open,
                quote_type=QuoteType.EXECUTABLE,
                source=latest.source,
            )
        return _QuoteBook(clock=as_of, quotes=quotes, stale_age_seconds=stale, source="sibling-fixture")

    @staticmethod
    def _supplied_book(rates: Sequence[FXRate], as_of: Optional[datetime], limit: int) -> _QuoteBook:
        """Translate flagship ``FXRate`` objects into sibling ``FXQuote`` objects."""
        quotes: dict[str, FXQuote] = {}
        stale: dict[str, int] = {}
        for rate in rates:
            if not isinstance(rate, FXRate):
                raise ValidationFailure("rates must be flagship FXRate objects")
            pair = f"{_currency(rate.base, 'rate.base')}/{_currency(rate.quote, 'rate.quote')}"
            if pair in quotes or pair in stale:
                raise ValidationFailure(f"duplicate FX rate supplied for {pair}")
            if as_of is not None:
                if rate.timestamp > as_of:
                    raise ValidationFailure(
                        f"FX rate {pair} is timestamped after as_of (look-ahead)",
                        details={"rate_timestamp": format_utc(rate.timestamp), "as_of": format_utc(as_of)},
                    )
                age = int((as_of - rate.timestamp).total_seconds())
                if age > limit:
                    stale[pair] = age
                    continue
            # A rate without both sides is a reference mid: usable for valuation, never executable.
            bid, ask, quote_type = rate.mid, rate.mid, QuoteType.REFERENCE
            if rate.bid is not None and rate.ask is not None:
                if rate.bid <= 0 or rate.ask <= 0 or rate.bid > rate.ask:
                    raise ValidationFailure(f"FX rate {pair} has an invalid bid/ask")
                bid, ask, quote_type = rate.bid, rate.ask, QuoteType.EXECUTABLE
            quotes[pair] = FXQuote(
                pair=pair,
                timestamp_utc=rate.timestamp,
                bid=bid,
                ask=ask,
                quote_type=quote_type,
                source=rate.source_id,
            )
        return _QuoteBook(clock=as_of, quotes=quotes, stale_age_seconds=stale, source="flagship-fx-rates")

    def _book(self, as_of: Optional[datetime], rates: Optional[Sequence[FXRate]]) -> _QuoteBook:
        cfg = self._base_config()
        clock = _utc(as_of, "as_of") if as_of is not None else None
        if rates is not None:
            return self._supplied_book(rates, clock, cfg.risk.max_quote_staleness_seconds)
        store = self._open_store()
        try:
            return self._fixture_book(store, cfg, clock or self._fixture_clock(store))
        except _SIBLING_ERRORS as exc:
            raise IntegrationFailure(f"{self.capability}: sibling quote lookup failed: {exc}") from exc
        finally:
            store.close()

    # -- rate resolution (sibling inversion / triangulation only) ----------

    @staticmethod
    def _unavailable(base: str, quote: str, book: _QuoteBook) -> PlatformError:
        involved = {p: age for p, age in book.stale_age_seconds.items() if base in p.split("/") or quote in p.split("/")}
        details: dict[str, Any] = {
            "base": base,
            "quote": quote,
            "available_pairs": sorted(book.quotes),
            "as_of": format_utc(book.clock) if book.clock else None,
            "quote_source": book.source,
        }
        if involved:
            details["stale_age_seconds"] = dict(sorted(involved.items()))
            return StaleData(f"FX quote needed for {base}/{quote} is stale", details=details)
        return MissingFX(f"no FX rate available for {base}/{quote}", details=details)

    @staticmethod
    def _gbp_legs(currency: str, quotes: dict[str, FXQuote]) -> list[FXQuote]:
        """Legs ``gbp_fx.rates.rate_to_gbp`` uses, in its own lookup order (for provenance only)."""
        for name in (f"{currency}/GBP", f"GBP/{currency}"):
            if name in quotes:
                return [quotes[name]]
        if "GBP/USD" in quotes:
            for name in (f"{currency}/USD", f"USD/{currency}"):
                if name in quotes:
                    return [quotes[name], quotes["GBP/USD"]]
        return []

    def _resolve(self, base: str, quote: str, book: _QuoteBook) -> _ResolvedRate:
        """Units of ``quote`` per one unit of ``base`` from sibling rate helpers."""
        quotes = book.quotes
        try:
            if quote == "GBP":
                # Sibling GBP valuation: identical to the conversion its ledger applies to P&L.
                legs = self._gbp_legs(base, quotes)
                if not legs:
                    raise self._unavailable(base, quote, book)
                direct = len(legs) == 1 and legs[0].pair == f"{base}/GBP"
                return _ResolvedRate(
                    bid=rate_to_gbp(base, quotes, use_side="bid"),
                    mid=rate_to_gbp(base, quotes, use_side="mid"),
                    ask=rate_to_gbp(base, quotes, use_side="ask"),
                    executable=all(leg.is_executable for leg in legs),
                    timestamp=min(leg.timestamp_utc for leg in legs),
                    source=legs[0].source if direct else f"gbp_fx.rates.rate_to_gbp({','.join(leg.pair for leg in legs)})",
                    path=[] if direct else [leg.pair for leg in legs],
                )
            derived: Optional[FXQuote] = None
            path: list[str] = []
            timestamp: Optional[datetime] = None
            if f"{base}/{quote}" in quotes:
                derived = quotes[f"{base}/{quote}"]
                timestamp = derived.timestamp_utc
            elif f"{quote}/{base}" in quotes:
                source_quote = quotes[f"{quote}/{base}"]
                derived = invert_quote(source_quote)
                path, timestamp = [source_quote.pair], source_quote.timestamp_utc
            else:
                # Prefer the orientation the sibling derives directly; invert only as a last resort.
                inverted: Optional[tuple[FXQuote, list[str]]] = None
                for first in sorted(quotes):
                    for second in sorted(quotes):
                        if first == second or derived is not None:
                            continue
                        try:
                            cross = derive_cross_quote(quotes[first], quotes[second])
                        except ValueError:
                            continue
                        if cross.pair == f"{base}/{quote}":
                            derived, path = cross, [first, second]
                        elif cross.pair == f"{quote}/{base}" and inverted is None:
                            inverted = (cross, [first, second])
                if derived is None and inverted is not None:
                    derived, path = invert_quote(inverted[0]), inverted[1]
                if derived is not None:
                    timestamp = min(quotes[leg].timestamp_utc for leg in path)
            if derived is None or timestamp is None:
                raise self._unavailable(base, quote, book)
            return _ResolvedRate(
                bid=derived.bid,
                mid=derived.mid,
                ask=derived.ask,
                executable=derived.is_executable,
                timestamp=timestamp,
                source=derived.source,
                path=path,
            )
        except PlatformError:
            raise
        except _SIBLING_ERRORS as exc:
            raise IntegrationFailure(f"{self.capability}: sibling rate derivation failed: {exc}") from exc

    # -- public: FX rates and conversion -----------------------------------

    def fx_rate(
        self,
        base: str,
        quote: str,
        *,
        as_of: Optional[datetime] = None,
        rates: Optional[Sequence[FXRate]] = None,
    ) -> FXRate:
        """``quote`` units per 1 ``base`` unit at ``as_of`` (default: fixture clock).

        Direct fixture pairs are returned as quoted; reciprocals and crosses come
        from the sibling's ``invert_quote`` / ``derive_cross_quote`` /
        ``rate_to_gbp`` and are listed in ``triangulation_path``.
        """
        base_ccy, quote_ccy = _currency(base, "base"), _currency(quote, "quote")
        if base_ccy == quote_ccy:
            raise ValidationFailure("FX rate needs two distinct currencies")
        resolved = self._resolve(base_ccy, quote_ccy, self._book(as_of, rates))
        return FXRate(
            base=base_ccy,
            quote=quote_ccy,
            bid=resolved.bid if resolved.executable else None,
            ask=resolved.ask if resolved.executable else None,
            mid=resolved.mid,
            timestamp=resolved.timestamp,
            source_id=f"gbp_fx:{resolved.source}",
            triangulation_path=list(resolved.path),
        )

    def convert(
        self,
        amount: Decimal,
        from_ccy: str,
        to_ccy: str,
        *,
        as_of: Optional[datetime] = None,
        use_side: str = "mid",
        rates: Optional[Sequence[FXRate]] = None,
        quantize: bool = True,
    ) -> Decimal:
        """Convert ``amount`` of ``from_ccy`` into ``to_ccy`` (Decimal in, Decimal out).

        ``use_side``: ``mid`` values at the mid; ``bid`` sells ``from_ccy`` at the
        FROM/TO bid (what an executable conversion receives); ``ask`` uses the
        FROM/TO ask. Raises ``MissingFX`` when no rate exists and ``StaleData``
        when the only quote is older than the sibling staleness limit.
        """
        value = to_decimal(amount, field="amount")
        source, target = _currency(from_ccy, "from_ccy"), _currency(to_ccy, "to_ccy")
        if use_side not in _SIDES:
            raise ValidationFailure(f"use_side must be one of {_SIDES}", details={"use_side": repr(use_side)})
        if not isinstance(quantize, bool):
            raise ValidationFailure("quantize must be a boolean")
        if source == target:
            return quantize_money(value) if quantize else value
        resolved = self._resolve(source, target, self._book(as_of, rates))
        if use_side != "mid" and not resolved.executable:
            raise MissingFX(
                f"no executable bid/ask for {source}/{target}; only a reference mid is available",
                details={"base": source, "quote": target, "use_side": use_side},
            )
        rate = {"mid": resolved.mid, "bid": resolved.bid, "ask": resolved.ask}[use_side]
        converted = value * rate
        return quantize_money(converted) if quantize else converted

    # -- public: transaction-cost round trip -------------------------------

    def quote_round_trip(
        self,
        pair: str,
        units: Decimal,
        *,
        as_of: Optional[datetime] = None,
        cost_regime: str = "retail_base",
    ) -> dict[str, Any]:
        """Buy then sell ``units`` (base currency) at one fixture quote in the sibling paper broker.

        Shows the quote direction (BUY above mid, SELL below mid) and the exact
        spread + slippage lost on a round trip, converted to GBP by the sibling.
        """
        cfg = self._config(cost_regime)
        symbol = self._tradable_pairs(cfg, [pair])[0]
        spec = get_pair_spec(symbol)
        size = to_decimal(units, field="units")
        if size != size.to_integral_value() or size < spec.min_order_units:
            raise ValidationFailure(
                f"units must be a whole number of {spec.base} of at least {spec.min_order_units}",
                details={"units": str(size)},
            )
        store = self._open_store()
        try:
            clock = _utc(as_of, "as_of") if as_of is not None else self._fixture_clock(store)
            book = self._fixture_book(store, cfg, clock)
            if symbol not in book.quotes:
                raise self._unavailable(spec.base, spec.quote, book)
            quote = book.quotes[symbol]
            broker = LocalPaperFXBroker(cfg.initial_cash_gbp, cfg.costs, cfg.risk)
            legs: list[FillRecord] = []
            decisions: list[RiskDecision] = []
            for side in (OrderSide.BUY, OrderSide.SELL):
                intent = OrderIntent(
                    client_order_id=f"{_CORRELATION_ID}-rt-{side.value.lower()}",
                    correlation_id=_CORRELATION_ID,
                    pair=symbol,
                    side=side,
                    units=size,
                    timestamp_utc=clock,
                    strategy="flagship_round_trip",
                    reduce_only=side is OrderSide.SELL,
                )
                decision, fill = broker.submit_order(intent, quote, book.quotes, clock)
                decisions.append(decision)
                if decision.code == "APPROVED_CAPPED":
                    raise PolicyDenied(
                        "order exceeds the sibling single-pair notional limit and would be capped",
                        details={"sibling_code": decision.code, "limit_gbp": str(cfg.risk.max_single_pair_notional_gbp)},
                    )
                if fill is None or not decision.allowed:
                    raise self._risk_error(decision)
                legs.append(fill)
            discrepancy = broker.cash_reconciliation_discrepancy()
        except PlatformError:
            raise
        except _SIBLING_ERRORS as exc:
            raise IntegrationFailure(f"{self.capability}: sibling paper broker failed: {exc}") from exc
        finally:
            store.close()

        realized = sum((f.realized_pnl_gbp for f in legs), Decimal("0.00"))
        spread = sum((f.spread_cost_gbp for f in legs), Decimal("0.00"))
        slippage = sum((f.slippage_cost_gbp for f in legs), Decimal("0.00"))
        return {
            "pair": symbol,
            "base_currency": spec.base,
            "quote_currency": spec.quote,
            "price_convention": f"{spec.quote} per 1 {spec.base}",
            "units": str(size),
            "units_currency": spec.base,
            "pip_size": str(spec.pip_size),
            "cost_regime": cfg.costs.regime_name,
            "as_of_utc": format_utc(clock),
            "quote": {
                "timestamp_utc": format_utc(quote.timestamp_utc),
                "bid": str(quote.bid),
                "ask": str(quote.ask),
                "mid": str(quote.mid),
                "source": quote.source,
                "price_point": "bar open",
            },
            "buy": self._fill_row(legs[0]),
            "sell": self._fill_row(legs[1]),
            "spread_cost_gbp": str(spread),
            "slippage_cost_gbp": str(slippage),
            "realized_pnl_gbp": str(realized),
            "round_trip_loss_gbp": str(-realized),
            "cash_before_gbp": str(broker.initial_cash_gbp),
            "cash_after_gbp": str(broker.cash_gbp),
            "cash_discrepancy_gbp": str(discrepancy),
            "risk_decisions": [d.code for d in decisions],
            "dataset_hash": canonical_hash(self._dataset_files()),
        }

    @staticmethod
    def _risk_error(decision: RiskDecision) -> PlatformError:
        details = {"sibling_code": decision.code, "sibling_message": decision.message}
        if decision.code == "STALE_QUOTE_GUARD":
            return StaleData("sibling risk gate rejected a stale FX quote", details=details)
        if decision.code == "MISSING_QUOTE":
            return MissingMarketData("sibling risk gate found no executable FX quote", details=details)
        if decision.code == "INVALID_ORDER_UNITS":
            return ValidationFailure("sibling risk gate rejected the order units", details=details)
        return PolicyDenied(f"sibling FX risk gate blocked the order: {decision.code}", details=details)

    # -- public: strategy replay -------------------------------------------

    def run_strategy(
        self,
        strategy: str = "hybrid_regime",
        *,
        pairs: Optional[Sequence[str]] = None,
        cost_regime: str = "retail_base",
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        walk_forward_folds: Optional[int] = None,
        include_ledger: bool = False,
    ) -> StrategyRun:
        """Replay a sibling GBP FX strategy on the synthetic fixture, net of costs.

        ``walk_forward_folds`` (default 4 on the full fixture, 0 on a sub-window)
        adds the sibling's chronological expanding out-of-sample evaluation and
        sets the train/test boundary dates. ``include_ledger`` adds every fill
        and financing event to ``results['ledger']``.
        """
        if not isinstance(strategy, str) or strategy not in SUPPORTED_STRATEGIES:
            raise CapabilityUnsupported(
                f"strategy {strategy!r} is not provided by the sibling FX engine",
                details={"supported": list(SUPPORTED_STRATEGIES)},
            )
        cfg = self._config(cost_regime, pairs)
        start_utc = _utc(start, "start") if start is not None else None
        end_utc = _utc(end, "end") if end is not None else None
        if start_utc is not None and end_utc is not None and start_utc >= end_utc:
            raise ValidationFailure("start must be before end")
        windowed = start_utc is not None or end_utc is not None
        if walk_forward_folds is None:
            folds = 0 if windowed else 4
        elif isinstance(walk_forward_folds, bool) or not isinstance(walk_forward_folds, int):
            raise ValidationFailure("walk_forward_folds must be an integer")
        else:
            folds = walk_forward_folds
        if folds < 0 or folds > _MAX_WALK_FORWARD_FOLDS:
            raise ValidationFailure(f"walk_forward_folds must be within [0, {_MAX_WALK_FORWARD_FOLDS}]")
        if folds and windowed:
            raise ValidationFailure(
                "sibling walk-forward always spans the full fixture; omit start/end or set walk_forward_folds=0"
            )

        dataset_files = self._dataset_files()
        store = self._open_store()
        try:
            metadata = dict(store.metadata)
            data_quality = self._data_quality(store, cfg)
            if len(store.list_timestamps(cfg.pairs, start_utc=start_utc, end_utc=end_utc)) < 2:
                raise MissingMarketData(
                    "sibling fixture has fewer than two executable bars in the requested window",
                    details={
                        "fixture_start_utc": metadata.get("start_utc"),
                        "fixture_end_utc": metadata.get("end_utc"),
                    },
                )
            replay = FXBacktestSimulator(cfg).run(
                store=store,
                strategy=strategy,
                start_utc=start_utc,
                end_utc=end_utc,
                correlation_id=_CORRELATION_ID,
            )
            metrics = compute_performance_metrics(replay, bars_per_year=cfg.strategy.bars_per_year)
            walk_forward = run_walk_forward(cfg, store, strategy=strategy, num_folds=folds) if folds else None
        except PlatformError:
            raise
        except _SIBLING_ERRORS as exc:
            raise IntegrationFailure(f"{self.capability}: sibling FX replay failed: {exc}") from exc
        finally:
            store.close()

        if not replay.reconciliation_ok:
            raise IntegrationFailure(
                "sibling FX replay failed its exact cash reconciliation",
                details={"cash_discrepancy_gbp": str(replay.cash_discrepancy_gbp)},
            )

        seed = int(cfg.seed)
        parameters: dict[str, Any] = {
            "strategy": strategy,
            "pairs": list(cfg.pairs),
            "cost_regime": cfg.costs.regime_name,
            "start_utc": format_utc(start_utc) if start_utc else None,
            "end_utc": format_utc(end_utc) if end_utc else None,
            "walk_forward_folds": folds,
            "include_ledger": bool(include_ledger),
            "account_currency": cfg.account_currency,
            "initial_cash_gbp": str(cfg.initial_cash_gbp),
            "strategy_config": _plain(asdict(cfg.strategy)),
            "risk_limits": _plain(asdict(cfg.risk)),
        }
        results = self._results(cfg, replay, metrics.to_dict(), metadata, data_quality, dataset_files)
        results["walk_forward"] = walk_forward.to_dict() if walk_forward is not None else None
        if include_ledger:
            results["ledger"] = {
                "fills": [self._fill_row(f) for f in replay.fills],
                "rollover_events": [
                    {
                        "timestamp_utc": format_utc(ev.timestamp_utc),
                        "pair": ev.pair,
                        "units": str(ev.units),
                        "swap_days": ev.multiplier,
                        "annual_rate_diff": str(ev.annual_rate_diff),
                        "broker_markup_bps": str(ev.broker_markup_bps),
                        "rollover_pnl_gbp": str(ev.rollover_pnl_gbp),
                    }
                    for ev in replay.rollover_events
                ],
            }

        dataset_hash = canonical_hash(dataset_files)
        fingerprint = canonical_hash(
            {"dataset_hash": dataset_hash, "parameters": parameters, "seed": seed, "results": results}
        )
        boundaries: dict[str, Any] = {}
        if walk_forward is not None and walk_forward.folds:
            first, last = walk_forward.folds[0], walk_forward.folds[-1]
            boundaries = {
                "train_start": first.train_start_utc.date(),
                "train_end": first.train_end_utc.date(),
                "test_start": first.oos_start_utc.date(),
                "test_end": last.oos_end_utc.date(),
            }
        return StrategyRun(
            run_id=f"21-{strategy}-{fingerprint[:16]}",
            strategy=strategy,
            project=self.project_dir,
            universe=list(cfg.pairs),
            dataset_hash=dataset_hash,
            code_revision=_sibling_revision(self.settings.siblings),
            parameters=parameters,
            seed=seed,
            cost_model=self._cost_model(cfg),
            results=results,
            assumptions=self._assumptions(cfg, walk_forward is not None),
            limitations=list(self.limitations),
            fingerprint=fingerprint,
            **boundaries,
        )

    # -- result shaping ----------------------------------------------------

    def _data_quality(self, store: FXQuoteStore, cfg: EngineConfig) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for pair in cfg.pairs:
            candles = validate_candles(store.get_executable_candles(pair, include_missing=True))
            reference = validate_reference_rates(store.get_reference_rates(pair))
            if not candles.is_valid or not reference.is_valid:
                raise IntegrationFailure(
                    f"{self.capability}: sibling fixture failed validation for {pair}",
                    details={"errors": (candles.errors + reference.errors)[:5]},
                )
            out[pair] = {
                "executable_bars": candles.total_rows,
                "missing_bars": candles.missing_rows,
                "reference_fixings_not_executable": reference.total_rows,
            }
        return out

    @staticmethod
    def _fill_row(fill: FillRecord) -> dict[str, Any]:
        return {
            "fill_id": fill.fill_id,
            "timestamp_utc": format_utc(fill.timestamp_utc),
            "pair": fill.pair,
            "side": fill.side.value,
            "units": str(fill.units),
            "execution_price": str(fill.execution_price),
            "mid_price": str(fill.mid_price),
            "spread_cost_gbp": str(fill.spread_cost_gbp),
            "slippage_cost_gbp": str(fill.slippage_cost_gbp),
            "realized_pnl_gbp": str(fill.realized_pnl_gbp),
            "session": fill.session.value,
        }

    @staticmethod
    def _snapshot_row(snapshot: PortfolioSnapshot) -> dict[str, Any]:
        return {
            "timestamp_utc": format_utc(snapshot.timestamp_utc),
            "equity_gbp": str(snapshot.equity_gbp),
            "cash_gbp": str(snapshot.cash_gbp),
            "unrealized_pnl_gbp": str(snapshot.unrealized_pnl_gbp),
            "used_margin_gbp": str(snapshot.used_margin_gbp),
            "free_margin_gbp": str(snapshot.free_margin_gbp),
            "gross_exposure_gbp": str(snapshot.gross_exposure_gbp),
            "net_gbp_exposure": str(snapshot.net_gbp_exposure),
            "by_currency": [
                {
                    "currency": exp.currency,
                    "native_amount": str(exp.native_amount),
                    "gbp_equivalent": str(exp.gbp_equivalent),
                }
                for exp in snapshot.currency_exposures
            ],
        }

    def _results(
        self,
        cfg: EngineConfig,
        replay: SimulationResult,
        metrics: dict[str, Any],
        metadata: dict[str, Any],
        data_quality: dict[str, Any],
        dataset_files: dict[str, str],
    ) -> dict[str, Any]:
        zero = Decimal("0.00")
        final = replay.snapshots[-1]
        spread_total = Decimal(str(metrics["total_spread_cost_gbp"]))
        slippage_total = Decimal(str(metrics["total_slippage_cost_gbp"]))

        by_pair: dict[str, Any] = {}
        direction: dict[str, Any] = {}
        violations = 0
        for pair in replay.pairs:
            spec = get_pair_spec(pair)
            fills = [f for f in replay.fills if f.pair == pair]
            rolls = [r for r in replay.rollover_events if r.pair == pair]
            buys = [f for f in fills if f.side is OrderSide.BUY]
            sells = [f for f in fills if f.side is OrderSide.SELL]
            half_tick = Decimal(1).scaleb(-spec.price_decimals) / Decimal("2")
            # Adverse move of the fill against the mid: BUY above mid, SELL below mid.
            adverse = [
                (f.execution_price - f.mid_price) if f.side is OrderSide.BUY else (f.mid_price - f.execution_price)
                for f in fills
            ]
            violations += sum(1 for move in adverse if move < -half_tick)
            by_pair[pair] = {
                "base_currency": spec.base,
                "quote_currency": spec.quote,
                "price_convention": f"{spec.quote} per 1 {spec.base}",
                "units_currency": spec.base,
                "pip_size": str(spec.pip_size),
                "price_decimals": spec.price_decimals,
                "fills": len(fills),
                "buys": len(buys),
                "sells": len(sells),
                "traded_base_units": str(sum((f.units for f in fills), Decimal("0"))),
                "net_position_base_units": str(
                    sum((f.units for f in buys), Decimal("0")) - sum((f.units for f in sells), Decimal("0"))
                ),
                "spread_cost_gbp": str(quantize_money(sum((f.spread_cost_gbp for f in fills), zero))),
                "slippage_cost_gbp": str(quantize_money(sum((f.slippage_cost_gbp for f in fills), zero))),
                "realized_pnl_gbp": str(quantize_money(sum((f.realized_pnl_gbp for f in fills), zero))),
                "rollover_pnl_gbp": str(quantize_money(sum((r.rollover_pnl_gbp for r in rolls), zero))),
                "rollover_events": len(rolls),
                "rollover_swap_days": sum(r.multiplier for r in rolls),
            }
            direction[pair] = {
                "buys_checked": len(buys),
                "sells_checked": len(sells),
                "min_adverse_fill_pips": str(min(adverse) / spec.pip_size) if adverse else None,
                "max_adverse_fill_pips": str(max(adverse) / spec.pip_size) if adverse else None,
            }

        peak_gross = max(replay.snapshots, key=lambda s: s.gross_exposure_gbp)
        max_abs: dict[str, Decimal] = {}
        for snapshot in replay.snapshots:
            for exp in snapshot.currency_exposures:
                if abs(exp.gbp_equivalent) > max_abs.get(exp.currency, zero):
                    max_abs[exp.currency] = abs(exp.gbp_equivalent)

        return {
            "fixture_clock_utc": metadata.get("as_of_utc"),
            "window": {
                "start_utc": format_utc(replay.start_utc),
                "end_utc": format_utc(replay.end_utc),
                "bars": len(replay.snapshots),
                "bar_interval": metadata.get("bar_interval"),
                "timestamp_semantics": metadata.get("timestamp_semantics"),
            },
            "performance": {
                key: metrics[key]
                for key in (
                    "total_return",
                    "cagr",
                    "annualized_vol",
                    "sharpe_ratio",
                    "sortino_ratio",
                    "max_drawdown",
                    "calmar_ratio",
                    "trade_count",
                    "win_rate",
                    "circuit_breaker_tripped",
                )
            },
            "pnl_gbp": {
                "initial_cash": str(replay.initial_cash_gbp),
                "final_cash": str(replay.final_cash_gbp),
                "final_equity": str(replay.final_equity_gbp),
                "net_pnl": str(replay.final_equity_gbp - replay.initial_cash_gbp),
                "realized_pnl": str(metrics["total_realized_pnl_gbp"]),
                "rollover_pnl": str(metrics["total_rollover_pnl_gbp"]),
                "unrealized_pnl": str(final.unrealized_pnl_gbp),
                "cash_discrepancy": str(replay.cash_discrepancy_gbp),
                "reconciliation_ok": replay.reconciliation_ok,
            },
            "costs_gbp": {
                "spread_cost": str(spread_total),
                "slippage_cost": str(slippage_total),
                "transaction_cost": str(spread_total + slippage_total),
                "financing_rollover_pnl": str(metrics["total_rollover_pnl_gbp"]),
                "rollover_events": len(replay.rollover_events),
                "note": "spread and slippage are embedded in fill prices (already inside realized P&L); "
                "financing is a separate signed cash flow (negative = net cost)",
            },
            "by_pair": by_pair,
            "quote_direction": {
                "rule": "BUY fills at mid + half-spread + slippage, SELL fills at mid - half-spread - slippage",
                "tolerance": "half a price tick (sibling quantises fill prices to the pair's price decimals)",
                "fills_checked": len(replay.fills),
                "violations": violations,
                "by_pair": direction,
            },
            "currency_exposure": {
                "method": "+Q units of BASE/QUOTE = +Q BASE and -Q x mid QUOTE; GBP equivalents at mid "
                "(gbp_fx.rates.compute_currency_exposures)",
                "final": self._snapshot_row(final),
                "peak_gross": self._snapshot_row(peak_gross),
                "max_abs_gbp_equivalent": {ccy: str(value) for ccy, value in sorted(max_abs.items())},
            },
            "risk_decisions": dict(sorted(Counter(d.code for d in replay.risk_decisions).items())),
            "data_quality": data_quality,
            "dataset_files": dataset_files,
            "sibling_dataset_hash": metadata.get("dataset_hash"),
            "sibling_config_hash": cfg.config_hash(),
            "synthetic": bool(metadata.get("is_synthetic", True)),
        }

    @staticmethod
    def _cost_model(cfg: EngineConfig) -> dict[str, Any]:
        model: dict[str, Any] = _plain(asdict(cfg.costs))
        model.update(
            {
                "fill_price": "mid +/- (ask - bid)/2 x spread_multiplier x session_multiplier +/- slippage_pips x pip_size",
                "session_multipliers": "rollover window x rollover_spread_multiplier; Tokyo/Sydney x "
                "off_hours_spread_multiplier; otherwise 1",
                "financing": "notional_gbp x ((base_rate - quote_rate) x sign(units) - markup) x swap_days / 365 "
                "at each 17:00 America/New_York cutoff; Wednesday counts 3 days when wednesday_triple_rollover",
                "cost_currency": "GBP (quote-currency amounts converted at the mid by gbp_fx.rates.convert_amount_to_gbp)",
                "commission": "none modelled by the sibling",
            }
        )
        return model

    @staticmethod
    def _assumptions(cfg: EngineConfig, has_walk_forward: bool) -> list[str]:
        pairs = []
        for pair in cfg.pairs:
            spec = get_pair_spec(pair)
            pairs.append(f"{pair} = {spec.quote} per 1 {spec.base} (pip {spec.pip_size})")
        notes = [
            "pair conventions: " + "; ".join(pairs) + "; order and position units are in the BASE currency "
            "(positive = long base / short quote)",
            f"account and P&L currency is {cfg.account_currency}: P&L arises in the pair's QUOTE currency and is "
            "converted to GBP at the mid by the sibling (USD and JPY divide by GBP/USD and GBP/JPY; EUR/GBP P&L "
            "is already GBP)",
            "signals use bars up to bar t close and execute at bar t+1 open on executable bid/ask quotes; "
            "reference fixings are never executable",
            "synthetic fixture generated with seed 42 (the reported seed); the replay itself has no randomness, "
            "so equal inputs give an equal fingerprint",
            "money fields are exact Decimal strings quantised to 0.01 (ROUND_HALF_EVEN); performance ratios are "
            "floats rounded by the sibling to 6 dp (returns, volatility, drawdown) or 4 dp (Sharpe, Sortino, "
            "Calmar, win rate) - compare with an absolute tolerance of 1e-6",
            "bar timestamps are bar-open UTC; annualisation uses the sibling's 1560 four-hour bars per year",
            "fx_rate/convert use the bar-OPEN bid/ask of the latest fixture bar at or before as_of (no look-ahead) "
            f"and reject quotes older than {cfg.risk.max_quote_staleness_seconds}s; converting INTO GBP uses the "
            "sibling's rate_to_gbp (ledger-identical), other directions use its invert_quote/derive_cross_quote, "
            "whose mid is the midpoint of the derived bid/ask (differs from 1/mid by O(spread^2), below 1e-8 relative)",
        ]
        if has_walk_forward:
            notes.append(
                "train/test dates come from the sibling's expanding walk-forward: train = first fold history, "
                "test = first out-of-sample bar to last; the boundary is intraday, so train_end and test_start can "
                "share a calendar date (exact UTC timestamps are in results['walk_forward']['folds']); each "
                "out-of-sample fold restarts from initial cash after an indicator warm-up"
            )
        else:
            notes.append("no train/test split was run for this window; results are a single in-sample replay")
        return notes

    # -- contract ----------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        run = self.run_strategy("hybrid_regime")
        results = run.results
        thousand = Decimal("1000")
        usd_bid = self.convert(thousand, "GBP", "USD", use_side="bid")
        usd_mid = self.convert(thousand, "GBP", "USD", use_side="mid")
        back_bid = self.convert(usd_bid, "USD", "GBP", use_side="bid")
        gbp_usd = self.fx_rate("GBP", "USD")
        eur_jpy = self.fx_rate("EUR", "JPY")
        with_costs = self.quote_round_trip("GBP/USD", Decimal("100000"))
        no_costs = self.quote_round_trip("GBP/USD", Decimal("100000"), cost_regime="zero_cost")
        try:
            self.convert(thousand, "GBP", "CHF")
            missing_pair = "no error raised"
        except MissingFX as exc:
            missing_pair = exc.code
        if results["quote_direction"]["violations"] != 0 or missing_pair != MissingFX.code:
            raise IntegrationFailure(f"{self.capability}: sibling FX proof failed")
        if not (usd_bid <= usd_mid and back_bid < thousand):
            raise IntegrationFailure(f"{self.capability}: bid/ask conversion direction is wrong")
        summary = {
            "run_fingerprint": run.fingerprint,
            "dataset_hash": run.dataset_hash,
            "fixture_clock_utc": results["fixture_clock_utc"],
            "window": results["window"],
            "pair_conventions": {p: v["price_convention"] for p, v in results["by_pair"].items()},
            "units_currency": {p: v["units_currency"] for p, v in results["by_pair"].items()},
            "performance": results["performance"],
            "pnl_gbp": results["pnl_gbp"],
            "costs_gbp": {k: v for k, v in results["costs_gbp"].items() if k != "note"},
            "quote_direction_violations": results["quote_direction"]["violations"],
            "walk_forward": {
                "train_start": run.train_start.isoformat() if run.train_start else None,
                "train_end": run.train_end.isoformat() if run.train_end else None,
                "test_start": run.test_start.isoformat() if run.test_start else None,
                "test_end": run.test_end.isoformat() if run.test_end else None,
                "stitched_oos_return": results["walk_forward"]["stitched_oos_return"],
                "stitched_oos_sharpe": results["walk_forward"]["stitched_oos_sharpe"],
                "total_oos_trades": results["walk_forward"]["total_oos_trades"],
            },
            "final_currency_exposure": results["currency_exposure"]["final"]["by_currency"],
            "conversion": {
                "gbp_usd_rate": {
                    "bid": str(gbp_usd.bid),
                    "ask": str(gbp_usd.ask),
                    "mid": str(gbp_usd.mid),
                    "timestamp_utc": format_utc(gbp_usd.timestamp),
                },
                "gbp_1000_to_usd_bid": str(usd_bid),
                "gbp_1000_to_usd_mid": str(usd_mid),
                "round_trip_back_to_gbp_bid": str(back_bid),
                "eur_jpy_cross_mid": str(quantize_rate(eur_jpy.mid, "EUR/JPY")),
                "eur_jpy_path": eur_jpy.triangulation_path,
                "gbp_chf": missing_pair,
            },
            "round_trip_100000_gbp_usd": {
                "retail_base_loss_gbp": with_costs["round_trip_loss_gbp"],
                "retail_base_spread_cost_gbp": with_costs["spread_cost_gbp"],
                "retail_base_slippage_cost_gbp": with_costs["slippage_cost_gbp"],
                "zero_cost_loss_gbp": no_costs["round_trip_loss_gbp"],
                "buy_price": with_costs["buy"]["execution_price"],
                "sell_price": with_costs["sell"]["execution_price"],
                "mid_price": with_costs["quote"]["mid"],
            },
        }
        return self.evidence(
            invoked=[
                "gbp_fx.config.load_config(configs/default_gbp_fx.json)",
                "gbp_fx.analytics.walk_forward.default_cost_regimes",
                "gbp_fx.data.store.FXQuoteStore.load_fixture_directory(fixtures/synth_gbp_fx)",
                "gbp_fx.data.validation.validate_candles / validate_reference_rates",
                "gbp_fx.execution.simulator.FXBacktestSimulator.run",
                "gbp_fx.analytics.metrics.compute_performance_metrics",
                "gbp_fx.analytics.walk_forward.run_walk_forward",
                "gbp_fx.execution.brokers.LocalPaperFXBroker.submit_order",
                "gbp_fx.rates.rate_to_gbp / invert_quote / derive_cross_quote",
            ],
            summary=summary,
        )
