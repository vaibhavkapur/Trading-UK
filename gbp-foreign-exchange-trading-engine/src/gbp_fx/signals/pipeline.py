from __future__ import annotations

from decimal import Decimal
import math
from typing import Dict, List, Mapping, Sequence, Tuple

from gbp_fx.config import StrategyConfig
from gbp_fx.models import FXCandle, FXQuote, SignalOutput, get_pair_spec, quantize_units
from gbp_fx.rates import rate_to_gbp


SUPPORTED_STRATEGIES: Tuple[str, ...] = (
    "trend_following",
    "mean_reversion",
    "hybrid_regime",
)


def _ema(values: Sequence[float], window: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (window + 1.0)
    ema = values[0]
    for v in values[1:]:
        ema = alpha * v + (1.0 - alpha) * ema
    return ema


def _sma_std(values: Sequence[float]) -> Tuple[float, float]:
    n = len(values)
    if n == 0:
        return 0.0, 0.0
    mean = sum(values) / n
    if n < 2:
        return mean, 0.0
    var = sum((x - mean) ** 2 for x in values) / (n - 1)
    return mean, math.sqrt(max(var, 0.0))


def _realized_vol_annualized(mids: Sequence[float], lookback: int, bars_per_year: int) -> float:
    if len(mids) < 3:
        return 0.10
    slice_vals = mids[-(lookback + 1) :]
    rets: List[float] = []
    for i in range(1, len(slice_vals)):
        if slice_vals[i - 1] > 0 and slice_vals[i] > 0:
            rets.append(math.log(slice_vals[i] / slice_vals[i - 1]))
    if len(rets) < 2:
        return 0.10
    _, std = _sma_std(rets)
    ann = std * math.sqrt(float(bars_per_year))
    # Clamp to avoid division-by-zero or extreme leverage spikes on quiet windows
    return max(0.03, min(0.60, ann))


class SignalPipeline:
    """Strictly causal lagged FX signal generator with volatility-targeted sizing.

    Every signal evaluated at `signal_timestamp_utc` consumes ONLY non-missing
    executable candles with `timestamp_utc <= signal_timestamp_utc`, ensuring
    zero lookahead bias. Signals generated at bar `t` close are executed on
    bar `t+1` open.
    """

    def __init__(self, config: StrategyConfig) -> None:
        self._cfg = config

    def compute_signal(
        self,
        pair: str,
        history: Sequence[FXCandle],
        strategy: str,
        equity_gbp: Decimal,
        quotes_for_sizing: Mapping[str, FXQuote],
        current_position_units: Decimal = Decimal("0"),
    ) -> SignalOutput:
        """Compute lagged signal and volatility-targeted base-currency units."""
        if strategy not in SUPPORTED_STRATEGIES:
            raise ValueError(f"Unknown strategy {strategy!r}; expected one of {SUPPORTED_STRATEGIES}")

        valid_bars = [c for c in history if not c.is_missing]
        if not valid_bars:
            raise ValueError(f"No valid executable history provided for {pair}")

        latest = valid_bars[-1]
        mids = [float(c.mid_close) for c in valid_bars]
        min_required = max(self._cfg.trend_slow_window, self._cfg.mr_window, self._cfg.vol_lookback_bars) + 1

        ann_vol = _realized_vol_annualized(mids, self._cfg.vol_lookback_bars, self._cfg.bars_per_year)
        ann_vol_dec = Decimal(f"{ann_vol:.6f}")

        if len(mids) < min_required:
            return SignalOutput(
                pair=pair,
                signal_timestamp_utc=latest.timestamp_utc,
                strategy=strategy,
                direction=0,
                strength=Decimal("0"),
                realized_vol_ann=ann_vol_dec,
                target_units=Decimal("0"),
                reason=f"warmup ({len(mids)}/{min_required} bars)",
            )

        if strategy == "trend_following":
            direction, strength, reason = self._trend_signal(mids)
        elif strategy == "mean_reversion":
            direction, strength, reason = self._mean_reversion_signal(mids, current_position_units)
        else:
            direction, strength, reason = self._hybrid_signal(mids, current_position_units)

        target_units = self._volatility_sized_units(
            pair=pair,
            direction=direction,
            strength=strength,
            ann_vol=ann_vol,
            equity_gbp=equity_gbp,
            quotes=quotes_for_sizing,
        )

        return SignalOutput(
            pair=pair,
            signal_timestamp_utc=latest.timestamp_utc,
            strategy=strategy,
            direction=direction,
            strength=strength,
            realized_vol_ann=ann_vol_dec,
            target_units=target_units,
            reason=reason,
        )

    def _trend_signal(self, mids: Sequence[float]) -> Tuple[int, Decimal, str]:
        fast = _ema(mids[-self._cfg.trend_slow_window * 2 :], self._cfg.trend_fast_window)
        slow = _ema(mids[-self._cfg.trend_slow_window * 2 :], self._cfg.trend_slow_window)
        sep_bps = ((fast - slow) / slow) * 10000.0 if slow > 0 else 0.0
        threshold = float(self._cfg.trend_min_separation_bps)

        if abs(sep_bps) < threshold:
            return 0, Decimal("0"), f"trend_neutral (sep={sep_bps:.1f}bps)"
        direction = 1 if sep_bps > 0 else -1
        # Scale conviction smoothly between 0.35 and 1.0
        raw_strength = min(1.0, max(0.35, abs(sep_bps) / (threshold * 6.0)))
        return direction, Decimal(f"{direction * raw_strength:.4f}"), f"ema_cross (sep={sep_bps:.1f}bps)"

    def _mean_reversion_signal(
        self,
        mids: Sequence[float],
        current_units: Decimal,
    ) -> Tuple[int, Decimal, str]:
        window_vals = mids[-self._cfg.mr_window :]
        mean, std = _sma_std(window_vals)
        if std <= 1e-12:
            return 0, Decimal("0"), "mr_zero_vol"
        z = (mids[-1] - mean) / std
        entry_z = float(self._cfg.mr_entry_z)
        exit_z = float(self._cfg.mr_exit_z)

        if z >= entry_z:
            conv = min(1.0, max(0.4, (z - entry_z + 0.5) / 1.5))
            return -1, Decimal(f"{-conv:.4f}"), f"mr_overbought (z={z:.2f})"
        if z <= -entry_z:
            conv = min(1.0, max(0.4, (-z - entry_z + 0.5) / 1.5))
            return 1, Decimal(f"{conv:.4f}"), f"mr_oversold (z={z:.2f})"

        # Hysteresis: hold existing mean-reversion position until z reverts within exit band
        if current_units > Decimal("0") and z < -exit_z:
            return 1, Decimal("0.5000"), f"mr_hold_long (z={z:.2f})"
        if current_units < Decimal("0") and z > exit_z:
            return -1, Decimal("-0.5000"), f"mr_hold_short (z={z:.2f})"

        return 0, Decimal("0"), f"mr_flat (z={z:.2f})"

    def _hybrid_signal(
        self,
        mids: Sequence[float],
        current_units: Decimal,
    ) -> Tuple[int, Decimal, str]:
        t_dir, t_str, t_reason = self._trend_signal(mids)
        m_dir, m_str, m_reason = self._mean_reversion_signal(mids, current_units)

        # Blend 60% trend + 40% mean-reversion; suppress conflicting weak noise
        blended = Decimal("0.60") * t_str + Decimal("0.40") * m_str
        if abs(blended) < Decimal("0.20"):
            return 0, Decimal("0"), f"hybrid_neutral ({t_reason}; {m_reason})"
        direction = 1 if blended > Decimal("0") else -1
        clamped = max(Decimal("-1"), min(Decimal("1"), blended))
        return direction, clamped.quantize(Decimal("0.0001")), f"hybrid ({t_reason}; {m_reason})"

    def _volatility_sized_units(
        self,
        pair: str,
        direction: int,
        strength: Decimal,
        ann_vol: float,
        equity_gbp: Decimal,
        quotes: Mapping[str, FXQuote],
    ) -> Decimal:
        """Inverse-volatility position sizing expressed in base-currency units."""
        if direction == 0 or strength == Decimal("0") or equity_gbp <= Decimal("0"):
            return Decimal("0")

        spec = get_pair_spec(pair)
        target_vol = float(self._cfg.target_annual_vol)
        # Divide target vol across pairs conservatively using volatility scaling
        raw_leverage = (target_vol / ann_vol) * abs(float(strength))
        capped_leverage = min(float(self._cfg.max_pair_leverage), raw_leverage)
        target_notional_gbp = equity_gbp * Decimal(f"{capped_leverage:.6f}")

        # Convert GBP target notional into base-currency units
        base_in_gbp = rate_to_gbp(spec.base, quotes, use_side="mid")
        raw_units = target_notional_gbp / base_in_gbp

        # Round down to increments of min_order_units (1,000 units = 1 micro-lot)
        lot = spec.min_order_units
        lots = (raw_units // lot)
        units = quantize_units(lots * lot)
        if units < lot:
            return Decimal("0")
        return units if direction > 0 else -units
