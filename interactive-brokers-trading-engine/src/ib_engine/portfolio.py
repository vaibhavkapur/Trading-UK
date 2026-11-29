"""Paper portfolio ledger with exact Decimal accounting and local-vs-broker reconciliation."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Optional, Set

from ib_engine.clock import Clock, SystemClock
from ib_engine.models import (
    BrokerPosition,
    CommissionRecord,
    ExecutionReport,
    NormalizedQuote,
    OrderSide,
    ReconciliationDiscrepancy,
    ReconciliationReport,
    quantize_money,
)


AVG_COST_TOLERANCE = Decimal("0.0001")
CASH_TOLERANCE = Decimal("0.01")


@dataclass
class PortfolioPosition:
    con_id: int
    symbol: str
    settlement_currency: str
    quantity: Decimal = Decimal("0")
    avg_cost_settlement: Decimal = Decimal("0")
    realized_pnl: Decimal = Decimal("0")
    commissions_paid: Decimal = Decimal("0")
    taxes_paid: Decimal = Decimal("0")

    def to_dict(self, quote: Optional[NormalizedQuote] = None) -> Dict[str, object]:
        unrealized = Decimal("0.00")
        mark_price = None
        market_value = Decimal("0.00")
        if quote is not None and self.quantity != 0:
            mark_price = quote.mid_settlement
            market_value = quantize_money(self.quantity * mark_price)
            unrealized = quantize_money((mark_price - self.avg_cost_settlement) * self.quantity)
        return {
            "con_id": self.con_id,
            "symbol": self.symbol,
            "settlement_currency": self.settlement_currency,
            "quantity": str(self.quantity),
            "avg_cost_settlement": str(self.avg_cost_settlement),
            "mark_price_settlement": str(mark_price) if mark_price is not None else None,
            "market_value": str(market_value),
            "unrealized_pnl": str(unrealized),
            "realized_pnl": str(quantize_money(self.realized_pnl)),
            "commissions_paid": str(quantize_money(self.commissions_paid)),
            "taxes_paid": str(quantize_money(self.taxes_paid)),
        }


class PaperPortfolio:
    """Multi-currency paper portfolio ledger with idempotent fill/fee updates."""

    def __init__(
        self,
        *,
        base_currency: str = "GBP",
        initial_cash: Optional[Dict[str, Decimal]] = None,
        clock: Optional[Clock] = None,
    ) -> None:
        self._base_currency = base_currency.upper()
        self._clock = clock or SystemClock()
        self._cash: Dict[str, Decimal] = {
            k.upper(): quantize_money(v)
            for k, v in (initial_cash or {self._base_currency: Decimal("100000.00")}).items()
        }
        self._positions: Dict[int, PortfolioPosition] = {}
        self._applied_exec_ids: Set[str] = set()
        self._applied_fee_exec_ids: Set[str] = set()
        self._exec_con_id: Dict[str, int] = {}

    def cash_balances(self) -> Dict[str, Decimal]:
        return dict(self._cash)

    def get_cash(self, currency: str) -> Decimal:
        return self._cash.get(currency.upper(), Decimal("0.00"))

    def get_position(self, con_id: int) -> Optional[PortfolioPosition]:
        return self._positions.get(con_id)

    def get_position_qty(self, con_id: int) -> Decimal:
        pos = self._positions.get(con_id)
        return pos.quantity if pos is not None else Decimal("0")

    def positions(self) -> List[PortfolioPosition]:
        return list(self._positions.values())

    def apply_execution(self, execution: ExecutionReport) -> bool:
        """Apply fill quantity and principal cash impact once per exec_id."""
        if execution.exec_id in self._applied_exec_ids:
            return False
        self._applied_exec_ids.add(execution.exec_id)
        self._exec_con_id[execution.exec_id] = execution.con_id

        ccy = execution.settlement_currency.upper()
        gross = quantize_money(execution.shares * execution.price_settlement)
        current_cash = self._cash.get(ccy, Decimal("0.00"))

        pos = self._positions.get(execution.con_id)
        if pos is None:
            pos = PortfolioPosition(
                con_id=execution.con_id,
                symbol=execution.symbol,
                settlement_currency=ccy,
            )
            self._positions[execution.con_id] = pos

        if execution.side == OrderSide.BUY:
            self._cash[ccy] = quantize_money(current_cash - gross)
            if pos.quantity >= 0:
                new_qty = pos.quantity + execution.shares
                total_cost = pos.quantity * pos.avg_cost_settlement + execution.shares * execution.price_settlement
                pos.avg_cost_settlement = (total_cost / new_qty).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
                pos.quantity = new_qty
            else:
                # Covering a short position
                cover_qty = min(abs(pos.quantity), execution.shares)
                pos.realized_pnl = quantize_money(
                    pos.realized_pnl + (pos.avg_cost_settlement - execution.price_settlement) * cover_qty
                )
                new_qty = pos.quantity + execution.shares
                if new_qty > 0:
                    pos.avg_cost_settlement = execution.price_settlement
                elif new_qty == 0:
                    pos.avg_cost_settlement = Decimal("0")
                pos.quantity = new_qty
        else:
            self._cash[ccy] = quantize_money(current_cash + gross)
            if pos.quantity > 0:
                close_qty = min(pos.quantity, execution.shares)
                pos.realized_pnl = quantize_money(
                    pos.realized_pnl + (execution.price_settlement - pos.avg_cost_settlement) * close_qty
                )
                new_qty = pos.quantity - execution.shares
                if new_qty == 0:
                    pos.avg_cost_settlement = Decimal("0")
                elif new_qty < 0:
                    pos.avg_cost_settlement = execution.price_settlement
                pos.quantity = new_qty
            else:
                new_qty = pos.quantity - execution.shares
                total_cost = abs(pos.quantity) * pos.avg_cost_settlement + execution.shares * execution.price_settlement
                pos.avg_cost_settlement = (total_cost / abs(new_qty)).quantize(
                    Decimal("0.000001"), rounding=ROUND_HALF_UP
                )
                pos.quantity = new_qty

        return True

    def apply_commission(self, report: CommissionRecord) -> bool:
        """Apply commission and UK stamp duty/tax once per exec_id."""
        if report.exec_id in self._applied_fee_exec_ids:
            return False
        if report.exec_id not in self._applied_exec_ids:
            return False
        self._applied_fee_exec_ids.add(report.exec_id)

        ccy = report.currency.upper()
        comm = quantize_money(report.commission)
        tax = quantize_money(report.tax)
        self._cash[ccy] = quantize_money(self._cash.get(ccy, Decimal("0.00")) - comm - tax)

        con_id = self._exec_con_id.get(report.exec_id)
        if con_id is not None and con_id in self._positions:
            pos = self._positions[con_id]
            pos.commissions_paid = quantize_money(pos.commissions_paid + comm)
            pos.taxes_paid = quantize_money(pos.taxes_paid + tax)
        return True

    def reconcile(
        self,
        *,
        broker_positions: List[BrokerPosition],
        broker_cash: Dict[str, Decimal],
        correlation_id: str,
        avg_cost_tolerance: Decimal = AVG_COST_TOLERANCE,
        cash_tolerance: Decimal = CASH_TOLERANCE,
    ) -> ReconciliationReport:
        """Compare local positions and cash balances against broker snapshots."""
        discrepancies: List[ReconciliationDiscrepancy] = []
        broker_by_con_id = {p.con_id: p for p in broker_positions}
        all_con_ids = sorted(set(self._positions.keys()) | set(broker_by_con_id.keys()))

        for con_id in all_con_ids:
            local_pos = self._positions.get(con_id)
            broker_pos = broker_by_con_id.get(con_id)
            local_qty = local_pos.quantity if local_pos else Decimal("0")
            broker_qty = broker_pos.quantity if broker_pos else Decimal("0")
            symbol = (local_pos.symbol if local_pos else broker_pos.symbol) if (local_pos or broker_pos) else str(con_id)

            if local_qty != broker_qty:
                discrepancies.append(
                    ReconciliationDiscrepancy(
                        category="POSITION_QTY",
                        key=f"{symbol}({con_id})",
                        local_value=str(local_qty),
                        broker_value=str(broker_qty),
                        detail=f"Quantity mismatch for {symbol}: local={local_qty}, broker={broker_qty}",
                    )
                )
            elif local_qty != 0 and local_pos is not None and broker_pos is not None:
                cost_diff = abs(local_pos.avg_cost_settlement - broker_pos.avg_cost_settlement)
                if cost_diff > avg_cost_tolerance:
                    discrepancies.append(
                        ReconciliationDiscrepancy(
                            category="POSITION_AVG_COST",
                            key=f"{symbol}({con_id})",
                            local_value=str(local_pos.avg_cost_settlement),
                            broker_value=str(broker_pos.avg_cost_settlement),
                            detail=(
                                f"Average cost diff {cost_diff} > tolerance {avg_cost_tolerance} "
                                f"for {symbol}"
                            ),
                        )
                    )

        all_ccys = sorted(set(self._cash.keys()) | {k.upper() for k in broker_cash.keys()})
        for ccy in all_ccys:
            local_bal = self._cash.get(ccy, Decimal("0.00"))
            broker_bal = quantize_money(broker_cash.get(ccy, Decimal("0.00")))
            if abs(local_bal - broker_bal) > cash_tolerance:
                discrepancies.append(
                    ReconciliationDiscrepancy(
                        category="CASH_BALANCE",
                        key=ccy,
                        local_value=str(local_bal),
                        broker_value=str(broker_bal),
                        detail=f"Cash mismatch in {ccy}: local={local_bal}, broker={broker_bal}",
                    )
                )

        return ReconciliationReport(
            correlation_id=correlation_id,
            timestamp=self._clock.now(),
            matched=len(discrepancies) == 0,
            positions_checked=len(all_con_ids),
            currencies_checked=len(all_ccys),
            discrepancies=tuple(discrepancies),
        )

    def snapshot(self, quotes_by_con_id: Optional[Dict[int, NormalizedQuote]] = None) -> Dict[str, object]:
        quotes = quotes_by_con_id or {}
        pos_list = [p.to_dict(quotes.get(p.con_id)) for p in self._positions.values()]
        total_comm = quantize_money(sum((p.commissions_paid for p in self._positions.values()), Decimal("0.00")))
        total_tax = quantize_money(sum((p.taxes_paid for p in self._positions.values()), Decimal("0.00")))
        total_realized = quantize_money(sum((p.realized_pnl for p in self._positions.values()), Decimal("0.00")))
        return {
            "base_currency": self._base_currency,
            "cash": {k: str(v) for k, v in sorted(self._cash.items())},
            "positions": pos_list,
            "total_realized_pnl": str(total_realized),
            "total_commissions_paid": str(total_comm),
            "total_taxes_paid": str(total_tax),
        }
