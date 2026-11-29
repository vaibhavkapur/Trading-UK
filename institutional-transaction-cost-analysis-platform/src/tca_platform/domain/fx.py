"""Strict as-of FX conversion engine with staleness enforcement and triangulation."""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from .config import TCAConfig
from .models import DataQualityStatus, FxRate


class FxConverter:
    """Resolve timestamped as-of FX conversion rates without lookahead or silent fallbacks."""

    def __init__(self, rates: Sequence[FxRate], config: TCAConfig) -> None:
        self._config = config
        self._by_pair: Dict[Tuple[str, str], List[FxRate]] = {}
        self._ts_by_pair: Dict[Tuple[str, str], List[datetime]] = {}

        for r in rates:
            pair = (r.base_currency.upper(), r.quote_currency.upper())
            self._by_pair.setdefault(pair, []).append(r)

        for pair, r_list in self._by_pair.items():
            r_list.sort(key=lambda x: x.ts)
            self._ts_by_pair[pair] = [x.ts for x in r_list]

    def _lookup_direct(
        self,
        base_ccy: str,
        quote_ccy: str,
        target_ts: datetime,
    ) -> Tuple[Optional[Decimal], Optional[datetime], Optional[str]]:
        pair = (base_ccy, quote_ccy)
        r_list = self._by_pair.get(pair)
        if not r_list:
            return None, None, "MISSING"
        idx = bisect_right(self._ts_by_pair[pair], target_ts) - 1
        if idx < 0:
            return None, None, "NO_PRIOR_FX"
        chosen = r_list[idx]
        age = (target_ts - chosen.ts).total_seconds()
        if age > self._config.max_fx_age_seconds:
            return None, chosen.ts, "STALE_FX"
        return chosen.rate, chosen.ts, None

    def get_rate(
        self,
        from_currency: str,
        to_currency: str,
        target_ts: datetime,
    ) -> Tuple[Optional[Decimal], Optional[datetime], DataQualityStatus, Tuple[str, ...]]:
        """Return (rate, rate_ts, status, reason_codes) converting 1 unit of from_currency into to_currency."""
        src = from_currency.upper()
        dst = to_currency.upper()
        if src == dst:
            return Decimal("1"), target_ts, DataQualityStatus.VALID, ()

        # 1. Direct pair
        direct_rate, direct_ts, direct_err = self._lookup_direct(src, dst, target_ts)
        if direct_rate is not None:
            return direct_rate, direct_ts, DataQualityStatus.VALID, ()

        # 2. Inverse pair
        inv_rate, inv_ts, inv_err = self._lookup_direct(dst, src, target_ts)
        if inv_rate is not None and inv_rate > Decimal("0"):
            return (Decimal("1") / inv_rate), inv_ts, DataQualityStatus.VALID, ()

        # 3. Single-hop triangulation via USD or GBP
        for pivot in ("USD", "GBP", "EUR"):
            if pivot in (src, dst):
                continue
            leg1, ts1, _ = self._resolve_direct_or_inverse(src, pivot, target_ts)
            leg2, ts2, _ = self._resolve_direct_or_inverse(pivot, dst, target_ts)
            if leg1 is not None and leg2 is not None and ts1 is not None and ts2 is not None:
                return leg1 * leg2, min(ts1, ts2), DataQualityStatus.VALID, (f"FX_TRIANGULATED_VIA_{pivot}",)

        reasons: List[str] = []
        if direct_err == "STALE_FX" or inv_err == "STALE_FX":
            reasons.append("STALE_FX_RATE")
        elif direct_err == "NO_PRIOR_FX" or inv_err == "NO_PRIOR_FX":
            reasons.append("NO_PRIOR_FX_LOOKAHEAD_BLOCKED")
        else:
            reasons.append("MISSING_FX_RATE")
        return None, None, DataQualityStatus.INSUFFICIENT_DATA, tuple(reasons)

    def _resolve_direct_or_inverse(
        self,
        src: str,
        dst: str,
        target_ts: datetime,
    ) -> Tuple[Optional[Decimal], Optional[datetime], Optional[str]]:
        r, ts, err = self._lookup_direct(src, dst, target_ts)
        if r is not None:
            return r, ts, None
        inv, inv_ts, inv_err = self._lookup_direct(dst, src, target_ts)
        if inv is not None and inv > Decimal("0"):
            return Decimal("1") / inv, inv_ts, None
        return None, None, err or inv_err
