"""Portfolio valuation, trade history views, and exact Decimal cash reconciliation."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional

from t212_engine.client import Trading212Client
from t212_engine.config import EngineConfig
from t212_engine.domain import (
    AccountCash,
    AccountInfo,
    BrokerOrder,
    CashTransaction,
    DividendRecord,
    HistoricalOrder,
    Instrument,
    Position,
    format_utc_timestamp,
)
from t212_engine.instruments import InstrumentCache
from t212_engine.money import CurrencyConverter, quantize_money


@dataclass(frozen=True)
class PositionView:
    ticker: str
    short_name: str
    instrument_currency: str
    quantity: Decimal
    average_price_native: Decimal
    current_price_native: Decimal
    cost_basis_account: Decimal
    market_value_account: Decimal
    unrealised_ppl_account: Decimal
    fx_ppl_account: Decimal
    weight_pct: Decimal

    def to_dict(self) -> Dict[str, str]:
        return {
            "ticker": self.ticker,
            "short_name": self.short_name,
            "instrument_currency": self.instrument_currency,
            "quantity": str(self.quantity),
            "average_price_native": str(self.average_price_native),
            "current_price_native": str(self.current_price_native),
            "cost_basis_account": str(self.cost_basis_account),
            "market_value_account": str(self.market_value_account),
            "unrealised_ppl_account": str(self.unrealised_ppl_account),
            "fx_ppl_account": str(self.fx_ppl_account),
            "weight_pct": str(self.weight_pct),
        }


@dataclass(frozen=True)
class PortfolioSummary:
    as_of: datetime
    account_id: int
    account_currency: str
    cash: AccountCash
    positions: List[PositionView]
    active_orders: List[BrokerOrder]
    total_market_value_account: Decimal
    total_cost_basis_account: Decimal
    total_unrealised_ppl_account: Decimal

    def to_dict(self) -> Dict[str, Any]:
        return {
            "as_of": format_utc_timestamp(self.as_of),
            "account_id": self.account_id,
            "account_currency": self.account_currency,
            "cash": self.cash.to_dict(),
            "positions": [p.to_dict() for p in self.positions],
            "active_orders": [o.to_dict() for o in self.active_orders],
            "total_market_value_account": str(self.total_market_value_account),
            "total_cost_basis_account": str(self.total_cost_basis_account),
            "total_unrealised_ppl_account": str(self.total_unrealised_ppl_account),
        }


@dataclass(frozen=True)
class CashReconciliationReport:
    as_of: datetime
    account_currency: str
    tolerance: Decimal
    reported_total: Decimal
    computed_total: Decimal
    total_diff: Decimal
    reported_invested: Decimal
    computed_invested: Decimal
    invested_diff: Decimal
    reported_ppl: Decimal
    computed_ppl: Decimal
    ppl_diff: Decimal
    reported_free: Decimal
    ledger_expected_free: Decimal
    free_cash_diff: Decimal
    total_deposits: Decimal
    total_withdrawals: Decimal
    total_dividends: Decimal
    total_buy_costs: Decimal
    total_sell_proceeds: Decimal
    total_taxes_and_fees: Decimal
    blocked_cash: Decimal
    is_reconciled: bool
    discrepancies: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "as_of": format_utc_timestamp(self.as_of),
            "account_currency": self.account_currency,
            "tolerance": str(self.tolerance),
            "reported_total": str(self.reported_total),
            "computed_total": str(self.computed_total),
            "total_diff": str(self.total_diff),
            "reported_invested": str(self.reported_invested),
            "computed_invested": str(self.computed_invested),
            "invested_diff": str(self.invested_diff),
            "reported_ppl": str(self.reported_ppl),
            "computed_ppl": str(self.computed_ppl),
            "ppl_diff": str(self.ppl_diff),
            "reported_free": str(self.reported_free),
            "ledger_expected_free": str(self.ledger_expected_free),
            "free_cash_diff": str(self.free_cash_diff),
            "total_deposits": str(self.total_deposits),
            "total_withdrawals": str(self.total_withdrawals),
            "total_dividends": str(self.total_dividends),
            "total_buy_costs": str(self.total_buy_costs),
            "total_sell_proceeds": str(self.total_sell_proceeds),
            "total_taxes_and_fees": str(self.total_taxes_and_fees),
            "blocked_cash": str(self.blocked_cash),
            "is_reconciled": self.is_reconciled,
            "discrepancies": list(self.discrepancies),
        }


@dataclass(frozen=True)
class TradeHistorySummary:
    filled_order_count: int
    cancelled_order_count: int
    total_buy_notional: Decimal
    total_sell_notional: Decimal
    total_taxes_and_fees: Decimal
    total_dividends: Decimal
    net_cash_transfers: Decimal
    orders: List[Dict[str, Any]]
    dividends: List[Dict[str, Any]]
    transactions: List[Dict[str, Any]]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "filled_order_count": self.filled_order_count,
            "cancelled_order_count": self.cancelled_order_count,
            "total_buy_notional": str(self.total_buy_notional),
            "total_sell_notional": str(self.total_sell_notional),
            "total_taxes_and_fees": str(self.total_taxes_and_fees),
            "total_dividends": str(self.total_dividends),
            "net_cash_transfers": str(self.net_cash_transfers),
            "orders": self.orders,
            "dividends": self.dividends,
            "transactions": self.transactions,
        }


class PortfolioReconciler:
    """Reconciles portfolio holdings, cash identities, and historical trade/dividend ledgers."""

    def __init__(
        self,
        *,
        client: Trading212Client,
        instrument_cache: InstrumentCache,
        config: EngineConfig,
        now_utc: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._client = client
        self._instruments = instrument_cache
        self._config = config
        self._converter = CurrencyConverter(config.fx_rates_to_gbp)
        self._now_utc = now_utc or (lambda: datetime.now(timezone.utc))

    def build_portfolio_summary(self) -> PortfolioSummary:
        account_info = self._client.get_account_info()
        cash = self._client.get_account_cash()
        positions = self._client.get_portfolio()
        active_orders = self._client.get_orders()
        return self.summarize_portfolio(
            account_info=account_info,
            cash=cash,
            positions=positions,
            active_orders=active_orders,
        )

    def summarize_portfolio(
        self,
        *,
        account_info: AccountInfo,
        cash: AccountCash,
        positions: List[Position],
        active_orders: List[BrokerOrder],
    ) -> PortfolioSummary:
        acct_ccy = account_info.currency_code
        raw_rows = []
        total_mkt = Decimal("0.00")
        total_cost = Decimal("0.00")
        total_ppl = Decimal("0.00")

        for pos in positions:
            inst: Instrument = self._instruments.get_instrument(pos.ticker)
            cost_acct = self._converter.convert(
                pos.quantity * pos.average_price,
                from_currency=inst.currency_code,
                to_currency=acct_ccy,
                quantize=True,
            )
            mkt_acct = self._converter.convert(
                pos.quantity * pos.current_price,
                from_currency=inst.currency_code,
                to_currency=acct_ccy,
                quantize=True,
            )
            total_mkt += mkt_acct
            total_cost += cost_acct
            total_ppl += pos.ppl
            raw_rows.append((pos, inst, cost_acct, mkt_acct))

        equity_base = cash.total if cash.total > 0 else total_mkt
        views: List[PositionView] = []
        for pos, inst, cost_acct, mkt_acct in raw_rows:
            weight = (
                quantize_money((mkt_acct / equity_base) * Decimal("100"))
                if equity_base > 0
                else Decimal("0.00")
            )
            views.append(
                PositionView(
                    ticker=pos.ticker,
                    short_name=inst.short_name,
                    instrument_currency=inst.currency_code,
                    quantity=pos.quantity,
                    average_price_native=pos.average_price,
                    current_price_native=pos.current_price,
                    cost_basis_account=cost_acct,
                    market_value_account=mkt_acct,
                    unrealised_ppl_account=pos.ppl,
                    fx_ppl_account=pos.fx_ppl,
                    weight_pct=weight,
                )
            )

        return PortfolioSummary(
            as_of=self._now_utc(),
            account_id=account_info.account_id,
            account_currency=acct_ccy,
            cash=cash,
            positions=views,
            active_orders=active_orders,
            total_market_value_account=quantize_money(total_mkt),
            total_cost_basis_account=quantize_money(total_cost),
            total_unrealised_ppl_account=quantize_money(total_ppl),
        )

    def reconcile_cash(self) -> CashReconciliationReport:
        account_info = self._client.get_account_info()
        cash = self._client.get_account_cash()
        positions = self._client.get_portfolio()
        hist_orders, dividends, transactions = self._client.get_history_bundle()
        return self.reconcile_cash_snapshot(
            account_info=account_info,
            cash=cash,
            positions=positions,
            historical_orders=hist_orders,
            dividends=dividends,
            transactions=transactions,
        )

    def reconcile_cash_snapshot(
        self,
        *,
        account_info: AccountInfo,
        cash: AccountCash,
        positions: List[Position],
        historical_orders: List[HistoricalOrder],
        dividends: List[DividendRecord],
        transactions: List[CashTransaction],
    ) -> CashReconciliationReport:
        acct_ccy = account_info.currency_code
        tol = self._config.reconciliation_tolerance_gbp
        discrepancies: List[str] = []

        # 1. Total balance accounting identity
        computed_total = quantize_money(
            cash.free + cash.invested + cash.ppl + cash.blocked + cash.pie_cash
        )
        total_diff = quantize_money(cash.total - computed_total)
        if abs(total_diff) > tol:
            discrepancies.append(
                f"Cash total mismatch: reported={cash.total}, computed={computed_total}, diff={total_diff}"
            )

        # 2. Positions cost-basis and unrealised P&L sums vs cash summary
        computed_invested = Decimal("0.00")
        computed_ppl = Decimal("0.00")
        for pos in positions:
            inst = self._instruments.get_instrument(pos.ticker)
            computed_invested += self._converter.convert(
                pos.quantity * pos.average_price,
                from_currency=inst.currency_code,
                to_currency=acct_ccy,
                quantize=True,
            )
            computed_ppl += pos.ppl
        computed_invested = quantize_money(computed_invested)
        computed_ppl = quantize_money(computed_ppl)

        invested_diff = quantize_money(cash.invested - computed_invested)
        if abs(invested_diff) > tol:
            discrepancies.append(
                f"Invested mismatch: reported={cash.invested}, positions_sum={computed_invested}, diff={invested_diff}"
            )

        ppl_diff = quantize_money(cash.ppl - computed_ppl)
        if abs(ppl_diff) > tol:
            discrepancies.append(
                f"Unrealised PPL mismatch: reported={cash.ppl}, positions_sum={computed_ppl}, diff={ppl_diff}"
            )

        # 3. Historical cash ledger reconciliation
        total_deposits = Decimal("0.00")
        total_withdrawals = Decimal("0.00")
        for tx in transactions:
            if tx.transaction_type == "DEPOSIT":
                total_deposits += tx.amount
            elif tx.transaction_type == "WITHDRAW":
                total_withdrawals += abs(tx.amount)

        total_dividends = sum((d.amount for d in dividends), Decimal("0.00"))
        total_buy_costs = Decimal("0.00")
        total_sell_proceeds = Decimal("0.00")
        total_taxes_and_fees = Decimal("0.00")

        for order in historical_orders:
            if order.status != "FILLED" or order.fill_cost is None:
                continue
            if order.filled_quantity > 0:
                total_buy_costs += order.fill_cost
            elif order.filled_quantity < 0:
                total_sell_proceeds += order.fill_cost
            for tax in order.taxes:
                # Trading 212 reports taxes/fees as negative quantities (cash outflows)
                total_taxes_and_fees += abs(tax.quantity)

        ledger_expected_free = quantize_money(
            total_deposits
            - total_withdrawals
            + total_dividends
            + total_sell_proceeds
            - total_buy_costs
            - total_taxes_and_fees
            - cash.blocked
            - cash.pie_cash
        )
        free_cash_diff = quantize_money(cash.free - ledger_expected_free)
        if abs(free_cash_diff) > tol:
            discrepancies.append(
                f"Free cash ledger mismatch: reported={cash.free}, ledger_expected={ledger_expected_free}, diff={free_cash_diff}"
            )

        return CashReconciliationReport(
            as_of=self._now_utc(),
            account_currency=acct_ccy,
            tolerance=tol,
            reported_total=cash.total,
            computed_total=computed_total,
            total_diff=total_diff,
            reported_invested=cash.invested,
            computed_invested=computed_invested,
            invested_diff=invested_diff,
            reported_ppl=cash.ppl,
            computed_ppl=computed_ppl,
            ppl_diff=ppl_diff,
            reported_free=cash.free,
            ledger_expected_free=ledger_expected_free,
            free_cash_diff=free_cash_diff,
            total_deposits=quantize_money(total_deposits),
            total_withdrawals=quantize_money(total_withdrawals),
            total_dividends=quantize_money(total_dividends),
            total_buy_costs=quantize_money(total_buy_costs),
            total_sell_proceeds=quantize_money(total_sell_proceeds),
            total_taxes_and_fees=quantize_money(total_taxes_and_fees),
            blocked_cash=cash.blocked,
            is_reconciled=len(discrepancies) == 0,
            discrepancies=discrepancies,
        )

    def build_trade_history_summary(self) -> TradeHistorySummary:
        hist_orders, dividends, transactions = self._client.get_history_bundle()
        filled_count = 0
        cancelled_count = 0
        total_buy = Decimal("0.00")
        total_sell = Decimal("0.00")
        total_fees = Decimal("0.00")
        order_rows: List[Dict[str, Any]] = []

        for o in hist_orders:
            if o.status == "FILLED":
                filled_count += 1
                if o.fill_cost is not None:
                    if o.filled_quantity > 0:
                        total_buy += o.fill_cost
                    elif o.filled_quantity < 0:
                        total_sell += o.fill_cost
                for t in o.taxes:
                    total_fees += abs(t.quantity)
            elif o.status == "CANCELLED":
                cancelled_count += 1
            order_rows.append(
                {
                    "order_id": o.order_id,
                    "ticker": o.ticker,
                    "order_type": o.order_type,
                    "status": o.status,
                    "ordered_quantity": str(o.ordered_quantity),
                    "filled_quantity": str(o.filled_quantity),
                    "fill_price": str(o.fill_price) if o.fill_price is not None else None,
                    "fill_cost": str(o.fill_cost) if o.fill_cost is not None else None,
                    "fill_currency": o.fill_currency,
                    "taxes_total": str(
                        quantize_money(sum((abs(t.quantity) for t in o.taxes), Decimal("0.00")))
                    ),
                    "date_created": format_utc_timestamp(o.date_created),
                    "date_executed": format_utc_timestamp(o.date_executed) if o.date_executed else None,
                }
            )

        div_rows = [
            {
                "ticker": d.ticker,
                "reference": d.reference,
                "quantity": str(d.quantity),
                "amount": str(d.amount),
                "paid_on": format_utc_timestamp(d.paid_on),
                "type": d.dividend_type,
            }
            for d in dividends
        ]
        tx_rows = [
            {
                "type": tx.transaction_type,
                "amount": str(tx.amount),
                "reference": tx.reference,
                "date_time": format_utc_timestamp(tx.date_time),
            }
            for tx in transactions
        ]
        total_div = quantize_money(sum((d.amount for d in dividends), Decimal("0.00")))
        net_transfers = quantize_money(
            sum(
                (tx.amount if tx.transaction_type == "DEPOSIT" else -abs(tx.amount) for tx in transactions),
                Decimal("0.00"),
            )
        )
        return TradeHistorySummary(
            filled_order_count=filled_count,
            cancelled_order_count=cancelled_count,
            total_buy_notional=quantize_money(total_buy),
            total_sell_notional=quantize_money(total_sell),
            total_taxes_and_fees=quantize_money(total_fees),
            total_dividends=total_div,
            net_cash_transfers=net_transfers,
            orders=order_rows,
            dividends=div_rows,
            transactions=tx_rows,
        )
