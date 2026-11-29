"""Long-only portfolio construction with single-name and sector concentration caps."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, ROUND_HALF_EVEN
from typing import Dict, List, Optional, Sequence

from ftse_quant.config import PortfolioConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.models import SignalSnapshot, TargetAllocation


WEIGHT_QUANT = Decimal("0.000001")


def is_rebalance_day(
    current_date: date,
    previous_date: Optional[date],
    frequency: str,
) -> bool:
    """Causal rebalance trigger using only ``previous_date`` and ``current_date``.

    Triggers on the first trading session of a new month, week, or quarter, or
    on the initial trading day when ``previous_date`` is None.
    """
    if previous_date is None:
        return True
    if frequency == "daily":
        return True
    if frequency == "weekly":
        return current_date.isocalendar()[:2] != previous_date.isocalendar()[:2]
    if frequency == "monthly":
        return (current_date.year, current_date.month) != (
            previous_date.year,
            previous_date.month,
        )
    if frequency == "quarterly":
        cur_q = (current_date.month - 1) // 3
        prev_q = (previous_date.month - 1) // 3
        return (current_date.year, cur_q) != (previous_date.year, prev_q)
    raise ValueError(f"Unsupported rebalance_frequency: {frequency}")


class PortfolioConstructor:
    """Translates point-in-time signals into constrained long-only target weights."""

    def __init__(self, config: PortfolioConfig) -> None:
        self._config = config

    @property
    def config(self) -> PortfolioConfig:
        return self._config

    def construct_target(
        self,
        store: PointInTimeStore,
        signals: Sequence[SignalSnapshot],
        signal_date: date,
        execution_date: date,
        correlation_id: str,
    ) -> TargetAllocation:
        eligible = [s for s in signals if s.eligible]
        if not eligible:
            return TargetAllocation(
                signal_date=signal_date,
                execution_date=execution_date,
                weights={},
                cash_weight=Decimal("1.000000"),
                correlation_id=correlation_id,
                diagnostics={"selected_count": 0, "reason": "NO_ELIGIBLE_SIGNALS"},
            )

        is_benchmark = all(s.strategy == "equal_weight" for s in eligible)
        investable_budget = Decimal("1") - self._config.cash_buffer
        if investable_budget <= Decimal("0"):
            raise ValueError("cash_buffer must be strictly less than 1.0.")

        if is_benchmark:
            n = len(eligible)
            raw_w = (investable_budget / Decimal(n)).quantize(
                WEIGHT_QUANT, rounding=ROUND_HALF_EVEN
            )
            weights = {s.ticker: raw_w for s in sorted(eligible, key=lambda x: x.ticker)}
            cash_w = Decimal("1") - sum(weights.values(), Decimal("0"))
            return TargetAllocation(
                signal_date=signal_date,
                execution_date=execution_date,
                weights=weights,
                cash_weight=cash_w.quantize(WEIGHT_QUANT, rounding=ROUND_HALF_EVEN),
                correlation_id=correlation_id,
                diagnostics={"selected_count": n, "weighting": "equal_weight_benchmark"},
            )

        # Active long-only strategy selection
        ranked = sorted(eligible, key=lambda s: (-s.score, s.ticker))
        selected = ranked[: self._config.top_n]

        raw_weights: Dict[str, Decimal] = {}
        if self._config.weighting == "inverse_vol":
            inv_vols = {
                s.ticker: Decimal("1") / Decimal(f"{max(0.05, s.realized_vol):.6f}")
                for s in selected
            }
            total_iv = sum(inv_vols.values(), Decimal("0"))
            for ticker, iv in inv_vols.items():
                raw_weights[ticker] = investable_budget * (iv / total_iv)
        else:
            eq = investable_budget / Decimal(len(selected))
            for s in selected:
                raw_weights[s.ticker] = eq

        # Enforce single-name and sector caps iteratively
        capped = self._apply_caps(store, raw_weights, investable_budget)
        quantized = {
            t: w.quantize(WEIGHT_QUANT, rounding=ROUND_HALF_EVEN)
            for t, w in sorted(capped.items())
            if w > Decimal("0")
        }
        total_w = sum(quantized.values(), Decimal("0"))
        if total_w > Decimal("1"):
            # Guard against rounding spillover
            scale = Decimal("1") / total_w
            quantized = {
                t: (w * scale).quantize(WEIGHT_QUANT, rounding=ROUND_HALF_EVEN)
                for t, w in quantized.items()
            }
            total_w = sum(quantized.values(), Decimal("0"))

        cash_w = (Decimal("1") - total_w).quantize(WEIGHT_QUANT, rounding=ROUND_HALF_EVEN)
        return TargetAllocation(
            signal_date=signal_date,
            execution_date=execution_date,
            weights=quantized,
            cash_weight=cash_w,
            correlation_id=correlation_id,
            diagnostics={
                "selected_count": len(quantized),
                "weighting": self._config.weighting,
                "eligible_count": len(eligible),
            },
        )

    def _apply_caps(
        self,
        store: PointInTimeStore,
        weights: Dict[str, Decimal],
        investable_budget: Decimal,
    ) -> Dict[str, Decimal]:
        w = dict(weights)
        sectors = {t: store.get_security(t).sector for t in w}
        max_single = self._config.max_single_weight
        max_sector = self._config.max_sector_weight

        for _ in range(10):
            changed = False
            # 1. Single-name cap
            excess = Decimal("0")
            uncapped: List[str] = []
            for t, val in w.items():
                if val > max_single:
                    excess += val - max_single
                    w[t] = max_single
                    changed = True
                elif val < max_single:
                    uncapped.append(t)

            if excess > Decimal("0") and uncapped:
                uncapped_sum = sum(w[t] for t in uncapped)
                if uncapped_sum > Decimal("0"):
                    for t in uncapped:
                        room = max_single - w[t]
                        add = min(room, excess * (w[t] / uncapped_sum))
                        w[t] += add

            # 2. Sector cap
            sector_totals: Dict[str, Decimal] = {}
            for t, val in w.items():
                sec = sectors[t]
                sector_totals[sec] = sector_totals.get(sec, Decimal("0")) + val

            for sec, sec_total in sector_totals.items():
                if sec_total > max_sector:
                    scale = max_sector / sec_total
                    for t in w:
                        if sectors[t] == sec:
                            w[t] = w[t] * scale
                    changed = True

            total_now = sum(w.values(), Decimal("0"))
            if total_now > investable_budget:
                scale = investable_budget / total_now
                for t in w:
                    w[t] = w[t] * scale
                changed = True

            if not changed:
                break

        return w
