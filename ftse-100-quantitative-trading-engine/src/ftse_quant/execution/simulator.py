"""Event-based next-session fill simulator with corporate actions and exact accounting.

Order lifecycle:
- Signals evaluated at close of day ``t`` (16:30 Europe/London).
- Orders queued for next trading session ``t+1`` open (08:00 Europe/London).
- Pre-open corporate actions (splits and dividends on ex-date ``t+1``) are
  processed BEFORE fills on ``t+1`` open so held positions reflect split-adjusted
  share counts and receive dividend accruals accurately.
- Stock splits preserve exact economic value (including CREST-style cash-in-lieu
  for fractional reverse-split remainders).
- Delistings settle remaining shares at the delisting cash payout.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Sequence, Tuple

from ftse_quant.config import BacktestConfig
from ftse_quant.data.store import PointInTimeStore
from ftse_quant.execution.costs import calculate_execution_costs
from ftse_quant.models import (
    ControlViolation,
    CorporateAction,
    CorporateActionType,
    DailyPortfolioState,
    Fill,
    LSE_CLOSE_TIME,
    LSE_OPEN_TIME,
    Order,
    OrderReason,
    OrderStatus,
    PositionSnapshot,
    Side,
    TargetAllocation,
    quantize_money,
    quantize_price,
    session_timestamp_utc,
)
from ftse_quant.portfolio.controls import ExecutionReconciler, RiskControlEngine


@dataclass(frozen=True)
class AccountingReconciliation:
    """Exact GBP reconciliation verifying P&L, cash flows, dividends, and costs."""

    initial_capital: Decimal
    ending_nav: Decimal
    ending_cash: Decimal
    ending_equity_value: Decimal
    total_nav_change: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    total_dividends: Decimal
    total_explicit_costs: Decimal
    total_spread_costs: Decimal
    total_traded_notional: Decimal
    discrepancy_gbp: Decimal
    reconciled: bool


@dataclass(frozen=True)
class SimulationOutput:
    """Complete event-level outputs from a simulation run."""

    daily_states: Tuple[DailyPortfolioState, ...]
    fills: Tuple[Fill, ...]
    violations: Tuple[ControlViolation, ...]
    reconciliation: AccountingReconciliation
    corporate_action_log: Tuple[str, ...]


class EventFillSimulator:
    """Stateful event-driven simulator for a single backtest run."""

    def __init__(
        self,
        store: PointInTimeStore,
        config: BacktestConfig,
        risk_controls: Optional[RiskControlEngine] = None,
        reconciler: Optional[ExecutionReconciler] = None,
    ) -> None:
        self._store = store
        self._config = config
        self._risk_controls = risk_controls or RiskControlEngine(config.risk_controls)
        self._reconciler = reconciler or ExecutionReconciler(
            require_reconciliation=config.risk_controls.require_reconciliation_on_retry
        )

        self._cash: Decimal = quantize_money(config.initial_capital_gbp)
        self._positions: Dict[str, int] = {}
        self._cost_basis: Dict[str, Decimal] = {}
        self._last_known_price: Dict[str, Decimal] = {}

        self._realized_pnl: Decimal = Decimal("0.00")
        self._total_dividends: Decimal = Decimal("0.00")
        self._total_explicit_costs: Decimal = Decimal("0.00")
        self._total_spread_costs: Decimal = Decimal("0.00")
        self._total_traded_notional: Decimal = Decimal("0.00")

        self._fills: List[Fill] = []
        self._violations: List[ControlViolation] = []
        self._daily_states: List[DailyPortfolioState] = []
        self._ca_log: List[str] = []
        self._fill_seq: int = 0
        self._peak_nav: Decimal = quantize_money(config.initial_capital_gbp)

    @property
    def positions(self) -> Dict[str, int]:
        return dict(self._positions)

    @property
    def cash(self) -> Decimal:
        return self._cash

    @property
    def reconciler(self) -> ExecutionReconciler:
        return self._reconciler

    def current_nav(self, bars_today: Dict[str, object]) -> Decimal:
        eq = Decimal("0.00")
        for ticker, qty in self._positions.items():
            if qty <= 0:
                continue
            bar = bars_today.get(ticker)
            px = bar.close if bar is not None else self._last_known_price.get(ticker, Decimal("0"))
            eq += quantize_money(Decimal(qty) * px)
        return quantize_money(self._cash + eq)

    def build_rebalance_orders(
        self,
        target: TargetAllocation,
        signal_bars: Dict[str, object],
        active_universe: Sequence[str],
    ) -> List[Order]:
        """Convert target weights on ``signal_date`` into next-session whole-share orders."""
        nav = self.current_nav(signal_bars)
        if nav <= Decimal("0"):
            return []

        active_set = set(active_universe)
        all_tickers = sorted(set(self._positions.keys()) | set(target.weights.keys()))
        orders: List[Order] = []

        for idx, ticker in enumerate(all_tickers, start=1):
            held_qty = self._positions.get(ticker, 0)
            target_w = target.weights.get(ticker, Decimal("0"))
            bar = signal_bars.get(ticker)
            if bar is None:
                latest = self._store.get_latest_bar_on_or_before(ticker, target.signal_date)
                if latest is None:
                    continue
                ref_px = latest.close
            else:
                ref_px = bar.close

            if ref_px <= Decimal("0"):
                continue

            target_value = quantize_money(nav * target_w)
            target_qty = int(target_value // ref_px) if target_w > Decimal("0") else 0
            delta = target_qty - held_qty
            if delta == 0:
                continue

            side = Side.BUY if delta > 0 else Side.SELL
            qty = abs(delta)
            est_notional = quantize_money(Decimal(qty) * ref_px)

            # Determine reason
            if held_qty > 0 and ticker not in active_set and self._config.portfolio.exit_on_index_removal:
                reason = OrderReason.INDEX_REMOVAL
            else:
                reason = OrderReason.REBALANCE

            # Filter tiny rebalance dust unless closing a position completely or exiting removed stock
            is_full_exit = side == Side.SELL and qty == held_qty
            if (
                not is_full_exit
                and reason == OrderReason.REBALANCE
                and est_notional < self._config.portfolio.min_trade_notional_gbp
            ):
                continue

            client_order_id = f"{target.correlation_id}-{target.execution_date.isoformat()}-{ticker}-{idx:03d}"
            orders.append(
                Order(
                    client_order_id=client_order_id,
                    correlation_id=target.correlation_id,
                    ticker=ticker,
                    side=side,
                    quantity=qty,
                    signal_date=target.signal_date,
                    execution_date=target.execution_date,
                    reference_price=ref_px,
                    reason=reason,
                    estimated_notional=est_notional,
                )
            )

        # Execute SELLs before BUYs so proceeds are available for purchases
        orders.sort(key=lambda o: (0 if o.side == Side.SELL else 1, o.ticker))
        return orders

    def process_trading_day(
        self,
        trading_date: date,
        queued_orders: Sequence[Order],
    ) -> DailyPortfolioState:
        """Advance simulator by one LSE trading session."""
        bars_today = self._store.get_bars_on_date(trading_date)
        actions_today = self._store.get_corporate_actions_on_date(trading_date)

        dividends_today = Decimal("0.00")
        explicit_costs_today = Decimal("0.00")
        spread_costs_today = Decimal("0.00")
        traded_notional_today = Decimal("0.00")

        # 1. Pre-open corporate actions (SPLIT and DIVIDEND)
        delistings_today: List[CorporateAction] = []
        for ca in actions_today:
            if ca.action_type == CorporateActionType.SPLIT:
                self._apply_split(ca, bars_today.get(ca.ticker))
            elif ca.action_type == CorporateActionType.DIVIDEND:
                dividends_today += self._apply_dividend(ca)
            elif ca.action_type == CorporateActionType.DELISTING:
                delistings_today.append(ca)

        # 2. Pre-trade risk controls & open fills (08:00 Europe/London)
        if queued_orders:
            order_tickers = sorted({o.ticker for o in queued_orders})
            freshness_violations = self._risk_controls.validate_freshness(
                self._store, order_tickers, trading_date
            )
            self._violations.extend(freshness_violations)
            stale_tickers = {v.ticker for v in freshness_violations if v.ticker}
            fresh_orders = [o for o in queued_orders if o.ticker not in stale_tickers]

            nav_pre_open = self._estimate_open_nav(bars_today)
            approved_orders, order_violations = self._risk_controls.validate_orders(
                fresh_orders, self._positions, nav_pre_open
            )
            self._violations.extend(order_violations)

            # Execute sells first, then buys
            approved_orders.sort(key=lambda o: (0 if o.side == Side.SELL else 1, o.ticker))
            for order in approved_orders:
                fill = self._execute_order(order, bars_today.get(order.ticker))
                if fill is not None:
                    explicit_costs_today += fill.costs.total_explicit_fees
                    spread_costs_today += fill.costs.spread_cost
                    traded_notional_today += fill.gross_notional

        # 3. Forced delisting cash settlement for any still-held delisting stocks
        for ca in delistings_today:
            fill = self._apply_delisting(ca, trading_date)
            if fill is not None:
                traded_notional_today += fill.gross_notional

        # 4. Update last known prices & compute end-of-day mark-to-market (16:30 Europe/London)
        for ticker, bar in bars_today.items():
            self._last_known_price[ticker] = bar.close

        pos_snapshots: List[PositionSnapshot] = []
        equity_value = Decimal("0.00")
        for ticker in sorted(self._positions.keys()):
            qty = self._positions[ticker]
            if qty <= 0:
                continue
            close_px = (
                bars_today[ticker].close
                if ticker in bars_today
                else self._last_known_price.get(ticker, Decimal("0"))
            )
            mkt_val = quantize_money(Decimal(qty) * close_px)
            cost_basis = quantize_money(self._cost_basis.get(ticker, mkt_val))
            avg_c = quantize_price(cost_basis / Decimal(qty))
            unreal = quantize_money(mkt_val - cost_basis)
            equity_value += mkt_val
            pos_snapshots.append(
                PositionSnapshot(
                    ticker=ticker,
                    quantity=qty,
                    close_price=close_px,
                    market_value=mkt_val,
                    average_cost=avg_c,
                    unrealized_pnl=unreal,
                )
            )

        nav = quantize_money(self._cash + equity_value)
        prev_nav = (
            self._daily_states[-1].nav
            if self._daily_states
            else quantize_money(self._config.initial_capital_gbp)
        )
        daily_ret = float((nav - prev_nav) / prev_nav) if prev_nav > Decimal("0") else 0.0
        cum_ret = (
            float((nav / self._config.initial_capital_gbp) - Decimal("1"))
            if self._config.initial_capital_gbp > Decimal("0")
            else 0.0
        )

        if nav > self._peak_nav:
            self._peak_nav = nav
        drawdown = float((nav - self._peak_nav) / self._peak_nav) if self._peak_nav > Decimal("0") else 0.0
        gross_exposure = float(equity_value / nav) if nav > Decimal("0") else 0.0
        turnover = float(traded_notional_today / prev_nav) if prev_nav > Decimal("0") else 0.0

        state = DailyPortfolioState(
            trading_date=trading_date,
            timestamp_utc=session_timestamp_utc(trading_date, LSE_CLOSE_TIME),
            cash=self._cash,
            equity_value=equity_value,
            nav=nav,
            daily_return=daily_ret,
            cumulative_return=cum_ret,
            drawdown=drawdown,
            gross_exposure=gross_exposure,
            turnover=turnover,
            explicit_costs_today=explicit_costs_today,
            spread_costs_today=spread_costs_today,
            dividends_today=dividends_today,
            num_positions=len(pos_snapshots),
            positions=tuple(pos_snapshots),
        )
        self._daily_states.append(state)
        return state

    def finalize(self) -> SimulationOutput:
        return SimulationOutput(
            daily_states=tuple(self._daily_states),
            fills=tuple(self._fills),
            violations=tuple(self._violations),
            reconciliation=self.reconcile_accounting(),
            corporate_action_log=tuple(self._ca_log),
        )

    def reconcile_accounting(self) -> AccountingReconciliation:
        """Verify exact accounting identity across cash, positions, dividends, and costs."""
        initial = quantize_money(self._config.initial_capital_gbp)
        if self._daily_states:
            last = self._daily_states[-1]
            ending_nav = last.nav
            ending_cash = last.cash
            ending_eq = last.equity_value
            unrealized = sum((p.unrealized_pnl for p in last.positions), Decimal("0.00"))
        else:
            ending_nav = initial
            ending_cash = self._cash
            ending_eq = Decimal("0.00")
            unrealized = Decimal("0.00")

        total_nav_change = quantize_money(ending_nav - initial)
        # Note: spread cost is embedded inside fill_price (and hence inside realized/unrealized P&L).
        # Explicit fees (commission + SDRT + PTM) are deducted directly from cash.
        reconstructed = quantize_money(
            self._realized_pnl + unrealized + self._total_dividends - self._total_explicit_costs
        )
        discrepancy = quantize_money(total_nav_change - reconstructed)
        reconciled = abs(discrepancy) <= Decimal("0.01")

        return AccountingReconciliation(
            initial_capital=initial,
            ending_nav=ending_nav,
            ending_cash=ending_cash,
            ending_equity_value=ending_eq,
            total_nav_change=total_nav_change,
            realized_pnl=quantize_money(self._realized_pnl),
            unrealized_pnl=quantize_money(unrealized),
            total_dividends=quantize_money(self._total_dividends),
            total_explicit_costs=quantize_money(self._total_explicit_costs),
            total_spread_costs=quantize_money(self._total_spread_costs),
            total_traded_notional=quantize_money(self._total_traded_notional),
            discrepancy_gbp=discrepancy,
            reconciled=reconciled,
        )

    def _estimate_open_nav(self, bars_today: Dict[str, object]) -> Decimal:
        eq = Decimal("0.00")
        for ticker, qty in self._positions.items():
            if qty <= 0:
                continue
            bar = bars_today.get(ticker)
            px = bar.open if bar is not None else self._last_known_price.get(ticker, Decimal("0"))
            eq += quantize_money(Decimal(qty) * px)
        return quantize_money(self._cash + eq)

    def _apply_split(self, ca: CorporateAction, bar: Optional[object]) -> None:
        qty = self._positions.get(ca.ticker, 0)
        if qty <= 0:
            return
        exact_new_qty = Decimal(qty) * ca.ratio
        new_int_qty = int(exact_new_qty)
        fractional_shares = exact_new_qty - Decimal(new_int_qty)

        old_cost_basis = quantize_money(self._cost_basis.get(ca.ticker, Decimal("0.00")))

        cash_in_lieu = Decimal("0.00")
        if fractional_shares > Decimal("0"):
            fallback_px = quantize_price(old_cost_basis / exact_new_qty) if exact_new_qty > Decimal("0") else Decimal("0.0100")
            ref_open = bar.open if bar is not None else self._last_known_price.get(ca.ticker, fallback_px)
            cash_in_lieu = quantize_money(fractional_shares * ref_open)
            frac_cost_basis = quantize_money(old_cost_basis * (fractional_shares / exact_new_qty))
            self._cash = quantize_money(self._cash + cash_in_lieu)
            self._realized_pnl = quantize_money(self._realized_pnl + (cash_in_lieu - frac_cost_basis))
            remaining_cost_basis = quantize_money(old_cost_basis - frac_cost_basis)
        else:
            remaining_cost_basis = old_cost_basis

        if new_int_qty > 0:
            self._positions[ca.ticker] = new_int_qty
            self._cost_basis[ca.ticker] = remaining_cost_basis
        else:
            self._positions.pop(ca.ticker, None)
            self._cost_basis.pop(ca.ticker, None)

        self._ca_log.append(
            f"{ca.ex_date.isoformat()} SPLIT {ca.ticker}: ratio={ca.ratio}, "
            f"qty {qty}->{new_int_qty}, cash_in_lieu=GBP {cash_in_lieu}"
        )

    def _apply_dividend(self, ca: CorporateAction) -> Decimal:
        qty = self._positions.get(ca.ticker, 0)
        if qty <= 0 or ca.cash_amount_gbp <= Decimal("0"):
            return Decimal("0.00")
        payout = quantize_money(Decimal(qty) * ca.cash_amount_gbp)
        self._cash = quantize_money(self._cash + payout)
        self._total_dividends = quantize_money(self._total_dividends + payout)
        self._ca_log.append(
            f"{ca.ex_date.isoformat()} DIVIDEND {ca.ticker}: qty={qty}, "
            f"per_share=GBP {ca.cash_amount_gbp}, total=GBP {payout}"
        )
        return payout

    def _apply_delisting(self, ca: CorporateAction, trading_date: date) -> Optional[Fill]:
        qty = self._positions.get(ca.ticker, 0)
        if qty <= 0:
            return None
        payout_px = ca.cash_amount_gbp
        if payout_px <= Decimal("0"):
            payout_px = self._last_known_price.get(ca.ticker, Decimal("0.0100"))

        fill_price, gross_notional, costs = calculate_execution_costs(
            side=Side.SELL,
            quantity=qty,
            reference_open_price=payout_px,
            sdrt_eligible=False,
            config=self._config.costs,
            is_delisting_settlement=True,
        )
        cost_basis = quantize_money(self._cost_basis.get(ca.ticker, gross_notional))
        self._realized_pnl = quantize_money(self._realized_pnl + (gross_notional - cost_basis))
        self._cash = quantize_money(self._cash + gross_notional)
        self._total_traded_notional = quantize_money(self._total_traded_notional + gross_notional)

        self._positions.pop(ca.ticker, None)
        self._cost_basis.pop(ca.ticker, None)

        self._fill_seq += 1
        fill = Fill(
            fill_id=f"FILL-{self._fill_seq:06d}",
            client_order_id=f"DELIST-{trading_date.isoformat()}-{ca.ticker}",
            correlation_id=f"delist-{ca.ticker}",
            ticker=ca.ticker,
            side=Side.SELL,
            quantity=qty,
            execution_date=trading_date,
            execution_timestamp_utc=session_timestamp_utc(trading_date, LSE_CLOSE_TIME),
            reference_open_price=payout_px,
            fill_price=fill_price,
            gross_notional=gross_notional,
            costs=costs,
            net_cash_flow=gross_notional,
            reason=OrderReason.DELISTING_LIQUIDATION,
        )
        self._fills.append(fill)
        self._ca_log.append(
            f"{ca.ex_date.isoformat()} DELISTING {ca.ticker}: liquidated qty={qty} "
            f"@ GBP {fill_price}, proceeds=GBP {gross_notional}"
        )
        return fill

    def _execute_order(self, order: Order, bar: Optional[object]) -> Optional[Fill]:
        if bar is None:
            self._reconciler.record_rejection(order.client_order_id)
            self._violations.append(
                ControlViolation(
                    rule_name="NO_EXECUTION_BAR",
                    ticker=order.ticker,
                    message=f"No price bar for {order.ticker} on {order.execution_date}; order skipped.",
                )
            )
            return None

        status = self._reconciler.register_submission(order)
        if status != OrderStatus.PENDING:
            self._violations.append(
                ControlViolation(
                    rule_name="IDEMPOTENCY_GUARD",
                    ticker=order.ticker,
                    message=f"Order {order.client_order_id} blocked with status {status.value}.",
                )
            )
            return None

        sec = self._store.get_security(order.ticker)
        qty = order.quantity
        if order.side == Side.SELL:
            held = self._positions.get(order.ticker, 0)
            qty = min(qty, held)
            if qty <= 0:
                self._reconciler.record_rejection(order.client_order_id)
                return None

        fill_price, gross_notional, costs = calculate_execution_costs(
            side=order.side,
            quantity=qty,
            reference_open_price=bar.open,
            sdrt_eligible=sec.sdrt_eligible,
            config=self._config.costs,
        )

        # Ensure non-negative cash on BUY by downsizing share count if needed
        if order.side == Side.BUY:
            total_required = quantize_money(gross_notional + costs.total_explicit_fees)
            while qty > 0 and total_required > self._cash:
                # Estimate affordable quantity directly for speed
                est_per_share = fill_price * (
                    Decimal("1")
                    + (self._config.costs.commission_bps + (self._config.costs.sdrt_bps if sec.sdrt_eligible else Decimal("0")))
                    / Decimal("10000")
                )
                affordable = int((self._cash - self._config.costs.min_commission_gbp - self._config.costs.ptm_levy_gbp) // max(Decimal("0.0001"), est_per_share))
                qty = min(qty - 1, max(0, affordable))
                if qty <= 0:
                    break
                fill_price, gross_notional, costs = calculate_execution_costs(
                    side=Side.BUY,
                    quantity=qty,
                    reference_open_price=bar.open,
                    sdrt_eligible=sec.sdrt_eligible,
                    config=self._config.costs,
                )
                total_required = quantize_money(gross_notional + costs.total_explicit_fees)

            if qty <= 0:
                self._reconciler.record_rejection(order.client_order_id)
                return None

            net_cash_flow = quantize_money(-(gross_notional + costs.total_explicit_fees))
            self._cash = quantize_money(self._cash + net_cash_flow)

            prev_qty = self._positions.get(order.ticker, 0)
            prev_cost_basis = self._cost_basis.get(order.ticker, Decimal("0.00"))
            self._positions[order.ticker] = prev_qty + qty
            self._cost_basis[order.ticker] = quantize_money(prev_cost_basis + gross_notional)
        else:
            net_cash_flow = quantize_money(gross_notional - costs.total_explicit_fees)
            self._cash = quantize_money(self._cash + net_cash_flow)

            prev_qty = self._positions.get(order.ticker, 0)
            prev_cost_basis = self._cost_basis.get(order.ticker, gross_notional)
            rem_qty = prev_qty - qty
            if rem_qty > 0:
                sold_cost_basis = quantize_money(prev_cost_basis * (Decimal(qty) / Decimal(prev_qty)))
                self._positions[order.ticker] = rem_qty
                self._cost_basis[order.ticker] = quantize_money(prev_cost_basis - sold_cost_basis)
            else:
                sold_cost_basis = prev_cost_basis
                self._positions.pop(order.ticker, None)
                self._cost_basis.pop(order.ticker, None)
            self._realized_pnl = quantize_money(self._realized_pnl + (gross_notional - sold_cost_basis))

        self._total_explicit_costs = quantize_money(
            self._total_explicit_costs + costs.total_explicit_fees
        )
        self._total_spread_costs = quantize_money(self._total_spread_costs + costs.spread_cost)
        self._total_traded_notional = quantize_money(self._total_traded_notional + gross_notional)

        self._fill_seq += 1
        fill = Fill(
            fill_id=f"FILL-{self._fill_seq:06d}",
            client_order_id=order.client_order_id,
            correlation_id=order.correlation_id,
            ticker=order.ticker,
            side=order.side,
            quantity=qty,
            execution_date=order.execution_date,
            execution_timestamp_utc=session_timestamp_utc(order.execution_date, LSE_OPEN_TIME),
            reference_open_price=bar.open,
            fill_price=fill_price,
            gross_notional=gross_notional,
            costs=costs,
            net_cash_flow=net_cash_flow,
            reason=order.reason,
        )
        self._fills.append(fill)
        self._reconciler.record_fill(fill)
        return fill
