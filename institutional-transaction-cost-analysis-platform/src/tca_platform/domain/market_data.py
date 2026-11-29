"""Strict non-lookahead as-of market data alignment, benchmark computation, and market regime classification."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from datetime import datetime, timedelta
from decimal import Decimal
import math
from typing import Dict, List, Optional, Sequence, Tuple

from .config import TCAConfig
from .models import (
    BenchmarkObservation,
    BenchmarkSet,
    DataQualityStatus,
    MarketQuote,
    MarketRegime,
    MarketTrade,
)


class MarketTapeIndex:
    """Indexed read-only view over market quotes and trades with strict non-lookahead semantics."""

    def __init__(
        self,
        quotes: Sequence[MarketQuote],
        trades: Sequence[MarketTrade],
        config: TCAConfig,
    ) -> None:
        self._config = config
        self._quotes_by_inst: Dict[str, List[MarketQuote]] = {}
        self._quote_ts_by_inst: Dict[str, List[datetime]] = {}
        self._trades_by_inst: Dict[str, List[MarketTrade]] = {}
        self._trade_ts_by_inst: Dict[str, List[datetime]] = {}

        for q in quotes:
            self._quotes_by_inst.setdefault(q.instrument, []).append(q)
        for inst, q_list in self._quotes_by_inst.items():
            q_list.sort(key=lambda x: x.ts)
            self._quote_ts_by_inst[inst] = [x.ts for x in q_list]

        for t in trades:
            self._trades_by_inst.setdefault(t.instrument, []).append(t)
        for inst, t_list in self._trades_by_inst.items():
            t_list.sort(key=lambda x: x.ts)
            self._trade_ts_by_inst[inst] = [x.ts for x in t_list]

    def asof_quote(
        self,
        instrument: str,
        target_ts: datetime,
        *,
        currency: Optional[str] = None,
        max_age_seconds: Optional[int] = None,
    ) -> Tuple[Optional[MarketQuote], DataQualityStatus, Tuple[str, ...], Optional[Decimal]]:
        """Return latest quote with quote.ts <= target_ts; NEVER returns a future quote."""
        q_list = self._quotes_by_inst.get(instrument)
        if not q_list:
            return None, DataQualityStatus.INSUFFICIENT_DATA, ("NO_QUOTES_FOR_INSTRUMENT",), None

        ts_list = self._quote_ts_by_inst[instrument]
        idx = bisect_right(ts_list, target_ts) - 1
        if idx < 0:
            # Quotes exist for this instrument, but ONLY strictly after target_ts.
            return None, DataQualityStatus.INSUFFICIENT_DATA, ("NO_PRIOR_QUOTE_LOOKAHEAD_BLOCKED",), None

        # Walk backward if currency filter is specified
        chosen: Optional[MarketQuote] = None
        while idx >= 0:
            cand = q_list[idx]
            if currency is None or cand.currency == currency:
                chosen = cand
                break
            idx -= 1

        if chosen is None:
            return None, DataQualityStatus.INSUFFICIENT_DATA, ("NO_PRIOR_QUOTE_IN_CURRENCY",), None

        age_seconds = Decimal(str(round((target_ts - chosen.ts).total_seconds(), 6)))
        limit = self._config.max_quote_age_seconds if max_age_seconds is None else max_age_seconds
        if age_seconds > Decimal(limit):
            return None, DataQualityStatus.INSUFFICIENT_DATA, ("STALE_QUOTE",), age_seconds

        return chosen, DataQualityStatus.VALID, (), age_seconds

    def markout_quote(
        self,
        instrument: str,
        exec_ts: datetime,
        horizon_seconds: int,
        *,
        currency: Optional[str] = None,
    ) -> Optional[MarketQuote]:
        """Return as-of quote at exec_ts + horizon_seconds, requiring tape progress past exec_ts."""
        target_ts = exec_ts + timedelta(seconds=horizon_seconds)
        quote, status, _, _ = self.asof_quote(instrument, target_ts, currency=currency)
        if quote is None or status != DataQualityStatus.VALID:
            return None
        if quote.ts <= exec_ts:
            # Tape did not advance past exec_ts, so post-trade markout cannot be observed.
            return None
        return quote

    def interval_vwap(
        self,
        instrument: str,
        start_ts: datetime,
        end_ts: datetime,
        *,
        currency: Optional[str] = None,
    ) -> Tuple[BenchmarkObservation, Decimal]:
        """Compute volume-weighted average market trade price over [start_ts, end_ts]."""
        t_list = self._trades_by_inst.get(instrument, [])
        if not t_list:
            return (
                BenchmarkObservation(
                    name="interval_vwap",
                    price=None,
                    reference_ts=None,
                    status=DataQualityStatus.INSUFFICIENT_DATA,
                    reason_codes=("NO_TRADES_FOR_INSTRUMENT",),
                    observation_count=0,
                ),
                Decimal("0"),
            )

        ts_list = self._trade_ts_by_inst[instrument]
        lo = bisect_left(ts_list, start_ts)
        hi = bisect_right(ts_list, end_ts)
        window = [
            t for t in t_list[lo:hi]
            if currency is None or t.currency == currency
        ]
        total_vol = sum((t.size for t in window), Decimal("0"))

        if len(window) < self._config.min_vwap_trades or total_vol <= Decimal("0"):
            return (
                BenchmarkObservation(
                    name="interval_vwap",
                    price=None,
                    reference_ts=window[-1].ts if window else None,
                    status=DataQualityStatus.INSUFFICIENT_DATA,
                    reason_codes=("INSUFFICIENT_VWAP_TRADES",),
                    observation_count=len(window),
                ),
                total_vol,
            )

        notional = sum((t.price * t.size for t in window), Decimal("0"))
        vwap_px = self._config.quantize_price(notional / total_vol)
        return (
            BenchmarkObservation(
                name="interval_vwap",
                price=vwap_px,
                reference_ts=window[-1].ts,
                status=DataQualityStatus.VALID,
                reason_codes=(),
                observation_count=len(window),
            ),
            total_vol,
        )

    def interval_twap(
        self,
        instrument: str,
        start_ts: datetime,
        end_ts: datetime,
        *,
        currency: Optional[str] = None,
    ) -> BenchmarkObservation:
        """Compute piecewise-constant time-weighted average mid-price over [start_ts, end_ts]."""
        q_list = self._quotes_by_inst.get(instrument, [])
        if not q_list:
            return BenchmarkObservation(
                name="interval_twap",
                price=None,
                reference_ts=None,
                status=DataQualityStatus.INSUFFICIENT_DATA,
                reason_codes=("NO_QUOTES_FOR_INSTRUMENT",),
                observation_count=0,
            )

        if end_ts == start_ts:
            quote, status, reasons, age = self.asof_quote(instrument, start_ts, currency=currency)
            if quote is None:
                return BenchmarkObservation(
                    name="interval_twap",
                    price=None,
                    reference_ts=None,
                    status=status,
                    reason_codes=reasons,
                    observation_count=0,
                    quote_age_seconds=age,
                )
            return BenchmarkObservation(
                name="interval_twap",
                price=self._config.quantize_price(quote.mid),
                reference_ts=quote.ts,
                status=DataQualityStatus.VALID,
                reason_codes=(),
                observation_count=1,
                quote_age_seconds=age,
            )

        # Gather active quote at start_ts (if valid) and quotes strictly inside (start_ts, end_ts]
        start_quote, start_status, _, _ = self.asof_quote(instrument, start_ts, currency=currency)
        ts_list = self._quote_ts_by_inst[instrument]
        lo = bisect_right(ts_list, start_ts)
        hi = bisect_right(ts_list, end_ts)
        in_window = [
            q for q in q_list[lo:hi]
            if currency is None or q.currency == currency
        ]

        points: List[Tuple[datetime, Decimal]] = []
        if start_quote is not None and start_status == DataQualityStatus.VALID:
            points.append((start_ts, start_quote.mid))
        for q in in_window:
            points.append((q.ts, q.mid))

        distinct_obs = len(in_window) + (1 if start_quote is not None and start_status == DataQualityStatus.VALID else 0)
        if distinct_obs < self._config.min_twap_quotes or not points:
            return BenchmarkObservation(
                name="interval_twap",
                price=None,
                reference_ts=points[-1][0] if points else None,
                status=DataQualityStatus.INSUFFICIENT_DATA,
                reason_codes=("INSUFFICIENT_TWAP_QUOTES",),
                observation_count=distinct_obs,
            )

        weighted_sum = Decimal("0")
        total_duration = Decimal("0")
        for idx, (pt_ts, mid_px) in enumerate(points):
            next_ts = points[idx + 1][0] if idx + 1 < len(points) else end_ts
            dt_sec = Decimal(str((next_ts - pt_ts).total_seconds()))
            if dt_sec > Decimal("0"):
                weighted_sum += mid_px * dt_sec
                total_duration += dt_sec

        if total_duration <= Decimal("0"):
            avg_mid = sum((p[1] for p in points), Decimal("0")) / Decimal(len(points))
        else:
            avg_mid = weighted_sum / total_duration

        return BenchmarkObservation(
            name="interval_twap",
            price=self._config.quantize_price(avg_mid),
            reference_ts=points[-1][0],
            status=DataQualityStatus.VALID,
            reason_codes=(),
            observation_count=distinct_obs,
        )

    def close_price(
        self,
        instrument: str,
        trading_date_ref: datetime,
        min_valid_ts: datetime,
        *,
        currency: Optional[str] = None,
    ) -> BenchmarkObservation:
        """Resolve official closing auction trade price for the UTC trading date.

        Falls back to last end-of-day quote >= min_valid_ts ONLY if explicitly marked DEGRADED.
        Never invents a close price if tape data is absent.
        """
        target_date = trading_date_ref.date()
        t_list = self._trades_by_inst.get(instrument, [])
        close_trades = [
            t
            for t in t_list
            if t.is_close_auction
            and t.ts.date() == target_date
            and (currency is None or t.currency == currency)
        ]
        if close_trades:
            total_vol = sum((t.size for t in close_trades), Decimal("0"))
            notional = sum((t.price * t.size for t in close_trades), Decimal("0"))
            px = self._config.quantize_price(notional / total_vol)
            return BenchmarkObservation(
                name="close",
                price=px,
                reference_ts=close_trades[-1].ts,
                status=DataQualityStatus.VALID,
                reason_codes=(),
                observation_count=len(close_trades),
            )

        # Check for end-of-day quote on the same date at or after min_valid_ts
        q_list = self._quotes_by_inst.get(instrument, [])
        same_day_quotes = [
            q
            for q in q_list
            if q.ts.date() == target_date
            and q.ts >= min_valid_ts
            and (currency is None or q.currency == currency)
        ]
        if same_day_quotes:
            last_q = same_day_quotes[-1]
            return BenchmarkObservation(
                name="close",
                price=self._config.quantize_price(last_q.mid),
                reference_ts=last_q.ts,
                status=DataQualityStatus.DEGRADED,
                reason_codes=("CLOSE_FALLBACK_TO_LAST_QUOTE",),
                observation_count=1,
            )

        return BenchmarkObservation(
            name="close",
            price=None,
            reference_ts=None,
            status=DataQualityStatus.INSUFFICIENT_DATA,
            reason_codes=("MISSING_CLOSE_PRICE",),
            observation_count=0,
        )

    def classify_market_regime(
        self,
        instrument: str,
        start_ts: datetime,
        end_ts: datetime,
        *,
        currency: Optional[str] = None,
        fx_to_reporting: Optional[Decimal] = None,
    ) -> Tuple[MarketRegime, Optional[Decimal], Optional[Decimal]]:
        """Classify tape conditions during [start_ts, end_ts] using spread, volatility, and top-of-book depth."""
        q_list = self._quotes_by_inst.get(instrument, [])
        if not q_list:
            return MarketRegime.INSUFFICIENT_DATA, None, None

        ts_list = self._quote_ts_by_inst[instrument]
        lo = bisect_left(ts_list, start_ts)
        hi = bisect_right(ts_list, end_ts)
        window = [
            q for q in q_list[lo:hi]
            if currency is None or q.currency == currency
        ]
        if not window:
            start_q, status, _, _ = self.asof_quote(instrument, start_ts, currency=currency)
            if start_q is not None and status == DataQualityStatus.VALID:
                window = [start_q]
            else:
                return MarketRegime.INSUFFICIENT_DATA, None, None

        avg_spread_bps = self._config.quantize_bps(
            sum((q.spread_bps for q in window), Decimal("0")) / Decimal(len(window))
        )

        # Realized mid-price return volatility in bps across consecutive window quotes
        realized_vol_bps: Optional[Decimal] = None
        if len(window) >= 3:
            returns_bps: List[float] = []
            for prev_q, curr_q in zip(window[:-1], window[1:]):
                if prev_q.mid > Decimal("0"):
                    ret = float((curr_q.mid - prev_q.mid) / prev_q.mid) * 10000.0
                    returns_bps.append(ret)
            if len(returns_bps) >= 2:
                mean_r = sum(returns_bps) / len(returns_bps)
                variance = sum((r - mean_r) ** 2 for r in returns_bps) / (len(returns_bps) - 1)
                # Window realized volatility scaled by sqrt(N_steps)
                vol = math.sqrt(variance) * math.sqrt(len(returns_bps))
                realized_vol_bps = self._config.quantize_bps(Decimal(f"{vol:.6f}"))

        fx_mult = fx_to_reporting if fx_to_reporting is not None else Decimal("1")
        avg_top_book_notional = (
            sum(((q.bid * q.bid_size + q.ask * q.ask_size) * fx_mult for q in window), Decimal("0"))
            / Decimal(len(window))
        )

        if avg_top_book_notional > Decimal("0") and avg_top_book_notional < self._config.illiquid_min_top_book_notional_gbp:
            regime = MarketRegime.ILLIQUID
        elif avg_spread_bps >= self._config.wide_spread_bps:
            regime = MarketRegime.WIDE_SPREAD
        elif realized_vol_bps is not None and realized_vol_bps >= self._config.volatile_realized_vol_bps:
            regime = MarketRegime.VOLATILE
        else:
            regime = MarketRegime.CALM

        return regime, avg_spread_bps, realized_vol_bps

    def compute_benchmark_set(
        self,
        instrument: str,
        currency: str,
        decision_ts: datetime,
        arrival_ts: datetime,
        completion_ts: datetime,
        *,
        fx_to_reporting: Optional[Decimal] = None,
    ) -> BenchmarkSet:
        """Compute all required benchmarks for a parent order strictly without lookahead."""
        dec_q, dec_status, dec_reasons, dec_age = self.asof_quote(instrument, decision_ts, currency=currency)
        decision_obs = BenchmarkObservation(
            name="decision",
            price=self._config.quantize_price(dec_q.mid) if dec_q is not None else None,
            reference_ts=dec_q.ts if dec_q is not None else None,
            status=dec_status,
            reason_codes=dec_reasons,
            observation_count=1 if dec_q is not None else 0,
            quote_age_seconds=dec_age,
        )

        arr_q, arr_status, arr_reasons, arr_age = self.asof_quote(instrument, arrival_ts, currency=currency)
        arrival_obs = BenchmarkObservation(
            name="arrival",
            price=self._config.quantize_price(arr_q.mid) if arr_q is not None else None,
            reference_ts=arr_q.ts if arr_q is not None else None,
            status=arr_status,
            reason_codes=arr_reasons,
            observation_count=1 if arr_q is not None else 0,
            quote_age_seconds=arr_age,
        )

        vwap_obs, tape_vol = self.interval_vwap(instrument, arrival_ts, completion_ts, currency=currency)
        twap_obs = self.interval_twap(instrument, arrival_ts, completion_ts, currency=currency)
        close_obs = self.close_price(instrument, completion_ts, completion_ts, currency=currency)
        regime, avg_spread_bps, realized_vol_bps = self.classify_market_regime(
            instrument,
            arrival_ts,
            completion_ts,
            currency=currency,
            fx_to_reporting=fx_to_reporting,
        )

        return BenchmarkSet(
            decision=decision_obs,
            arrival=arrival_obs,
            interval_vwap=vwap_obs,
            interval_twap=twap_obs,
            close=close_obs,
            market_regime=regime,
            avg_quoted_spread_bps=avg_spread_bps,
            realized_vol_bps=realized_vol_bps,
            tape_volume_in_window=tape_vol,
        )
