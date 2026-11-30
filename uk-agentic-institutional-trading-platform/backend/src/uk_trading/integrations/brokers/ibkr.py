"""Project 1 - Interactive Brokers trading engine (offline LSE simulator).

Drives the sibling ``ib_engine.TradingEngine`` wired to its own
``LocalExchangeSimulator``: contract model, stale-quote gate, pre-trade risk
engine, OMS, GBX->GBP conversion, commission/SDRT model, paper portfolio and
local-vs-broker reconciliation are all the sibling's. The adapter only
translates flagship ``Instrument``/``Quote``/``Order`` objects into
``ContractSpec``/``RawQuote``/``OrderIntent`` and normalises the sibling's
execution reports. Every call builds a fresh engine on a ``FakeClock`` so no
state is shared between calls.

``instrument.venue_ids["ibkr"]`` must hold the IBKR ``conId`` as a decimal
integer string (for example ``"26559802"``).
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar, Optional

from ib_engine.clock import FakeClock, format_utc
from ib_engine.config import EngineConfig, FeeConfig, MarketDataConfig, RiskConfig, SessionConfig
from ib_engine.engine import TradingEngine
from ib_engine.journal import ExecutionJournal
from ib_engine.market_data import MarketDataError
from ib_engine.models import (
    ContractQuery,
    ContractSpec,
    OrderIntent,
    RawQuote,
    TimeInForce,
)
from ib_engine.models import ExecutionReport as IBExecution
from ib_engine.models import OrderSide as IBSide
from ib_engine.models import OrderStatus as IBStatus
from ib_engine.models import OrderType as IBOrderType
from ib_engine.oms import OrderManagementSystem
from ib_engine.simulator import LocalExchangeSimulator

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingMarketData,
    PlatformError,
    PolicyDenied,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.hashing import file_sha256
from uk_trading.domain.models import (
    AdapterEvidence,
    AssetClass,
    BrokerCapabilities,
    DataQuality,
    ExecutionReport,
    Instrument,
    Order,
    OrderType,
    Provenance,
    Quote,
    Side,
)
from uk_trading.domain.money import major_currency, to_major
from uk_trading.integrations.brokers.base import BrokerAdapter

SOURCE = "interactive-brokers-trading-engine:ib_engine.simulator.LocalExchangeSimulator"
VENUE_KEY = "ibkr"

_VALIDATION_CODES = frozenset(
    {
        "INVALID_QUANTITY",
        "BELOW_MIN_SIZE",
        "INVALID_LOT_SIZE",
        "INVALID_LIMIT_PRICE",
        "INVALID_TICK",
        "INVALID_MARKET_ORDER",
    }
)


class IBKRBrokerAdapter(BrokerAdapter):
    project_number = 1
    project_dir = "interactive-brokers-trading-engine"
    capability = "IBKRBrokerAdapter"
    responsibility = "LSE equity orders, fills and reconciliation"
    required_proof = "paper GBX quote to GBP cash fill"
    broker_id = "ibkr"
    operations = ["capabilities", "execute_paper_order", "order_status", "settle_paper_order"]
    limitations = [
        "offline LocalExchangeSimulator only; the sibling's TWS paper transport is never constructed",
        "each call runs a fresh sibling engine funded with PAPER_CASH_GBP; no inventory carries over",
        "sibling risk limits are configured from the PAPER_* constants (the sibling defaults cap an "
        "order at GBP 25,000); the flagship policy gate is the authority on real limits",
        "sibling short-sale block is disabled (allow_short_selling=True) because a fresh engine holds "
        "no inventory; the flagship ledger must enforce sell-side availability",
        "fills execute at the touch (ask for buys, bid for sells) chosen by the sibling auto-fill "
        "model; no queue position, depth or auctions",
        "commission minimum (GBP 3.00) is charged per execution, so fees depend on the fill schedule",
        "instrument.venue_ids['ibkr'] must be the IBKR conId; SDRT applies to EQUITY buys, never ETF",
    ]

    PAPER_CASH_GBP: ClassVar[Decimal] = Decimal("10000000.00")
    PAPER_MAX_ORDER_QUANTITY: ClassVar[Decimal] = Decimal("1000000")
    PAPER_MAX_ORDER_NOTIONAL_GBP: ClassVar[Decimal] = Decimal("5000000.00")
    PAPER_MAX_POSITION_NOTIONAL_GBP: ClassVar[Decimal] = Decimal("5000000.00")

    # -- capabilities ------------------------------------------------------

    def capabilities(self) -> BrokerCapabilities:
        fees = FeeConfig()
        native_types = sorted(t.value for t in IBOrderType)
        return BrokerCapabilities(
            broker_id=self.broker_id,
            account_alias=f"IBKR-PAPER-{SessionConfig().account_id}",
            asset_classes=[AssetClass.EQUITY, AssetClass.ETF],
            venues=["XLON"],
            order_types=[OrderType.MARKET, OrderType.LIMIT],
            supports_partial_fills=True,
            supports_streaming=False,
            constraints={
                "venue_id_key": "ibkr = IBKR conId (integer string)",
                "native_order_types": ",".join(native_types),
                "quote_unit": "GBX (pence) or GBP; settlement must be the major currency of the quote unit",
                "commission": f"{fees.commission_rate_bps} bps of gross, minimum GBP {fees.min_commission_gbp} per execution",
                "stamp_duty": f"{fees.uk_stamp_duty_rate * 100}% SDRT on EQUITY buys; ETF exempt",
                "time_in_force": "DAY",
            },
            unsupported=[
                "asset_class:FX (sibling catalogue lists an IDEALPRO CASH contract but this adapter is LSE-only)",
                "asset_class:CFD",
                "asset_class:SPREAD_BET",
                "asset_class:GILT",
                "asset_class:OPTION",
                "asset_class:METAL_FORWARD",
                "order_type:STOP",
                "live trading (sibling hard-blocks ports 7496/4001)",
            ],
        )

    # -- port --------------------------------------------------------------

    def execute_paper_order(
        self,
        order: Order,
        instrument: Instrument,
        quote: Quote,
        *,
        clock: datetime,
        fill_schedule: Optional[list[Decimal]] = None,
    ) -> list[ExecutionReport]:
        return self._simulate(order, instrument, quote, clock, fill_schedule)["reports"]

    def settle_paper_order(
        self,
        order: Order,
        instrument: Instrument,
        quote: Quote,
        *,
        clock: datetime,
        fill_schedule: Optional[list[Decimal]] = None,
    ) -> dict[str, Any]:
        """Execute ``order`` and return the sibling's cash arithmetic and reconciliation.

        Result keys: ``reports`` (as ``execute_paper_order``), ``fills`` (per
        execution: quantity, price in quote unit, sibling settlement price,
        gross/commission/stamp duty/net cash in settlement currency taken from
        the sibling paper ledger), ``totals``, ``cash`` (opening/closing paper
        cash, local and broker side), ``position``, ``order`` (sibling OMS
        record) and ``reconciliation`` (sibling local-vs-broker report).
        """
        result = self._simulate(order, instrument, quote, clock, fill_schedule)
        result.pop("engine", None)
        return result

    def order_status(self, order: Order, reports: list[ExecutionReport]) -> dict[str, Any]:
        """Replay ``reports`` through the sibling ``OrderManagementSystem``.

        Duplicate ``exec_id`` deliveries are suppressed by the sibling OMS, so a
        re-sent acknowledgement or fill never double counts.
        """
        fake = FakeClock(order.created_at)
        journal = ExecutionJournal(":memory:", config_version="ukt-status-replay", clock=fake)
        try:
            oms = OrderManagementSystem(
                client_id=SessionConfig().client_id,
                config_version="ukt-status-replay",
                journal=journal,
                clock=fake,
            )
            spec = ContractSpec(
                con_id=1,
                symbol=order.instrument_id,
                local_symbol=order.instrument_id,
                sec_type="STK",
                exchange="SMART",
                primary_exchange="LSE",
                currency=order.quote_unit,
                settlement_currency=order.settlement_currency,
                price_multiplier=to_major(Decimal("1"), order.quote_unit),
                min_tick=Decimal("0.000001"),
            )
            oms.register_pending_order(self._intent(order, spec.con_id), spec, 1)
            for report in sorted(reports, key=lambda r: r.sequence):
                if report.client_order_id != order.client_order_id:
                    raise ValidationFailure(
                        "execution report belongs to a different order",
                        details={"expected": order.client_order_id, "got": report.client_order_id},
                    )
                record = oms.get_by_order_id(1)
                filled = record.filled_qty if record is not None else Decimal("0")
                if report.exec_type == "NEW":
                    oms.on_order_status(
                        order_id=1, status=IBStatus.SUBMITTED, filled=filled,
                        remaining=order.quantity - filled, avg_fill_price_quote=Decimal("0"), perm_id=1,
                    )
                elif report.exec_type in ("PARTIAL_FILL", "FILL"):
                    if report.last_price is None or report.last_quantity <= 0:
                        raise ValidationFailure("fill report without price or quantity")
                    oms.on_execution(
                        IBExecution(
                            exec_id=report.exec_id, order_id=1, perm_id=1, client_id=SessionConfig().client_id,
                            con_id=1, symbol=order.instrument_id, side=IBSide(order.side.value),
                            shares=report.last_quantity, price_quote=report.last_price,
                            price_settlement=spec.quote_to_settlement_price(report.last_price),
                            quote_currency=order.quote_unit, settlement_currency=order.settlement_currency,
                            exchange="LSE", timestamp=report.executed_at, order_ref=order.client_order_id,
                        )
                    )
                elif report.exec_type in ("CANCELLED", "REJECTED"):
                    oms.on_order_status(
                        order_id=1, status=IBStatus(report.exec_type), filled=filled, remaining=Decimal("0"),
                        avg_fill_price_quote=Decimal("0"), perm_id=1, reason=report.reject_reason or "",
                    )
                else:
                    raise ValidationFailure(f"unknown exec_type {report.exec_type!r}")
            record = oms.get_by_intent(order.client_order_id)
            if record is None:  # pragma: no cover - register_pending_order always creates it
                raise IntegrationFailure("sibling OMS lost the replayed order")
            return {
                "client_order_id": order.client_order_id,
                "native_status": record.status.value,
                "cumulative_quantity": record.filled_qty,
                "average_price": record.avg_fill_price_quote if record.filled_qty > 0 else None,
                "duplicate_executions_suppressed": oms.duplicate_executions_suppressed,
            }
        finally:
            journal.close()

    # -- self check --------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        contracts_path = self.fixture_path("fixtures", "uk_contracts.json")
        quotes_path = self.fixture_path("fixtures", "uk_quotes.json")
        contract = next(c for c in json.loads(contracts_path.read_text(encoding="utf-8")) if c["symbol"] == "AZN")
        raw = next(q for q in json.loads(quotes_path.read_text(encoding="utf-8")) if q["con_id"] == contract["con_id"])
        clock = datetime.fromisoformat(raw["timestamp"].replace("Z", "+00:00"))
        instrument = Instrument(
            instrument_id="EQ-AZN-XLON", symbol="AZN", name=contract["description"],
            asset_class=AssetClass.EQUITY, venue_ids={"XLON": "AZN.L", VENUE_KEY: str(contract["con_id"])},
            quote_unit=contract["currency"], settlement_currency=contract["settlement_currency"],
            tick_size=Decimal(contract["min_tick"]), lot_size=Decimal(contract["lot_size"]),
            provenance=Provenance(source_id="ib_engine:fixtures/uk_contracts.json", synthetic=True),
        )
        quote = Quote(
            instrument_id=instrument.instrument_id, bid=Decimal(raw["bid"]), ask=Decimal(raw["ask"]),
            last=Decimal(raw["last"]), quote_unit=raw["currency"], source_time=clock, received_time=clock,
            as_of=clock, source_id="ib_engine:fixtures/uk_quotes.json", executable=True,
        )
        order = Order(
            order_id="ord-selfcheck-ibkr", client_order_id="cl-selfcheck-ibkr", proposal_id="prop-selfcheck",
            leg_id="leg-1", account_id="ACC-SELFCHECK", portfolio_id="PF-SELFCHECK", broker_id=self.broker_id,
            venue_id="XLON", instrument_id=instrument.instrument_id, side=Side.BUY, quantity=Decimal("1000"),
            order_type=OrderType.LIMIT, limit_price=Decimal(raw["ask"]), quote_unit=instrument.quote_unit,
            settlement_currency=instrument.settlement_currency, created_at=clock, correlation_id="corr-selfcheck-ibkr",
        )
        result = self.settle_paper_order(order, instrument, quote, clock=clock, fill_schedule=[Decimal("400"), Decimal("600")])
        if not result["reconciliation"]["matched"] or result["order"]["native_status"] != "FILLED":
            raise IntegrationFailure("ib_engine paper fill did not reconcile", details={"order": result["order"]})
        status = self.order_status(order, result["reports"])
        return self.evidence(
            invoked=[
                "ib_engine.engine.TradingEngine.submit_order",
                "ib_engine.simulator.LocalExchangeSimulator.simulate_fill",
                "ib_engine.portfolio.PaperPortfolio.reconcile",
                "ib_engine.oms.OrderManagementSystem.on_execution",
            ],
            summary={
                "fixture_sha256": {"uk_contracts.json": file_sha256(contracts_path), "uk_quotes.json": file_sha256(quotes_path)},
                "fixture_clock": format_utc(clock),
                "order": "BUY 1000 AZN LIMIT at the fixture ask, filled 400 then 600",
                "fill_price_gbx": str(result["fills"][0]["price_quote"]),
                "exec_types": [r.exec_type for r in result["reports"]],
                "totals": {k: str(v) for k, v in result["totals"].items()},
                "closing_cash_gbp": str(result["cash"]["closing"]),
                "reconciliation_matched": result["reconciliation"]["matched"],
                "native_status": status["native_status"],
            },
        )

    # -- internals ---------------------------------------------------------

    def _contract(self, instrument: Instrument) -> ContractSpec:
        native = instrument.venue_ids.get(VENUE_KEY)
        if native is None:
            raise CapabilityUnsupported(
                f"{instrument.instrument_id} has no IBKR conId (venue_ids['{VENUE_KEY}'])",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        if not native.isdigit() or int(native) <= 0:
            raise ValidationFailure(
                "venue_ids['ibkr'] must be a positive integer conId", details={"value": native}
            )
        if major_currency(instrument.quote_unit) != instrument.settlement_currency:
            raise CapabilityUnsupported(
                f"ibkr adapter cannot settle {instrument.quote_unit} quotes in {instrument.settlement_currency}",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        if instrument.multiplier != 1:
            raise CapabilityUnsupported("ibkr adapter supports multiplier 1 cash instruments only")
        return ContractSpec(
            con_id=int(native),
            symbol=instrument.symbol.upper(),
            local_symbol=instrument.symbol.upper(),
            sec_type="STK",
            exchange="SMART",
            primary_exchange="LSE",
            currency=instrument.quote_unit,
            settlement_currency=instrument.settlement_currency,
            price_multiplier=to_major(Decimal("1"), instrument.quote_unit),
            min_tick=instrument.tick_size,
            min_size=instrument.lot_size,
            lot_size=instrument.lot_size,
            trading_permissions=("UK_STK_TRADE", "UK_STK_L1"),
            market_data_entitled=True,
            stamp_duty_applicable=instrument.asset_class == AssetClass.EQUITY,
            description=instrument.name,
        )

    @staticmethod
    def _intent(order: Order, con_id: int) -> OrderIntent:
        return OrderIntent(
            intent_id=order.client_order_id,
            correlation_id=order.correlation_id,
            contract_query=ContractQuery(con_id=con_id),
            side=IBSide(order.side.value),
            order_type=IBOrderType.LMT if order.order_type == OrderType.LIMIT else IBOrderType.MKT,
            quantity=order.quantity,
            limit_price=order.limit_price if order.order_type == OrderType.LIMIT else None,
            tif=TimeInForce.DAY,
            created_at=order.created_at,
        )

    def _check_inputs(self, order: Order, instrument: Instrument, quote: Quote) -> None:
        if order.broker_id != self.broker_id:
            raise ValidationFailure(f"order is routed to {order.broker_id!r}, not {self.broker_id!r}")
        if not (order.instrument_id == instrument.instrument_id == quote.instrument_id):
            raise ValidationFailure("order, instrument and quote refer to different instruments")
        if not (order.quote_unit == instrument.quote_unit == quote.quote_unit):
            raise ValidationFailure("order, instrument and quote disagree on the quote unit")
        if order.settlement_currency != instrument.settlement_currency:
            raise ValidationFailure("order and instrument disagree on the settlement currency")
        if order.quantity <= 0:
            raise ValidationFailure("order quantity must be positive")
        if order.order_type == OrderType.LIMIT and (order.limit_price is None or order.limit_price <= 0):
            raise ValidationFailure("limit orders require a positive limit_price")
        if quote.quality == DataQuality.STALE:
            raise StaleData(f"quote for {quote.instrument_id} is flagged STALE")
        if quote.bid is None or quote.ask is None or quote.quality == DataQuality.MISSING or not quote.executable:
            raise MissingMarketData(f"no executable two-sided quote for {quote.instrument_id}")

    def _engine(self, spec: ContractSpec, raw: RawQuote, clock: datetime, *, auto_fill: bool) -> tuple[TradingEngine, FakeClock]:
        config = EngineConfig(
            config_version="ukt-offline-paper",
            mode="simulator",
            base_currency="GBP",
            initial_cash={spec.settlement_currency: self.PAPER_CASH_GBP},
            market_data=MarketDataConfig(max_quote_age_seconds=float(self.settings.quote_max_age_seconds)),
            risk=RiskConfig(
                max_order_quantity=self.PAPER_MAX_ORDER_QUANTITY,
                max_order_notional_gbp=self.PAPER_MAX_ORDER_NOTIONAL_GBP,
                max_position_notional_gbp=self.PAPER_MAX_POSITION_NOTIONAL_GBP,
                allow_short_selling=True,
            ),
            journal_path=":memory:",
            contracts_path=None,
            quotes_path=None,
            replay_path=None,
        )
        fake = FakeClock(clock)
        engine = TradingEngine(config, clock=fake, contracts=[spec], quotes=[raw], auto_fill=auto_fill)
        if not isinstance(engine.transport, LocalExchangeSimulator):  # pragma: no cover - mode is fixed
            raise IntegrationFailure("ib_engine did not select its offline simulator")
        engine.connect(correlation_id="ukt-connect")
        engine.ingest_quote(raw)
        return engine, fake

    @staticmethod
    def _raise_for_rejection(reasons: tuple[str, ...]) -> None:
        codes = [r.split(":", 1)[0] for r in reasons]
        details = {"reason_code": codes[0] if codes else "UNKNOWN", "reason_codes": codes, "reasons": list(reasons)}
        for reason in reasons:
            if reason.startswith("MARKET_DATA_BLOCKED"):
                if "Stale quote" in reason or "in the future" in reason:
                    raise StaleData(reason, details=details)
                raise MissingMarketData(reason, details=details)
        if any(code in _VALIDATION_CODES for code in codes):
            raise ValidationFailure("; ".join(reasons), details=details)
        raise PolicyDenied("ib_engine pre-trade risk rejected the order: " + "; ".join(codes), details=details)

    def _report(
        self, order: Order, sequence: int, exec_type: str, *, cumulative: Decimal, executed_at: datetime,
        last_quantity: Decimal = Decimal("0"), last_price: Optional[Decimal] = None,
        fee: Decimal = Decimal("0"), reject_reason: Optional[str] = None,
    ) -> ExecutionReport:
        return ExecutionReport(
            exec_id=self.exec_id(order, sequence), order_id=order.order_id, client_order_id=order.client_order_id,
            broker_id=self.broker_id, venue_id=order.venue_id, sequence=sequence, exec_type=exec_type,
            last_quantity=last_quantity, last_price=last_price, cumulative_quantity=cumulative,
            leaves_quantity=Decimal("0") if exec_type == "REJECTED" else order.quantity - cumulative,
            quote_unit=order.quote_unit, fee_amount=fee, fee_currency=order.settlement_currency,
            settlement_currency=order.settlement_currency, executed_at=executed_at,
            reject_reason=reject_reason, source=SOURCE,
        )

    def _simulate(
        self, order: Order, instrument: Instrument, quote: Quote, clock: datetime,
        fill_schedule: Optional[list[Decimal]],
    ) -> dict[str, Any]:
        self._check_inputs(order, instrument, quote)
        self.ensure_supported(instrument, order.order_type)
        schedule = self.validate_fill_schedule(order, fill_schedule)
        spec = self._contract(instrument)
        raw = RawQuote(
            con_id=spec.con_id, bid=quote.bid, ask=quote.ask, last=quote.last, bid_size=Decimal("0"),
            ask_size=Decimal("0"), timestamp=quote.as_of, currency=quote.quote_unit, source=quote.source_id,
        )
        intent = self._intent(order, spec.con_id)
        try:
            # 1. Price discovery: let the sibling simulator auto-fill the same order.
            probe, _ = self._engine(spec, raw, clock, auto_fill=True)
            try:
                _, probe_decision = probe.submit_order(intent)
                if not probe_decision.approved:
                    self._raise_for_rejection(probe_decision.reasons)
                probe_fills = probe.oms.all_executions()
                fill_price = probe_fills[0].price_quote if probe_fills else None
            finally:
                probe.shutdown()

            # 2. Scheduled execution with the sibling-determined touch price.
            engine, fake = self._engine(spec, raw, clock, auto_fill=False)
            try:
                opening_cash = engine.portfolio.get_cash(spec.settlement_currency)
                record, decision = engine.submit_order(intent)
                if not decision.approved:
                    self._raise_for_rejection(decision.reasons)
                if record.status == IBStatus.REJECTED or record.order_id is None:
                    reports = [self._report(order, 1, "REJECTED", cumulative=Decimal("0"), executed_at=fake.now(),
                                            reject_reason=record.last_reason or "REJECTED")]
                    fills: list[dict[str, Any]] = []
                else:
                    reports = [self._report(order, 1, "NEW", cumulative=Decimal("0"), executed_at=fake.now())]
                    fills = []
                    if fill_price is not None:
                        for quantity in schedule:
                            fake.advance(1)
                            before = engine.portfolio.get_cash(spec.settlement_currency)
                            execution = engine.transport.simulate_fill(record.order_id, quantity, fill_price)
                            after = engine.portfolio.get_cash(spec.settlement_currency)
                            fees = execution.commission + execution.tax
                            movement = after - before
                            gross = (-movement - fees) if order.side == Side.BUY else (movement + fees)
                            exec_type = "FILL" if record.status == IBStatus.FILLED else "PARTIAL_FILL"
                            reports.append(
                                self._report(
                                    order, len(reports) + 1, exec_type, cumulative=record.filled_qty,
                                    executed_at=execution.timestamp, last_quantity=execution.shares,
                                    last_price=execution.price_quote, fee=fees,
                                )
                            )
                            fills.append(
                                {
                                    "exec_id": reports[-1].exec_id,
                                    "native_exec_id": execution.exec_id,
                                    "quantity": execution.shares,
                                    "price_quote": execution.price_quote,
                                    "quote_unit": execution.quote_currency,
                                    "price_settlement": execution.price_settlement,
                                    "gross_settlement": gross,
                                    "commission": execution.commission,
                                    "stamp_duty": execution.tax,
                                    "net_cash": movement,
                                    "settlement_currency": execution.settlement_currency,
                                }
                            )
                reconciliation = engine.reconcile_portfolio(correlation_id=f"recon-{order.client_order_id}")
                position = engine.portfolio.get_position(spec.con_id)
                zero = Decimal("0.00")
                return {
                    "reports": reports,
                    "fills": fills,
                    "totals": {
                        "gross_settlement": sum((f["gross_settlement"] for f in fills), zero),
                        "commission": sum((f["commission"] for f in fills), zero),
                        "stamp_duty": sum((f["stamp_duty"] for f in fills), zero),
                        "net_cash": sum((f["net_cash"] for f in fills), zero),
                    },
                    "cash": {
                        "currency": spec.settlement_currency,
                        "opening": opening_cash,
                        "closing": engine.portfolio.get_cash(spec.settlement_currency),
                        "broker_closing": engine.transport.broker_cash_snapshot()[spec.settlement_currency],
                    },
                    "position": {
                        "quantity": position.quantity if position else Decimal("0"),
                        "average_cost_settlement": position.avg_cost_settlement if position else None,
                    },
                    "order": {
                        "native_status": record.status.value,
                        "filled_quantity": record.filled_qty,
                        "average_fill_price_quote": record.avg_fill_price_quote if record.filled_qty > 0 else None,
                        "average_fill_price_settlement": (
                            record.avg_fill_price_settlement if record.filled_qty > 0 else None
                        ),
                        "limit_marketable": fill_price is not None,
                    },
                    "reconciliation": reconciliation.to_dict(),
                }
            finally:
                engine.shutdown()
        except PlatformError:
            raise
        except MarketDataError as exc:
            raise MissingMarketData(f"ib_engine rejected the quote: {exc}") from exc
        except Exception as exc:  # sibling raised or returned something malformed
            raise IntegrationFailure(
                f"ib_engine simulator failed: {type(exc).__name__}: {exc}", details={"project": self.project_dir}
            ) from exc
