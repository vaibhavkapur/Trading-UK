"""Spread entry/exit state machine and two-leg portfolio backtester.

Key safety and correctness properties:
- Signals generated on close of bar t are queued and executed at bar t + execution_delay_bars.
- Exact Decimal accounting for equity, cash, commissions, UK SDRT, slippage,
  corporate actions (splits & cash dividends), and daily short borrow accrual.
- Enforces point-in-time liquidity, stale-data, borrow locate, exposure caps, z-score stop-loss,
  max holding period, post-stop cooldown, and portfolio drawdown circuit breaker.
- Compares net results explicitly against a zero-position no-trade cash baseline.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
import math
from typing import Dict, List, Optional, Sequence, Tuple

from ..audit import AuditLogger
from ..config import EngineConfig
from ..controls.filters import check_pair_open_gates
from ..data.store import MarketDataStore
from ..execution.simulator import TwoLegFillSimulator
from ..models import (
    BPS_DIVISOR,
    AuditEvent,
    BacktestMetrics,
    CompletedTrade,
    CorporateAction,
    CorporateActionType,
    PairCandidate,
    PairDirection,
    PairPosition,
    PairState,
    RollingEstimate,
    q_cash,
    q_price,
)
from ..research.selection import compute_causal_rolling_estimates
from ..research.stats import engle_granger_coint


@dataclass(frozen=True)
class DailySnapshot:
    trade_date: date
    equity_gbp: Decimal
    cash_gbp: Decimal
    gross_exposure_gbp: Decimal
    net_exposure_gbp: Decimal
    open_pairs: int
    drawdown_pct: Decimal


@dataclass(frozen=True)
class _PendingAction:
    action_type: str  # OPEN or CLOSE
    pair_id: str
    correlation_id: str
    leg_a: str
    leg_b: str
    signal_date: date
    exec_date: date
    direction: Optional[PairDirection] = None
    target_shares_a: int = 0
    target_shares_b: int = 0
    signal_z: float = 0.0
    hedge_beta: float = 1.0
    exit_reason: str = ""


@dataclass(frozen=True)
class BacktestResult:
    metrics: BacktestMetrics
    trades: Tuple[CompletedTrade, ...]
    daily_snapshots: Tuple[DailySnapshot, ...]
    audit_events: Tuple[AuditEvent, ...]


class PairsBacktestEngine:
    """Runs an out-of-sample pairs simulation over a specified test window."""

    def __init__(self, store: MarketDataStore, config: EngineConfig) -> None:
        self._store = store
        self._config = config

    def run(
        self,
        selected_pairs: Sequence[PairCandidate],
        test_start: date,
        test_end: date,
        scenario_name: str = "default",
        disable_risk_controls: bool = False,
    ) -> BacktestResult:
        """Simulate trading `selected_pairs` strictly over `[test_start, test_end]`.

        Note: `disable_risk_controls=True` is intended ONLY for controlled ablation
        stress tests (e.g., comparing uncontrolled vs risk-controlled regime-break loss).
        """
        cfg = self._config
        audit = AuditLogger(cfg.config_version)
        sim = TwoLegFillSimulator(self._store, cfg, audit)

        test_dates = [
            d for d in self._store.trading_dates if test_start <= d <= test_end
        ]
        if not test_dates:
            raise ValueError(f"No trading dates in [{test_start}, {test_end}]")

        # Precompute strictly causal rolling estimates per selected pair
        rolling_map: Dict[str, Dict[date, RollingEstimate]] = {}
        pair_meta: Dict[str, PairCandidate] = {}
        states: Dict[str, PairState] = {}
        cooldown_until: Dict[str, int] = {}
        had_recovery_flag: Dict[str, bool] = {}

        for cand in selected_pairs:
            pair_id = f"{cand.leg_a}/{cand.leg_b}"
            pair_meta[pair_id] = cand
            states[pair_id] = PairState.FLAT
            cooldown_until[pair_id] = -1
            had_recovery_flag[pair_id] = False
            rolling_map[pair_id] = compute_causal_rolling_estimates(
                store=self._store,
                leg_a=cand.leg_a,
                leg_b=cand.leg_b,
                window_days=cfg.research.rolling_window_days,
                eval_start=test_start,
                eval_end=test_end,
                numerical_tolerance=cfg.research.numerical_tolerance,
            )

        # Corporate action lookup by (symbol, ex_date)
        ca_lookup: Dict[Tuple[str, date], List[CorporateAction]] = {}
        for ca in self._store.get_corporate_actions():
            ca_lookup.setdefault((ca.symbol, ca.ex_date), []).append(ca)

        # Portfolio state (exact Decimal)
        initial_capital = q_cash(cfg.initial_capital_gbp)
        cash_gbp = initial_capital
        realized_gross_pnl = Decimal("0.00")
        total_tx_costs = Decimal("0.00")
        total_borrow_costs = Decimal("0.00")
        peak_equity = initial_capital
        peak_gross = Decimal("0.00")
        peak_net = Decimal("0.00")

        positions: Dict[str, PairPosition] = {}
        pending: List[_PendingAction] = []
        completed_trades: List[CompletedTrade] = []
        daily_snapshots: List[DailySnapshot] = []

        blocked_entries = 0
        leg_risk_alerts = 0
        leg_risk_recoveries = 0
        stop_loss_exits = 0
        drawdown_halt_triggered = False

        date_to_idx = {d: idx for idx, d in enumerate(test_dates)}

        def compute_exposures(as_of: date) -> Tuple[Decimal, Decimal, Decimal]:
            """Return (gross_exposure, signed_net_exposure, unrealized_pnl) at close of `as_of`."""
            gross = Decimal("0.00")
            net = Decimal("0.00")
            unreal = Decimal("0.00")
            for pos in positions.values():
                bar_a = self._store.get_bar(as_of, pos.leg_a)
                bar_b = self._store.get_bar(as_of, pos.leg_b)
                px_a = bar_a.raw_close_gbp if bar_a else pos.avg_price_a_gbp
                px_b = bar_b.raw_close_gbp if bar_b else pos.avg_price_b_gbp
                val_a = q_cash(Decimal(pos.shares_a) * px_a)
                val_b = q_cash(Decimal(pos.shares_b) * px_b)
                gross += abs(val_a) + abs(val_b)
                net += val_a + val_b
                unreal += q_cash(Decimal(pos.shares_a) * (px_a - pos.avg_price_a_gbp))
                unreal += q_cash(Decimal(pos.shares_b) * (px_b - pos.avg_price_b_gbp))
            return q_cash(gross), q_cash(net), q_cash(unreal)

        for day_idx, d in enumerate(test_dates):
            # 1. Apply any corporate actions (splits / dividends) to open positions before open
            for pair_id in list(positions.keys()):
                pos = positions[pair_id]
                new_shares_a = pos.shares_a
                new_shares_b = pos.shares_b
                new_avg_a = pos.avg_price_a_gbp
                new_avg_b = pos.avg_price_b_gbp
                for sym, is_a in ((pos.leg_a, True), (pos.leg_b, False)):
                    for ca in ca_lookup.get((sym, d), []):
                        if ca.action_type == CorporateActionType.SPLIT:
                            if is_a:
                                new_shares_a = int(Decimal(new_shares_a) * ca.ratio)
                                new_avg_a = q_price(new_avg_a / ca.ratio)
                            else:
                                new_shares_b = int(Decimal(new_shares_b) * ca.ratio)
                                new_avg_b = q_price(new_avg_b / ca.ratio)
                        elif ca.action_type == CorporateActionType.CASH_DIVIDEND:
                            sh = new_shares_a if is_a else new_shares_b
                            div_cash = q_cash(Decimal(sh) * ca.cash_dividend_gbp)
                            # Long receives dividend; short pays manufactured dividend
                            cash_gbp = q_cash(cash_gbp + div_cash)
                            realized_gross_pnl = q_cash(realized_gross_pnl + div_cash)

                if (
                    new_shares_a != pos.shares_a
                    or new_shares_b != pos.shares_b
                    or new_avg_a != pos.avg_price_a_gbp
                    or new_avg_b != pos.avg_price_b_gbp
                ):
                    positions[pair_id] = PairPosition(
                        pair_id=pos.pair_id,
                        correlation_id=pos.correlation_id,
                        leg_a=pos.leg_a,
                        leg_b=pos.leg_b,
                        direction=pos.direction,
                        entry_date=pos.entry_date,
                        entry_z=pos.entry_z,
                        hedge_beta=pos.hedge_beta,
                        shares_a=new_shares_a,
                        shares_b=new_shares_b,
                        avg_price_a_gbp=new_avg_a,
                        avg_price_b_gbp=new_avg_b,
                        entry_costs_gbp=pos.entry_costs_gbp,
                        accrued_borrow_gbp=pos.accrued_borrow_gbp,
                    )

            # 2. Execute scheduled pending actions at today's open (delay >= 1 bar)
            due_actions = [a for a in pending if a.exec_date == d]
            pending = [a for a in pending if a.exec_date != d]

            for act in due_actions:
                if act.action_type == "CLOSE":
                    pos = positions.pop(act.pair_id, None)
                    if pos is None:
                        continue
                    outcome = sim.execute_pair_close(
                        correlation_id=act.correlation_id,
                        pair_id=act.pair_id,
                        leg_a=pos.leg_a,
                        leg_b=pos.leg_b,
                        current_shares_a=pos.shares_a,
                        current_shares_b=pos.shares_b,
                        signal_date=act.signal_date,
                        exec_date=d,
                    )
                    gross_a = q_cash(
                        Decimal(pos.shares_a) * (outcome.avg_price_a_gbp - pos.avg_price_a_gbp)
                    )
                    gross_b = q_cash(
                        Decimal(pos.shares_b) * (outcome.avg_price_b_gbp - pos.avg_price_b_gbp)
                    )
                    trade_gross = q_cash(gross_a + gross_b)
                    exit_costs = q_cash(
                        outcome.total_commission_gbp + outcome.total_stamp_duty_gbp
                    )
                    total_trade_costs = q_cash(pos.entry_costs_gbp + exit_costs)
                    trade_net = q_cash(
                        trade_gross - total_trade_costs - pos.accrued_borrow_gbp
                    )

                    cash_gbp = q_cash(cash_gbp + trade_gross - exit_costs)
                    realized_gross_pnl = q_cash(realized_gross_pnl + trade_gross)
                    total_tx_costs = q_cash(total_tx_costs + exit_costs)

                    holding_days = max(
                        1, date_to_idx.get(d, day_idx) - date_to_idx.get(pos.entry_date, 0)
                    )
                    completed_trades.append(
                        CompletedTrade(
                            pair_id=pos.pair_id,
                            correlation_id=pos.correlation_id,
                            leg_a=pos.leg_a,
                            leg_b=pos.leg_b,
                            direction=pos.direction,
                            entry_date=pos.entry_date,
                            exit_date=d,
                            holding_days=holding_days,
                            entry_z=pos.entry_z,
                            exit_z=act.signal_z,
                            exit_reason=act.exit_reason,
                            shares_a=pos.shares_a,
                            shares_b=pos.shares_b,
                            gross_pnl_gbp=trade_gross,
                            transaction_costs_gbp=total_trade_costs,
                            borrow_costs_gbp=pos.accrued_borrow_gbp,
                            net_pnl_gbp=trade_net,
                            had_leg_risk_recovery=had_recovery_flag.get(act.pair_id, False),
                        )
                    )
                    had_recovery_flag[act.pair_id] = False
                    states[act.pair_id] = (
                        PairState.HALTED if drawdown_halt_triggered else PairState.FLAT
                    )
                    if act.exit_reason == "z_stop_loss":
                        stop_loss_exits += 1
                        cooldown_until[act.pair_id] = (
                            day_idx + cfg.strategy.cooldown_days_after_stop
                        )
                        # Causal regime-break check on trailing window up to today (no future data)
                        if not disable_risk_controls:
                            w_dates, w_px_a, w_px_b = self._store.get_aligned_adjusted_closes(
                                pos.leg_a,
                                pos.leg_b,
                                self._store.trading_dates[0],
                                d,
                            )
                            win = cfg.research.rolling_window_days
                            if len(w_dates) >= win:
                                tail_a = [math.log(p) for p in w_px_a[-win:]]
                                tail_b = [math.log(p) for p in w_px_b[-win:]]
                                coint_chk = engle_granger_coint(
                                    tail_a,
                                    tail_b,
                                    max_lags=cfg.research.adf_max_lags,
                                    prefer_statsmodels=False,
                                )
                                if coint_chk.pvalue > 0.15:
                                    states[act.pair_id] = PairState.HALTED
                                    audit.record(
                                        trade_date=d,
                                        correlation_id=act.correlation_id,
                                        event_type="REGIME_BREAK_PAIR_HALTED",
                                        severity="ALERT",
                                        pair_id=act.pair_id,
                                        message=(
                                            f"Halted {act.pair_id} after z-stop: trailing "
                                            f"{win}d cointegration broken (p={coint_chk.pvalue:.4f})."
                                        ),
                                        details={
                                            "trailing_adf_stat": round(coint_chk.adf_stat, 4),
                                            "trailing_pvalue": round(coint_chk.pvalue, 4),
                                        },
                                    )
                    audit.record(
                        trade_date=d,
                        correlation_id=act.correlation_id,
                        event_type="PAIR_CLOSED",
                        severity="INFO",
                        pair_id=act.pair_id,
                        message=f"Closed {act.pair_id} ({act.exit_reason}) net PnL £{trade_net}",
                        details={
                            "gross_pnl_gbp": str(trade_gross),
                            "costs_gbp": str(total_trade_costs),
                            "borrow_gbp": str(pos.accrued_borrow_gbp),
                            "net_pnl_gbp": str(trade_net),
                            "holding_days": holding_days,
                        },
                    )

                elif act.action_type == "OPEN":
                    if drawdown_halt_triggered and not disable_risk_controls:
                        states[act.pair_id] = PairState.HALTED
                        blocked_entries += 1
                        continue
                    if act.pair_id in positions:
                        continue
                    assert act.direction is not None

                    outcome = sim.execute_pair_open(
                        correlation_id=act.correlation_id,
                        pair_id=act.pair_id,
                        leg_a=act.leg_a,
                        leg_b=act.leg_b,
                        direction=act.direction,
                        target_shares_a=act.target_shares_a,
                        target_shares_b=act.target_shares_b,
                        signal_date=act.signal_date,
                        exec_date=d,
                        enforce_leg_risk_recovery=(not disable_risk_controls),
                    )
                    if outcome.leg_risk_alerted:
                        leg_risk_alerts += 1
                    if outcome.leg_risk_recovered:
                        leg_risk_recoveries += 1
                        had_recovery_flag[act.pair_id] = True
                        cooldown_until[act.pair_id] = max(
                            cooldown_until.get(act.pair_id, -1),
                            day_idx + cfg.strategy.cooldown_days_after_leg_risk,
                        )

                    entry_costs = q_cash(
                        outcome.total_commission_gbp + outcome.total_stamp_duty_gbp
                    )
                    cash_gbp = q_cash(
                        cash_gbp - entry_costs + outcome.recovery_realized_pnl_gbp
                    )
                    total_tx_costs = q_cash(total_tx_costs + entry_costs)
                    realized_gross_pnl = q_cash(
                        realized_gross_pnl + outcome.recovery_realized_pnl_gbp
                    )

                    if outcome.aborted:
                        states[act.pair_id] = PairState.FLAT
                        continue

                    positions[act.pair_id] = PairPosition(
                        pair_id=act.pair_id,
                        correlation_id=act.correlation_id,
                        leg_a=act.leg_a,
                        leg_b=act.leg_b,
                        direction=act.direction,
                        entry_date=d,
                        entry_z=act.signal_z,
                        hedge_beta=act.hedge_beta,
                        shares_a=outcome.net_shares_a,
                        shares_b=outcome.net_shares_b,
                        avg_price_a_gbp=outcome.avg_price_a_gbp,
                        avg_price_b_gbp=outcome.avg_price_b_gbp,
                        entry_costs_gbp=entry_costs,
                        accrued_borrow_gbp=Decimal("0.00"),
                    )
                    states[act.pair_id] = (
                        PairState.OPEN_LONG_SPREAD
                        if act.direction == PairDirection.LONG_SPREAD
                        else PairState.OPEN_SHORT_SPREAD
                    )
                    audit.record(
                        trade_date=d,
                        correlation_id=act.correlation_id,
                        event_type="PAIR_OPENED",
                        severity="INFO",
                        pair_id=act.pair_id,
                        message=(
                            f"Opened {act.pair_id} {act.direction.value} "
                            f"({outcome.net_shares_a} {act.leg_a}, {outcome.net_shares_b} {act.leg_b})"
                        ),
                        details={
                            "avg_price_a": str(outcome.avg_price_a_gbp),
                            "avg_price_b": str(outcome.avg_price_b_gbp),
                            "entry_costs_gbp": str(entry_costs),
                            "leg_risk_recovered": outcome.leg_risk_recovered,
                        },
                    )

            # 3. Daily short borrow accrual at close of bar d
            for pair_id in list(positions.keys()):
                pos = positions[pair_id]
                daily_borrow = Decimal("0.00")
                for sym, sh in ((pos.leg_a, pos.shares_a), (pos.leg_b, pos.shares_b)):
                    if sh < 0:
                        bar = self._store.get_bar(d, sym)
                        bq = self._store.get_borrow(d, sym)
                        if bar is not None:
                            fee_bps = bq.borrow_fee_bps if bq is not None else Decimal("100.0")
                            short_notional = Decimal(abs(sh)) * bar.raw_close_gbp
                            daily_borrow += q_cash(
                                short_notional
                                * (fee_bps / BPS_DIVISOR)
                                / Decimal(cfg.borrow.day_count_basis)
                            )
                if daily_borrow > Decimal("0.00"):
                    cash_gbp = q_cash(cash_gbp - daily_borrow)
                    total_borrow_costs = q_cash(total_borrow_costs + daily_borrow)
                    positions[pair_id] = PairPosition(
                        pair_id=pos.pair_id,
                        correlation_id=pos.correlation_id,
                        leg_a=pos.leg_a,
                        leg_b=pos.leg_b,
                        direction=pos.direction,
                        entry_date=pos.entry_date,
                        entry_z=pos.entry_z,
                        hedge_beta=pos.hedge_beta,
                        shares_a=pos.shares_a,
                        shares_b=pos.shares_b,
                        avg_price_a_gbp=pos.avg_price_a_gbp,
                        avg_price_b_gbp=pos.avg_price_b_gbp,
                        entry_costs_gbp=pos.entry_costs_gbp,
                        accrued_borrow_gbp=q_cash(pos.accrued_borrow_gbp + daily_borrow),
                    )

            # 4. Mark-to-market equity, exposures, and drawdown circuit breaker
            gross_exp, net_exp, unreal_pnl = compute_exposures(d)
            equity = q_cash(cash_gbp + unreal_pnl)
            if equity > peak_equity:
                peak_equity = equity
            dd_pct = (
                (peak_equity - equity) / peak_equity
                if peak_equity > Decimal("0")
                else Decimal("0")
            )
            if gross_exp > peak_gross:
                peak_gross = gross_exp
            if abs(net_exp) > peak_net:
                peak_net = abs(net_exp)

            daily_snapshots.append(
                DailySnapshot(
                    trade_date=d,
                    equity_gbp=equity,
                    cash_gbp=cash_gbp,
                    gross_exposure_gbp=gross_exp,
                    net_exposure_gbp=net_exp,
                    open_pairs=len(positions),
                    drawdown_pct=dd_pct,
                )
            )

            next_exec_idx = day_idx + cfg.execution.execution_delay_bars
            can_schedule_next = next_exec_idx < len(test_dates)

            # Drawdown circuit breaker
            if (
                not disable_risk_controls
                and not drawdown_halt_triggered
                and dd_pct >= cfg.risk.max_drawdown_pct
            ):
                drawdown_halt_triggered = True
                halt_cid = audit.next_correlation_id("HALT", d, "PORTFOLIO")
                audit.record(
                    trade_date=d,
                    correlation_id=halt_cid,
                    event_type="DRAWDOWN_CIRCUIT_BREAKER",
                    severity="ALERT",
                    pair_id="PORTFOLIO",
                    message=(
                        f"Portfolio drawdown {dd_pct:.2%} breached cap "
                        f"{cfg.risk.max_drawdown_pct:.2%}; flattening open pairs."
                    ),
                    details={"equity_gbp": str(equity), "peak_equity_gbp": str(peak_equity)},
                )
                if can_schedule_next:
                    exec_d = test_dates[next_exec_idx]
                    for pair_id, pos in positions.items():
                        if states[pair_id] != PairState.PENDING_CLOSE:
                            states[pair_id] = PairState.PENDING_CLOSE
                            pending.append(
                                _PendingAction(
                                    action_type="CLOSE",
                                    pair_id=pair_id,
                                    correlation_id=pos.correlation_id,
                                    leg_a=pos.leg_a,
                                    leg_b=pos.leg_b,
                                    signal_date=d,
                                    exec_date=exec_d,
                                    signal_z=0.0,
                                    exit_reason="drawdown_circuit_breaker",
                                )
                            )
                continue

            # 5. Evaluate end-of-day signals for each selected pair (schedule for next bar)
            if not can_schedule_next:
                continue
            exec_d = test_dates[next_exec_idx]

            # Track incremental projected exposure for entries queued today
            queued_gross = gross_exp
            queued_net = net_exp
            queued_open_count = len(positions) + sum(
                1 for a in pending if a.action_type == "OPEN"
            )

            for pair_id, cand in pair_meta.items():
                est = rolling_map[pair_id].get(d)
                if est is None:
                    continue
                state = states[pair_id]

                # Exit checks for open pairs
                if state in (PairState.OPEN_LONG_SPREAD, PairState.OPEN_SHORT_SPREAD):
                    pos = positions.get(pair_id)
                    if pos is None:
                        continue
                    held_days = day_idx - date_to_idx.get(pos.entry_date, day_idx)
                    exit_reason: Optional[str] = None

                    if state == PairState.OPEN_LONG_SPREAD:
                        if est.z_score >= -cfg.strategy.z_exit:
                            exit_reason = "mean_reversion_exit"
                        elif not disable_risk_controls and est.z_score <= -cfg.strategy.z_stop:
                            exit_reason = "z_stop_loss"
                    else:  # OPEN_SHORT_SPREAD
                        if est.z_score <= cfg.strategy.z_exit:
                            exit_reason = "mean_reversion_exit"
                        elif not disable_risk_controls and est.z_score >= cfg.strategy.z_stop:
                            exit_reason = "z_stop_loss"

                    if (
                        exit_reason is None
                        and not disable_risk_controls
                        and held_days >= cfg.strategy.max_holding_days
                    ):
                        exit_reason = "max_holding_days_exit"

                    # End-of-test liquidation on penultimate bar so PnL is realized cleanly
                    if exit_reason is None and next_exec_idx == len(test_dates) - 1:
                        exit_reason = "end_of_window_liquidation"

                    if exit_reason is not None:
                        states[pair_id] = PairState.PENDING_CLOSE
                        pending.append(
                            _PendingAction(
                                action_type="CLOSE",
                                pair_id=pair_id,
                                correlation_id=pos.correlation_id,
                                leg_a=pos.leg_a,
                                leg_b=pos.leg_b,
                                signal_date=d,
                                exec_date=exec_d,
                                signal_z=est.z_score,
                                exit_reason=exit_reason,
                            )
                        )
                    continue

                # Entry checks for FLAT pairs
                if state != PairState.FLAT:
                    continue
                if not disable_risk_controls and day_idx < cooldown_until.get(pair_id, -1):
                    continue
                # Avoid opening on the final tradable bar
                if next_exec_idx >= len(test_dates) - 1:
                    continue

                direction: Optional[PairDirection] = None
                if est.z_score <= -cfg.strategy.z_entry:
                    direction = PairDirection.LONG_SPREAD
                elif est.z_score >= cfg.strategy.z_entry:
                    direction = PairDirection.SHORT_SPREAD

                if direction is None:
                    continue

                bar_a = self._store.get_bar(d, cand.leg_a)
                bar_b = self._store.get_bar(d, cand.leg_b)
                if bar_a is None or bar_b is None:
                    continue

                # Beta-neutral notional sizing:
                # notional_a + notional_b = target_pair_notional_gbp, notional_b = beta * notional_a
                beta_pos = max(0.2, min(3.0, abs(est.beta)))
                notional_a = cfg.strategy.target_pair_notional_gbp / Decimal(str(1.0 + beta_pos))
                notional_b = cfg.strategy.target_pair_notional_gbp - notional_a
                shares_a = max(1, int(notional_a / bar_a.raw_close_gbp))
                shares_b = max(1, int(notional_b / bar_b.raw_close_gbp))

                cid = audit.next_correlation_id("PAIR", d, pair_id)
                if not disable_risk_controls:
                    gate = check_pair_open_gates(
                        store=self._store,
                        config=cfg,
                        trade_date=d,
                        leg_a=cand.leg_a,
                        leg_b=cand.leg_b,
                        direction=direction,
                        target_shares_a=shares_a,
                        target_shares_b=shares_b,
                        current_gross_exposure_gbp=queued_gross,
                        current_net_exposure_gbp=queued_net,
                        current_open_pairs=queued_open_count,
                        current_drawdown_pct=dd_pct,
                    )
                    if not gate.allowed:
                        blocked_entries += 1
                        audit.record(
                            trade_date=d,
                            correlation_id=cid,
                            event_type="PAIR_OPEN_BLOCKED",
                            severity="WARN",
                            pair_id=pair_id,
                            message=f"Blocked {pair_id} {direction.value}: {', '.join(gate.reasons)}",
                            details={"reasons": list(gate.reasons), "z_score": round(est.z_score, 4)},
                        )
                        continue

                states[pair_id] = PairState.PENDING_OPEN
                queued_open_count += 1
                pair_gross_est = (
                    Decimal(shares_a) * bar_a.raw_close_gbp
                    + Decimal(shares_b) * bar_b.raw_close_gbp
                )
                queued_gross += pair_gross_est
                if direction == PairDirection.LONG_SPREAD:
                    queued_net += (
                        Decimal(shares_a) * bar_a.raw_close_gbp
                        - Decimal(shares_b) * bar_b.raw_close_gbp
                    )
                else:
                    queued_net += (
                        -Decimal(shares_a) * bar_a.raw_close_gbp
                        + Decimal(shares_b) * bar_b.raw_close_gbp
                    )

                pending.append(
                    _PendingAction(
                        action_type="OPEN",
                        pair_id=pair_id,
                        correlation_id=cid,
                        leg_a=cand.leg_a,
                        leg_b=cand.leg_b,
                        signal_date=d,
                        exec_date=exec_d,
                        direction=direction,
                        target_shares_a=shares_a,
                        target_shares_b=shares_b,
                        signal_z=est.z_score,
                        hedge_beta=est.beta,
                    )
                )

        # Compute summary metrics
        ending_equity = daily_snapshots[-1].equity_gbp
        net_pnl = q_cash(ending_equity - initial_capital)
        total_return_pct = float(net_pnl / initial_capital) * 100.0

        # Annualized Sharpe from daily equity returns
        daily_rets: List[float] = []
        for i in range(1, len(daily_snapshots)):
            prev_eq = float(daily_snapshots[i - 1].equity_gbp)
            curr_eq = float(daily_snapshots[i].equity_gbp)
            if prev_eq > 0:
                daily_rets.append((curr_eq - prev_eq) / prev_eq)
        if len(daily_rets) >= 2:
            mean_r = sum(daily_rets) / len(daily_rets)
            var_r = sum((r - mean_r) ** 2 for r in daily_rets) / (len(daily_rets) - 1)
            std_r = math.sqrt(max(var_r, 0.0))
            sharpe = (mean_r / std_r) * math.sqrt(252.0) if std_r > 1e-12 else 0.0
        else:
            sharpe = 0.0

        max_dd_pct = max((float(s.drawdown_pct) * 100.0 for s in daily_snapshots), default=0.0)
        wins = sum(1 for t in completed_trades if t.net_pnl_gbp > Decimal("0.00"))
        win_rate = (wins / len(completed_trades) * 100.0) if completed_trades else 0.0

        # No-trade baseline: cash-only £0.00 PnL
        baseline_no_trade = Decimal("0.00")
        excess_vs_baseline = q_cash(net_pnl - baseline_no_trade)

        metrics = BacktestMetrics(
            scenario_name=scenario_name,
            config_version=cfg.config_version,
            start_date=test_dates[0].isoformat(),
            end_date=test_dates[-1].isoformat(),
            initial_capital_gbp=initial_capital,
            ending_equity_gbp=ending_equity,
            gross_pnl_gbp=realized_gross_pnl,
            transaction_costs_gbp=total_tx_costs,
            borrow_costs_gbp=total_borrow_costs,
            net_pnl_gbp=net_pnl,
            total_return_pct=round(total_return_pct, 4),
            annualized_sharpe=round(sharpe, 4),
            max_drawdown_pct=round(max_dd_pct, 4),
            peak_gross_exposure_gbp=peak_gross,
            peak_net_exposure_gbp=peak_net,
            total_trades=len(completed_trades),
            win_rate_pct=round(win_rate, 2),
            blocked_entries=blocked_entries,
            leg_risk_alerts=leg_risk_alerts,
            leg_risk_recoveries=leg_risk_recoveries,
            stop_loss_exits=stop_loss_exits,
            drawdown_halt_triggered=drawdown_halt_triggered,
            baseline_no_trade_net_pnl_gbp=baseline_no_trade,
            excess_vs_no_trade_gbp=excess_vs_baseline,
        )

        return BacktestResult(
            metrics=metrics,
            trades=tuple(completed_trades),
            daily_snapshots=tuple(daily_snapshots),
            audit_events=tuple(audit.events),
        )
