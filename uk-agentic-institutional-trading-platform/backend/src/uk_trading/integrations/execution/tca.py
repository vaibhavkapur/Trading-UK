"""Project 26 adapter: execution quality and implementation shortfall.

Sibling: ``institutional-transaction-cost-analysis-platform`` (package ``tca_platform``).

The adapter translates one flagship parent ``Order`` plus its ``Fill`` records
and an arrival ``Quote`` into the sibling's raw dataset payload, then runs the
sibling's own pipeline stages:

* ``adapters.json_loader.parse_normalized_dataset``   strict normalisation, GBX -> GBP
* ``domain.reconciliation.reconcile_orders_and_fills`` de-duplication, overfill and
                                                       fee double-count guards
* ``domain.market_data.MarketTapeIndex`` / ``domain.fx.FxConverter``
* ``domain.calculator.TCACalculator.evaluate_order``   Perold implementation shortfall

Units (stated on every amount returned):

* prices on the ``TCAReport`` (``arrival_price``, ``average_fill_price``) are in the
  order's ``quote_unit`` (pence for GBX);
* ``shortfall_amount`` and ``fee_amount`` are in the settlement currency (pounds
  for a GBX-quoted order);
* ``total_cost_base`` is in the platform base currency;
* every ``*_bps`` figure is relative to the paper notional
  ``ordered_quantity * arrival_price`` unless its key says otherwise.

Sign convention: positive = cost (buy above arrival, sell below arrival).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional, Sequence

from tca_platform.adapters.json_loader import compute_input_fingerprint, parse_normalized_dataset
from tca_platform.application.service import TCAPipelineService
from tca_platform.domain.calculator import TCACalculator
from tca_platform.domain.config import TCAConfig
from tca_platform.domain.fx import FxConverter
from tca_platform.domain.market_data import MarketTapeIndex
from tca_platform.domain.models import DataQualityStatus, ParentTCAResult
from tca_platform.domain.normalizer import NormalizationError
from tca_platform.domain.reconciliation import reconcile_orders_and_fills

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingFX,
    MissingMarketData,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, utc_iso
from uk_trading.domain.models import (
    AdapterEvidence,
    AssetClass,
    Fill,
    Instrument,
    Order,
    OrderType,
    Provenance,
    Quote,
    Side,
    TCAReport,
)
from uk_trading.domain.money import MINOR_UNITS, dec_str, major_currency, to_decimal, to_quote_unit
from uk_trading.integrations.base import IntegrationAdapter

_FEE_BUCKET = "commission"  # same bucket the sibling uses for FIX tag 12 on execution reports


def _iso(value: datetime) -> str:
    return utc_iso(value).replace("Z", "+00:00")


class TCAAdapter(IntegrationAdapter):
    project_number = 26
    project_dir = "institutional-transaction-cost-analysis-platform"
    capability = "TCAAdapter"
    responsibility = "Execution quality and implementation shortfall"
    required_proof = "arrival benchmark, explicit fees and signed cost attribution (implementation shortfall)"
    operations = ["analyse"]
    limitations = [
        "decision time = arrival time: delay cost is zero by construction",
        "only the arrival-mid benchmark is computed; interval VWAP/TWAP need a market tape the flagship does not supply",
        "opportunity cost on unfilled quantity needs a supplied close price; without it total_cost_base is None",
        "one supplied FX rate is applied at arrival and at every fill time (no intraday FX path)",
        "unit multiplier only; instruments with multiplier != 1 are rejected",
        "fill fees must be in the settlement currency (or its minor unit); they are booked as 'commission'",
        "implementation_shortfall_bps is Perold execution cost on the ordered quantity (paper notional), "
        "attribution.arrival_slippage_bps is per executed share",
    ]

    # -- sibling configuration ---------------------------------------------

    def _config(self) -> TCAConfig:
        config = TCAConfig.from_json_file(self.fixture_path("configs", "default_config.json"))
        base = self.settings.base_currency.upper()
        if config.reporting_currency != base:
            config = replace(config, reporting_currency=base)
        return config

    # -- translation --------------------------------------------------------

    @staticmethod
    def _validate(order: Order, instrument: Instrument, fills: Sequence[Fill], arrival_quote: Quote) -> None:
        if not isinstance(order, Order) or not isinstance(instrument, Instrument):
            raise ValidationFailure("analyse needs a flagship Order and its Instrument")
        if not isinstance(arrival_quote, Quote):
            raise MissingMarketData("arrival quote is required for the arrival benchmark")
        if order.instrument_id != instrument.instrument_id:
            raise ValidationFailure("order and instrument refer to different instruments")
        if order.quote_unit != instrument.quote_unit or order.settlement_currency != instrument.settlement_currency:
            raise ValidationFailure("order units do not match the instrument")
        if major_currency(order.quote_unit) != order.settlement_currency:
            raise CapabilityUnsupported(
                "the sibling needs prices quoted in the settlement currency or its minor unit",
                details={"quote_unit": order.quote_unit, "settlement_currency": order.settlement_currency},
            )
        if instrument.multiplier != 1:
            raise CapabilityUnsupported(
                "the sibling computes notional as quantity * price (unit multiplier only)",
                details={"multiplier": str(instrument.multiplier)},
            )
        if arrival_quote.instrument_id != order.instrument_id:
            raise ValidationFailure("arrival quote is for a different instrument")
        if arrival_quote.quote_unit != order.quote_unit:
            raise ValidationFailure(
                "arrival quote unit does not match the order's quote unit",
                details={"quote": arrival_quote.quote_unit, "order": order.quote_unit},
            )
        if arrival_quote.bid is None or arrival_quote.ask is None:
            raise MissingMarketData("arrival quote needs both bid and ask to form the arrival mid")
        for fill in fills:
            if not isinstance(fill, Fill):
                raise ValidationFailure("fills must be flagship Fill objects")
            if fill.quote_unit != order.quote_unit or fill.settlement_currency != order.settlement_currency:
                raise ValidationFailure(
                    "fill units do not match the parent order", details={"fill_id": fill.fill_id}
                )
            if fill.fee_currency != order.settlement_currency and (
                fill.fee_currency not in MINOR_UNITS or major_currency(fill.fee_currency) != order.settlement_currency
            ):
                raise ValidationFailure(
                    "fill fee currency must be the settlement currency or its minor unit",
                    details={"fill_id": fill.fill_id, "fee_currency": fill.fee_currency},
                )
            if fill.fee_amount < 0:
                raise ValidationFailure("fill fees must be non-negative", details={"fill_id": fill.fill_id})

    def _payload(
        self,
        order: Order,
        fills: Sequence[Fill],
        arrival_quote: Quote,
        arrival_time: datetime,
        completion_time: datetime,
        fx_rate_to_base: Optional[Decimal],
        parent_fee_amount: Decimal,
        close_price: Optional[Decimal],
    ) -> dict[str, Any]:
        base = self.settings.base_currency.upper()
        parent: dict[str, Any] = {
            "parent_order_id": order.order_id,
            "instrument": order.instrument_id,
            "side": order.side.value,
            "target_qty": str(order.quantity),
            "currency": order.quote_unit,  # the sibling scales GBX/GBp prices to GBP itself
            "decision_ts": _iso(arrival_time),
            "arrival_ts": _iso(arrival_time),
            "completion_ts": _iso(completion_time),
            "strategy": "FLAGSHIP",
            "schedule_id": "FLAGSHIP",
            "broker": order.broker_id,
            "portfolio_id": order.portfolio_id,
            "parent_level_fees": {"other_fee": str(parent_fee_amount)},  # settlement currency, major units
            "parent_fees_include_child_fees": False,
        }
        if order.limit_price is not None:
            parent["limit_price"] = str(order.limit_price)
        child_fills = [
            {
                "fill_id": fill.fill_id,
                "parent_order_id": order.order_id,
                "child_order_id": fill.order_id,
                "instrument": fill.instrument_id,
                "side": fill.side.value,
                "fill_qty": str(fill.quantity),
                "fill_price": str(fill.price),
                "currency": fill.quote_unit,
                "exec_ts": _iso(fill.executed_at),
                "venue": fill.venue_id,
                "broker": fill.broker_id,
                "fees": {_FEE_BUCKET: str(fill.fee_amount)},
                "fee_currency": fill.fee_currency,
            }
            for fill in fills
        ]
        quotes = [
            {
                "instrument": order.instrument_id,
                "ts": _iso(arrival_quote.as_of),
                "bid": str(arrival_quote.bid),
                "ask": str(arrival_quote.ask),
                "bid_size": "0",
                "ask_size": "0",
                "currency": arrival_quote.quote_unit,
                "venue": "CONSOLIDATED",
            }
        ]
        trades: list[dict[str, Any]] = []
        if close_price is not None:
            trades.append(
                {
                    "instrument": order.instrument_id,
                    "ts": _iso(completion_time),
                    "price": str(close_price),
                    "size": "1",
                    "currency": order.quote_unit,
                    "venue": order.venue_id,
                    "is_close_auction": True,
                }
            )
        fx_rates: list[dict[str, Any]] = []
        if order.settlement_currency != base and fx_rate_to_base is not None:
            stamps = sorted({arrival_time, *[fill.executed_at for fill in fills]})
            fx_rates = [
                {
                    "base_currency": order.settlement_currency,
                    "quote_currency": base,
                    "ts": _iso(stamp),
                    "rate": str(fx_rate_to_base),
                    "source": "FLAGSHIP_SUPPLIED",
                }
                for stamp in stamps
            ]
        return {
            "dataset_name": f"flagship-order-{order.order_id}",
            "parent_orders": [parent],
            "child_fills": child_fills,
            "market_quotes": quotes,
            "market_trades": trades,
            "fx_rates": fx_rates,
        }

    # -- operation ----------------------------------------------------------

    def analyse(
        self,
        order: Order,
        instrument: Instrument,
        fills: Sequence[Fill],
        *,
        arrival_quote: Quote,
        arrival_time: Optional[datetime] = None,
        completion_time: Optional[datetime] = None,
        fx_rate_to_base: Optional[Decimal] = None,
        parent_fee_amount: Decimal = Decimal("0"),
        close_price: Optional[Decimal] = None,
    ) -> TCAReport:
        """Implementation shortfall of one parent order against its arrival mid.

        ``fills`` are the child fills of the order (their ``order_id`` may be the
        parent's or a child order's). ``arrival_time`` defaults to
        ``arrival_quote.as_of``; ``completion_time`` to the last fill time.
        ``fx_rate_to_base`` is units of base currency per one unit of the
        settlement currency and is mandatory when they differ.
        ``parent_fee_amount`` is an order-level fee in the settlement currency
        that is *not* already on the fills. ``close_price`` (quote unit) enables
        the opportunity-cost term for unfilled quantity.
        """
        fills = list(fills)
        self._validate(order, instrument, fills, arrival_quote)
        # Canonical order, so the result does not depend on how the caller ordered the fills.
        fills.sort(key=lambda fill: (fill.executed_at, fill.fill_id))
        base = self.settings.base_currency.upper()
        arrival = arrival_time or arrival_quote.as_of
        if arrival.tzinfo is None:
            raise ValidationFailure("arrival_time must be timezone-aware")
        arrival = arrival.astimezone(timezone.utc)
        completion = completion_time or max([arrival, *[fill.executed_at for fill in fills]])
        if completion.tzinfo is None:
            raise ValidationFailure("completion_time must be timezone-aware")
        completion = completion.astimezone(timezone.utc)
        parent_fee = to_decimal(parent_fee_amount, field="parent_fee_amount")
        if parent_fee < 0:
            raise ValidationFailure("parent_fee_amount must be non-negative")
        if close_price is not None:
            close_price = to_decimal(close_price, field="close_price")
            if close_price <= 0:
                raise ValidationFailure("close_price must be positive")
        if fx_rate_to_base is not None:
            fx_rate_to_base = to_decimal(fx_rate_to_base, field="fx_rate_to_base")
            if fx_rate_to_base <= 0:
                raise ValidationFailure("fx_rate_to_base must be positive")
        if order.settlement_currency == base:
            if fx_rate_to_base is not None and fx_rate_to_base != 1:
                raise ValidationFailure("fx_rate_to_base must be 1 (or omitted) when settlement currency is the base")
        elif fx_rate_to_base is None:
            raise MissingFX(
                f"no FX rate supplied to convert {order.settlement_currency} costs into {base}",
                details={"order_id": order.order_id, "pair": f"{order.settlement_currency}/{base}"},
            )

        config = self._config()
        payload = self._payload(
            order, fills, arrival_quote, arrival, completion, fx_rate_to_base, parent_fee, close_price
        )
        try:
            parents, child_fills, quotes, trades, fx_rates = parse_normalized_dataset(payload, config)
            reconciled, global_issues = reconcile_orders_and_fills(parents, child_fills, config)
            calculator = TCACalculator(
                tape=MarketTapeIndex(quotes=quotes, trades=trades, config=config),
                fx=FxConverter(rates=fx_rates, config=config),
                config=config,
            )
            result: ParentTCAResult = calculator.evaluate_order(reconciled[0])
        except NormalizationError as exc:
            raise ValidationFailure(f"sibling TCA normalisation rejected the input: {exc}") from exc
        except (ValueError, ArithmeticError, IndexError) as exc:
            raise IntegrationFailure(f"sibling TCA engine failed: {exc}") from exc

        reasons = list(result.reason_codes)
        if global_issues:
            raise ValidationFailure(
                "sibling reconciliation rejected the fills",
                details={"issues": [issue.code for issue in global_issues]},
            )
        if result.status == DataQualityStatus.QUARANTINED:
            raise ValidationFailure(
                "sibling reconciliation quarantined the order; fills are inconsistent with the parent",
                details={"reason_codes": reasons, "issues": [i.to_dict() for i in result.reconciliation_issues]},
            )
        arrival_obs = result.benchmarks.arrival
        if arrival_obs.price is None:
            details = {"reason_codes": list(arrival_obs.reason_codes), "order_id": order.order_id}
            if "STALE_QUOTE" in arrival_obs.reason_codes:
                raise StaleData(
                    f"arrival quote is older than the sibling's {config.max_quote_age_seconds}s benchmark window",
                    details=details,
                )
            raise MissingMarketData("no usable arrival quote at or before the arrival time", details=details)
        if result.fx_rate_used is None:
            raise MissingFX(
                f"sibling could not resolve {order.settlement_currency}/{base} FX",
                details={"reason_codes": reasons},
            )

        shortfall = result.implementation_shortfall
        unit = order.quote_unit
        average_fill = (
            to_quote_unit(result.vwap_exec_price, unit) if result.vwap_exec_price is not None else None
        )
        limitations = list(self.limitations)
        # Opportunity cost needs a close the caller supplied. Without one the sibling either
        # reports it as missing or, when the arrival quote happens to be the last quote at or
        # after completion, falls back to that quote (DEGRADED, CLOSE_FALLBACK_TO_LAST_QUOTE).
        # The arrival quote is not a close, so that fallback is never reported as a cost.
        opportunity_known = result.unfilled_qty == 0 or close_price is not None
        opportunity_local = shortfall.opportunity_cost_local if opportunity_known else None
        opportunity_base = shortfall.opportunity_cost_reporting if opportunity_known else None
        opportunity_bps = shortfall.opportunity_cost_bps if opportunity_known else None
        total_local = shortfall.total_is_local if opportunity_known else None
        total_base = shortfall.total_is_reporting if opportunity_known else None
        total_bps = shortfall.total_is_bps if opportunity_known else None
        if total_base is None:
            limitations.append(
                "unfilled quantity has no close price: opportunity cost and total_cost_base are not available "
                f"(sibling reasons: {', '.join(shortfall.reason_codes) or 'none'})"
            )
        child_order_ids: list[str] = []
        for fill in fills:
            if fill.order_id != order.order_id and fill.order_id not in child_order_ids:
                child_order_ids.append(fill.order_id)

        attribution: dict[str, Any] = {
            "engine": "tca_platform.domain.calculator.TCACalculator.evaluate_order",
            "config_version": config.config_version,
            "config_fingerprint": config.fingerprint(),
            "input_fingerprint": compute_input_fingerprint(payload),
            "status": result.status.value,
            "reason_codes": reasons,
            "units": {
                "price": unit,
                "settlement_currency": order.settlement_currency,
                "base_currency": base,
                "bps_denominator": "ordered_quantity * arrival_mid (paper notional)",
            },
            "arrival_mid_settlement_per_unit": arrival_obs.price,
            "arrival_quote_time": arrival_obs.reference_ts,
            "arrival_slippage_bps_per_executed_share": result.arrival_slippage_bps,
            "unfilled_quantity": result.unfilled_qty,
            "fill_rate_pct": result.fill_rate_pct,
            "benchmark_notional_settlement": shortfall.benchmark_notional_local,
            "executed_notional_settlement": result.executed_notional_local,
            "delay_cost_bps": shortfall.delay_cost_bps,
            "execution_cost_bps": shortfall.execution_cost_bps,
            "explicit_fees_bps": shortfall.explicit_fees_bps,
            "opportunity_cost_bps": opportunity_bps,
            "total_is_bps": total_bps,
            "delay_cost_settlement": shortfall.delay_cost_local,
            "execution_cost_settlement": shortfall.execution_cost_local,
            "explicit_fees_settlement": shortfall.explicit_fees_local,
            "opportunity_cost_settlement": opportunity_local,
            "total_is_settlement": total_local,
            "execution_cost_base": shortfall.execution_cost_reporting,
            "explicit_fees_base": shortfall.explicit_fees_reporting,
            "opportunity_cost_base": opportunity_base,
            "total_is_base": total_base,
            "fees_breakdown_settlement": {
                key: Decimal(value) for key, value in result.fees_breakdown_local.to_dict().items()
            },
            "reconciliation_issues": [issue.to_dict() for issue in result.reconciliation_issues],
            "child_fills": [
                {
                    "fill_id": child.fill_id,
                    "venue": child.venue,
                    "quantity": child.fill_qty,
                    "price": to_quote_unit(child.fill_price, unit),
                    "arrival_slippage_bps": child.arrival_slippage_bps,
                    "explicit_fee_settlement": child.explicit_fee_local,
                }
                for child in result.child_metrics
            ],
        }
        # Identity is taken from the reconciled (de-duplicated) economics, so replaying the
        # same fills, or the same fills delivered twice, yields the same report id.
        report_id = "tca-" + canonical_hash(
            {
                "parent_order_id": order.order_id,
                "config": attribution["config_fingerprint"],
                "side": order.side.value,
                "ordered_quantity": result.target_qty,
                "arrival_time": arrival,
                "completion_time": completion,
                "arrival_mid": arrival_obs.price,
                "fills": [
                    [child.fill_id, child.fill_qty, child.fill_price, child.explicit_fee_local]
                    for child in result.child_metrics
                ],
                "parent_fee": parent_fee,
                "fx_rate_to_base": result.fx_rate_used,
                "close_price": close_price,
            }
        )[:20]
        return TCAReport(
            report_id=report_id,
            parent_order_id=order.order_id,
            child_order_ids=child_order_ids,
            side=order.side,
            arrival_price=to_quote_unit(arrival_obs.price, unit),
            arrival_time=arrival,
            quote_unit=unit,
            filled_quantity=result.filled_qty,
            ordered_quantity=result.target_qty,
            average_fill_price=average_fill,
            implementation_shortfall_bps=shortfall.execution_cost_bps,
            shortfall_amount=shortfall.execution_cost_local,
            fee_amount=shortfall.explicit_fees_local,
            fee_currency=order.settlement_currency,
            total_cost_base=total_base,
            fx_rate_to_base=result.fx_rate_used,
            limitations=limitations,
            attribution=attribution,
        )

    # -- self check ---------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        config = self._config()
        golden = TCAPipelineService(config).verify_golden_cases(self.fixture_path("fixtures", "golden_cases.json"))
        if not golden["passed"]:
            raise IntegrationFailure(
                "sibling TCA golden cases failed",
                details={"failed": [c["order_id"] for c in golden["checks"] if not c["passed"]]},
            )
        buy = self.analyse(*_reference_case(Side.BUY), arrival_quote=_reference_quote())
        sell = self.analyse(*_reference_case(Side.SELL), arrival_quote=_reference_quote())
        for label, report in (("buy", buy), ("sell", sell)):
            if report.implementation_shortfall_bps != Decimal("15.3846") or report.shortfall_amount != Decimal("240"):
                raise IntegrationFailure(f"TCA self-check: {label} known answer mismatch")
        summary = {
            "sibling_golden_cases": {
                "checked_orders": golden["checked_orders"],
                "passed": golden["passed"],
                "total_is_bps": {c["order_id"]: c["total_is_bps"] for c in golden["checks"]},
            },
            "config_fingerprint": config.fingerprint(),
            "buy_1500_arrival_10400": _summary(buy),
            "sell_1500_arrival_10400": _summary(sell),
        }
        return self.evidence(
            invoked=[
                "tca_platform.application.service.TCAPipelineService.verify_golden_cases(fixtures/golden_cases.json)",
                "tca_platform.adapters.json_loader.parse_normalized_dataset",
                "tca_platform.domain.reconciliation.reconcile_orders_and_fills",
                "tca_platform.domain.calculator.TCACalculator.evaluate_order",
            ],
            summary=summary,
        )


def _summary(report: TCAReport) -> dict[str, Any]:
    return {
        "arrival_price_gbx": dec_str(report.arrival_price),
        "average_fill_price_gbx": dec_str(report.average_fill_price) if report.average_fill_price else None,
        "implementation_shortfall_bps": str(report.implementation_shortfall_bps),
        "shortfall_amount_gbp": str(report.shortfall_amount),
        "fee_amount_gbp": str(report.fee_amount),
        "total_cost_base_gbp": str(report.total_cost_base),
        "total_is_bps": str(report.attribution["total_is_bps"]),
    }


# -- reference scenario for self_check ---------------------------------------
# BUY 1,500 at arrival mid 10,400 GBX, fills 600 @ 10,410 and 900 @ 10,420
# (average 10,416 => 16 GBX/share = 15.3846 bps); the SELL mirror fills below arrival.

_REF_TIME = datetime(2026, 11, 27, 9, 30, 0, tzinfo=timezone.utc)
_REF_INSTRUMENT = "EQ-AZN-XLON"


def _reference_quote() -> Quote:
    return Quote(
        instrument_id=_REF_INSTRUMENT,
        bid=Decimal("10398"),
        ask=Decimal("10402"),
        last=Decimal("10400"),
        quote_unit="GBX",
        source_time=_REF_TIME,
        received_time=_REF_TIME,
        as_of=_REF_TIME,
        source_id="tca-self-check",
        executable=True,
    )


def _reference_case(side: Side) -> tuple:
    instrument = Instrument(
        instrument_id=_REF_INSTRUMENT,
        symbol="AZN",
        name="AstraZeneca PLC (synthetic)",
        asset_class=AssetClass.EQUITY,
        venue_ids={"XLON": "AZN.L"},
        quote_unit="GBX",
        settlement_currency="GBP",
        tick_size=Decimal("1"),
        lot_size=Decimal("1"),
        provenance=Provenance(source_id="tca-self-check", synthetic=True),
    )
    order = Order(
        order_id=f"ord-tca-{side.value.lower()}",
        client_order_id=f"cl-tca-{side.value.lower()}",
        proposal_id="prop-tca",
        leg_id="leg-1",
        account_id="ACC-DEMO-GBP-001",
        portfolio_id="PF-DEMO-001",
        broker_id="SIM-BROKER",
        venue_id="XLON",
        instrument_id=_REF_INSTRUMENT,
        side=side,
        quantity=Decimal("1500"),
        order_type=OrderType.LIMIT,
        limit_price=Decimal("10450") if side == Side.BUY else Decimal("10350"),
        quote_unit="GBX",
        settlement_currency="GBP",
        created_at=_REF_TIME,
        correlation_id="corr-tca",
    )
    prices = ("10410", "10420") if side == Side.BUY else ("10390", "10380")
    fills = []
    for index, (quantity, price, fee) in enumerate(
        (("600", prices[0], "3.12"), ("900", prices[1], "4.69")), start=1
    ):
        qty, px = Decimal(quantity), Decimal(price)
        fills.append(
            Fill(
                fill_id=f"fill-tca-{side.value.lower()}-{index}",
                exec_id=f"exec-tca-{side.value.lower()}-{index}",
                order_id=order.order_id,
                instrument_id=_REF_INSTRUMENT,
                side=side,
                quantity=qty,
                price=px,
                quote_unit="GBX",
                gross_amount=qty * px / Decimal("100"),
                fee_amount=Decimal(fee),
                fee_currency="GBP",
                settlement_currency="GBP",
                executed_at=_REF_TIME.replace(second=index * 10),
                venue_id="XLON",
                broker_id="SIM-BROKER",
            )
        )
    return order, instrument, fills
