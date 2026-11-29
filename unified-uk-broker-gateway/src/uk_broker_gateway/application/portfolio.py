"""Multi-broker portfolio aggregator with explicit CASH_EQUITY vs CFD vs FX separation."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List

from ..clock import Clock, format_utc
from ..domain.models import AccountSnapshot, BrokerId, Position, ProductClass
from ..domain.money import CurrencyCode, FxRateTable, quantize_currency
from ..ports.broker import BrokerAdapter


class PortfolioAggregator:
    """Aggregates cash, margin, and positions across all enabled brokers without conflating products."""

    def __init__(
        self,
        *,
        adapters: Dict[BrokerId, BrokerAdapter],
        fx_rates: FxRateTable,
        clock: Clock,
    ) -> None:
        self._adapters = adapters
        self._fx_rates = fx_rates
        self._clock = clock

    def aggregate(self) -> Dict[str, Any]:
        now = self._clock.now_utc()
        accounts_out: List[Dict[str, Any]] = []
        positions_out: List[Dict[str, Any]] = []
        broker_errors: Dict[str, str] = {}

        total_cash_gbp = Decimal("0.00")
        total_margin_used_gbp = Decimal("0.00")
        total_margin_available_gbp = Decimal("0.00")
        total_unrealized_pnl_gbp = Decimal("0.00")

        # Separate exposure buckets by ProductClass (never merge cash equities with CFD/FX leverage!)
        exposure_by_product: Dict[str, Dict[str, Decimal]] = {
            pc.value: {
                "gross_market_value_gbp": Decimal("0.00"),
                "net_market_value_gbp": Decimal("0.00"),
                "unrealized_pnl_gbp": Decimal("0.00"),
                "margin_required_gbp": Decimal("0.00"),
                "position_count": Decimal("0"),
            }
            for pc in ProductClass
        }

        cash_by_currency: Dict[str, Decimal] = {}

        for broker_id in sorted(self._adapters, key=lambda b: b.value):
            adapter = self._adapters[broker_id]
            try:
                acct: AccountSnapshot = adapter.fetch_account_snapshot()
                positions: List[Position] = adapter.fetch_positions()
            except Exception as exc:
                broker_errors[broker_id.value] = str(exc)
                continue

            acct_cash_gbp = Decimal("0.00")
            for curr, amt in acct.cash_balances.items():
                cash_by_currency[curr.value] = quantize_currency(
                    cash_by_currency.get(curr.value, Decimal("0.00")) + amt, curr
                )
                acct_cash_gbp += self._fx_rates.convert_to_gbp(amt, curr).amount

            acct_cash_gbp = quantize_currency(acct_cash_gbp, CurrencyCode.GBP)
            total_cash_gbp += acct_cash_gbp
            total_margin_used_gbp += acct.margin_used_gbp
            total_margin_available_gbp += acct.margin_available_gbp

            accounts_out.append(
                {
                    **acct.to_dict(),
                    "total_cash_gbp": format(acct_cash_gbp, "f"),
                }
            )

            for pos in positions:
                mv_gbp = self._fx_rates.convert_to_gbp(
                    pos.market_value_settlement, pos.settlement_currency
                ).amount
                upnl_gbp = self._fx_rates.convert_to_gbp(
                    pos.unrealized_pnl_settlement, pos.settlement_currency
                ).amount
                margin_gbp = self._fx_rates.convert_to_gbp(
                    pos.margin_required_settlement, pos.settlement_currency
                ).amount

                total_unrealized_pnl_gbp += upnl_gbp
                bucket = exposure_by_product[pos.product_class.value]
                bucket["gross_market_value_gbp"] += abs(mv_gbp)
                bucket["net_market_value_gbp"] += mv_gbp
                bucket["unrealized_pnl_gbp"] += upnl_gbp
                bucket["margin_required_gbp"] += margin_gbp
                bucket["position_count"] += Decimal("1")

                positions_out.append(
                    {
                        **pos.to_dict(),
                        "market_value_gbp": format(quantize_currency(mv_gbp, CurrencyCode.GBP), "f"),
                        "unrealized_pnl_gbp": format(quantize_currency(upnl_gbp, CurrencyCode.GBP), "f"),
                        "margin_required_gbp": format(quantize_currency(margin_gbp, CurrencyCode.GBP), "f"),
                    }
                )

        formatted_exposure = {
            pc: {
                "position_count": int(vals["position_count"]),
                "gross_market_value_gbp": format(quantize_currency(vals["gross_market_value_gbp"], CurrencyCode.GBP), "f"),
                "net_market_value_gbp": format(quantize_currency(vals["net_market_value_gbp"], CurrencyCode.GBP), "f"),
                "unrealized_pnl_gbp": format(quantize_currency(vals["unrealized_pnl_gbp"], CurrencyCode.GBP), "f"),
                "margin_required_gbp": format(quantize_currency(vals["margin_required_gbp"], CurrencyCode.GBP), "f"),
            }
            for pc, vals in exposure_by_product.items()
        }

        return {
            "as_of_utc": format_utc(now),
            "base_currency": CurrencyCode.GBP.value,
            "fx_rates_as_of_utc": self._fx_rates.as_of_utc,
            "totals": {
                "total_cash_gbp": format(quantize_currency(total_cash_gbp, CurrencyCode.GBP), "f"),
                "total_margin_used_gbp": format(quantize_currency(total_margin_used_gbp, CurrencyCode.GBP), "f"),
                "total_margin_available_gbp": format(quantize_currency(total_margin_available_gbp, CurrencyCode.GBP), "f"),
                "total_unrealized_pnl_gbp": format(quantize_currency(total_unrealized_pnl_gbp, CurrencyCode.GBP), "f"),
                "cash_by_currency": {c: format(v, "f") for c, v in sorted(cash_by_currency.items())},
            },
            "exposure_by_product_class": formatted_exposure,
            "accounts": accounts_out,
            "positions": positions_out,
            "broker_errors": broker_errors,
        }
