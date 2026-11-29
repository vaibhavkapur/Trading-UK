from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
import uuid
from typing import Dict, List, Optional, Sequence

from gbp_fx.config import EngineConfig
from gbp_fx.data.store import FXQuoteStore
from gbp_fx.execution.brokers import LocalPaperFXBroker
from gbp_fx.models import (
    FXCandle,
    FXQuote,
    FillRecord,
    OrderIntent,
    OrderSide,
    PortfolioSnapshot,
    QuoteType,
    RiskDecision,
    RolloverEvent,
    SignalOutput,
    get_pair_spec,
)
from gbp_fx.signals.pipeline import SignalPipeline


@dataclass
class SimulationResult:
    """Complete auditable output of an offline FX backtest or paper replay."""

    run_id: str
    correlation_id: str
    strategy: str
    regime_name: str
    pairs: tuple
    start_utc: datetime
    end_utc: datetime
    initial_cash_gbp: Decimal
    final_cash_gbp: Decimal
    final_equity_gbp: Decimal
    cash_discrepancy_gbp: Decimal
    snapshots: List[PortfolioSnapshot] = field(default_factory=list)
    fills: List[FillRecord] = field(default_factory=list)
    rollover_events: List[RolloverEvent] = field(default_factory=list)
    risk_decisions: List[RiskDecision] = field(default_factory=list)
    signals: List[SignalOutput] = field(default_factory=list)

    @property
    def reconciliation_ok(self) -> bool:
        return self.cash_discrepancy_gbp == Decimal("0.00")


class FXBacktestSimulator:
    """Strictly causal event-based FX backtester & local paper replay simulator.

    Execution semantics:
      - At bar `t`, any pending target-position orders generated from bar `t-1`
        close signals are executed at bar `t` OPEN executable bid/ask quotes.
      - Rollover cutoffs (17:00 America/New_York) crossed between `t-1` and `t`
        are accrued on open positions before re-evaluating bar `t` close.
      - Missing bars prevent fills on that pair and preserve last valid mark
        (subject to stale-quote risk checks).
      - At bar `t` CLOSE, lagged signals are computed strictly from bars `<= t`
        and queued for bar `t+1` OPEN execution (zero lookahead).
    """

    def __init__(self, config: EngineConfig) -> None:
        self._cfg = config
        self._signals = SignalPipeline(config.strategy)

    def run(
        self,
        store: FXQuoteStore,
        strategy: str,
        pairs: Optional[Sequence[str]] = None,
        start_utc: Optional[datetime] = None,
        end_utc: Optional[datetime] = None,
        correlation_id: Optional[str] = None,
    ) -> SimulationResult:
        active_pairs = tuple(get_pair_spec(p).symbol for p in (pairs or self._cfg.pairs))
        corr_id = correlation_id or f"fxsim-{uuid.uuid4().hex[:12]}"
        run_id = f"{strategy}-{self._cfg.costs.regime_name}-{corr_id}"

        timestamps, panel = store.load_aligned_panel(active_pairs, start_utc=start_utc, end_utc=end_utc)
        if not timestamps:
            raise ValueError("No executable FX bars found for requested pairs and window")

        broker = LocalPaperFXBroker(
            initial_cash_gbp=self._cfg.initial_cash_gbp,
            costs=self._cfg.costs,
            risk_limits=self._cfg.risk,
        )

        # Maintain strictly causal per-pair history up to current bar
        history: Dict[str, List[FXCandle]] = {p: [] for p in active_pairs}
        last_valid_quotes: Dict[str, FXQuote] = {}
        pending_targets: Dict[str, Decimal] = {}

        snapshots: List[PortfolioSnapshot] = []
        emitted_signals: List[SignalOutput] = []
        order_seq = 0

        for idx, ts in enumerate(timestamps):
            # 1. Build OPEN quotes for bar `t`
            open_quotes: Dict[str, Optional[FXQuote]] = {}
            all_open_quotes: Dict[str, FXQuote] = dict(last_valid_quotes)
            for p in active_pairs:
                candle = panel[p].get(ts)
                if candle is not None and not candle.is_missing:
                    q = FXQuote(
                        pair=p,
                        timestamp_utc=ts,
                        bid=candle.bid_open,
                        ask=candle.ask_open,
                        quote_type=QuoteType.EXECUTABLE,
                        source=candle.source,
                    )
                    open_quotes[p] = q
                    all_open_quotes[p] = q
                else:
                    open_quotes[p] = None

            # 2. Accrue NY 17:00 rollover crossed between previous bar and current bar
            broker.process_rollover(ts, all_open_quotes, correlation_id=corr_id)

            # 3. Execute pending orders generated at bar `t-1` close using bar `t` OPEN quotes
            if pending_targets:
                for p in active_pairs:
                    if p not in pending_targets:
                        continue
                    target_units = pending_targets[p]
                    curr_units = broker.positions[p].units if p in broker.positions else Decimal("0")
                    delta = target_units - curr_units
                    spec = get_pair_spec(p)

                    # Skip tiny dust rebalances smaller than minimum lot unless closing to flat
                    if abs(delta) < spec.min_order_units and target_units != Decimal("0"):
                        continue
                    if delta == Decimal("0"):
                        continue

                    order_seq += 1
                    side = OrderSide.BUY if delta > Decimal("0") else OrderSide.SELL
                    intent = OrderIntent(
                        client_order_id=f"{corr_id}-{idx:05d}-{p.replace('/', '')}-{order_seq:04d}",
                        correlation_id=corr_id,
                        pair=p,
                        side=side,
                        units=abs(delta),
                        timestamp_utc=ts,
                        strategy=strategy,
                        reduce_only=(target_units == Decimal("0")),
                        reason=f"rebalance {curr_units} -> {target_units}",
                    )
                    broker.submit_order(
                        intent=intent,
                        quote=open_quotes.get(p),
                        all_quotes=all_open_quotes,
                        now_utc=ts,
                    )
                pending_targets.clear()

            # 4. Advance causal history to bar `t` CLOSE and compute close quotes
            close_quotes: Dict[str, FXQuote] = dict(last_valid_quotes)
            for p in active_pairs:
                candle = panel[p].get(ts)
                if candle is not None:
                    history[p].append(candle)
                    if not candle.is_missing:
                        cq = FXQuote(
                            pair=p,
                            timestamp_utc=ts,
                            bid=candle.bid_close,
                            ask=candle.ask_close,
                            quote_type=QuoteType.EXECUTABLE,
                            source=candle.source,
                        )
                        close_quotes[p] = cq
                        last_valid_quotes[p] = cq

            # 5. Mark-to-market portfolio snapshot at bar `t` CLOSE
            snap = broker.snapshot(close_quotes, ts)
            snapshots.append(snap)

            # Optional emergency flatten if configured when circuit breaker trips
            if snap.circuit_breaker_active and self._cfg.risk.flatten_on_circuit_breaker:
                for p in active_pairs:
                    if p in broker.positions and broker.positions[p].is_open:
                        pending_targets[p] = Decimal("0")
                continue

            # 6. Compute strictly causal signals at bar `t` CLOSE for next bar `t+1` OPEN
            if idx < len(timestamps) - 1:
                for p in active_pairs:
                    candle = panel[p].get(ts)
                    if candle is None or candle.is_missing:
                        continue
                    if not all(req in close_quotes for req in active_pairs):
                        continue
                    curr_u = broker.positions[p].units if p in broker.positions else Decimal("0")
                    sig = self._signals.compute_signal(
                        pair=p,
                        history=history[p],
                        strategy=strategy,
                        equity_gbp=snap.equity_gbp,
                        quotes_for_sizing=close_quotes,
                        current_position_units=curr_u,
                    )
                    emitted_signals.append(sig)
                    if sig.target_units != curr_u:
                        pending_targets[p] = sig.target_units

        final_snap = snapshots[-1]
        return SimulationResult(
            run_id=run_id,
            correlation_id=corr_id,
            strategy=strategy,
            regime_name=self._cfg.costs.regime_name,
            pairs=active_pairs,
            start_utc=timestamps[0],
            end_utc=timestamps[-1],
            initial_cash_gbp=self._cfg.initial_cash_gbp,
            final_cash_gbp=broker.cash_gbp,
            final_equity_gbp=final_snap.equity_gbp,
            cash_discrepancy_gbp=broker.cash_reconciliation_discrepancy(),
            snapshots=snapshots,
            fills=broker.fills,
            rollover_events=broker.rollover_events,
            risk_decisions=broker.risk_engine.decisions,
            signals=emitted_signals,
        )
