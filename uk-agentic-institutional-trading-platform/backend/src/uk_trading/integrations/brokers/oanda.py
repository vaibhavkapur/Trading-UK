"""Project 5 - OANDA forex trading engine (offline v20 fixture transport).

Drives the sibling ``oanda_engine.OandaTradingEngine`` over its
``FixtureTransport``. OANDA instrument metadata (pip location, unit precision,
margin rate) and the practice account snapshot are OANDA-specific and are read
from the sibling's documented fixtures (``fixtures/instruments.json``,
``fixtures/account_snapshot.json``); the flagship quote is published into the
sibling as a v20 ``PRICE`` message. Signed-unit conversion, pre-trade risk,
fills, the transaction ledger, duplicate-transaction suppression and
``lastTransactionID`` catch-up reconciliation are all the sibling's.

``instrument.venue_ids["oanda"]`` must hold the v20 instrument name
``"BASE_QUOTE"`` (for example ``"GBP_USD"``). ``order.quantity`` is in units of
the BASE currency and prices are QUOTE per one BASE.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Awaitable, Callable, ClassVar, Optional, TypeVar

from oanda_engine.config import EngineConfig
from oanda_engine.engine import OandaTradingEngine
from oanda_engine.instruments import signed_units_to_side
from oanda_engine.models import OrderIntent, TransactionEvent
from oanda_engine.transport import FixtureTransport
from oanda_engine.types import EngineError, TimeInForce
from oanda_engine.types import OrderStatus as OandaStatus
from oanda_engine.types import OrderType as OandaOrderType

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    IntegrationTimeout,
    MissingMarketData,
    PlatformError,
    PolicyDenied,
    ReconciliationRequired,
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
from uk_trading.integrations.brokers.base import BrokerAdapter

SOURCE = "oanda-forex-trading-engine:oanda_engine.transport.FixtureTransport"
VENUE_KEY = "oanda"
T = TypeVar("T")

_ERRORS: dict[str, Callable[..., PlatformError]] = {
    "STALE_QUOTE": StaleData,
    "FUTURE_QUOTE_TIMESTAMP": StaleData,
    "MISSING_QUOTE": MissingMarketData,
    "QUOTE_NOT_TRADEABLE": MissingMarketData,
    "UNKNOWN_INSTRUMENT": CapabilityUnsupported,
    "INVALID_UNITS": ValidationFailure,
    "STREAM_RECONCILIATION_REQUIRED": ReconciliationRequired,
    "STREAM_NOT_CONNECTED": ReconciliationRequired,
    "STALE_HEARTBEAT": ReconciliationRequired,
    "POST_RECOVERY_FRESH_QUOTE_REQUIRED": ReconciliationRequired,
}


def _rfc3339(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f") + "000Z"


def fx_pair(instrument: Instrument) -> tuple[str, str]:
    """Return ``(base, quote)`` for an FX instrument from ``quote_unit`` or ``symbol``."""
    for text in (instrument.quote_unit, instrument.symbol):
        cleaned = text.replace("_", "/").upper()
        if "/" in cleaned:
            base, _, quote = cleaned.partition("/")
        elif len(cleaned) == 6 and cleaned.isalpha() and text is instrument.symbol:
            base, quote = cleaned[:3], cleaned[3:]
        else:
            continue
        if len(base) == 3 and len(quote) == 3 and base != quote:
            return base, quote
    raise ValidationFailure(
        f"cannot determine the currency pair of {instrument.instrument_id}; use symbol or quote_unit 'BASE/QUOTE'"
    )


class OandaBrokerAdapter(BrokerAdapter):
    project_number = 5
    project_dir = "oanda-forex-trading-engine"
    capability = "OandaBrokerAdapter"
    responsibility = "FX transactions and account state"
    required_proof = "FX fill and transaction reconciliation"
    broker_id = "oanda"
    operations = ["capabilities", "execute_paper_order", "order_status", "reconcile_transactions"]
    limitations = [
        "instrument metadata and the GBP 50,000 practice account come from the sibling fixtures "
        "(fixtures/instruments.json, fixtures/account_snapshot.json); only pairs in that catalogue are "
        "supported and fixture hashes are returned by reconcile_transactions",
        "sibling risk limits (configs/default_practice.json: 200,000 units per order, GBP 100,000 per "
        "instrument) are kept; breaches raise PolicyDenied with the sibling rejection code",
        "MARKET fill-or-kill only: the fixture transport fills every order at the touch, so LIMIT is "
        "rejected as unsupported and partial fill schedules are unsupported",
        "each call starts from a flat netting account; nothing carries over between calls",
        "spread-only pricing: commission is 0 in the fixture transport; financing is not charged intraday",
        "the sibling engine is asyncio based; calls run on a private event loop in a worker thread with "
        "CALL_TIMEOUT_SECONDS as the bound",
    ]

    CALL_TIMEOUT_SECONDS: ClassVar[float] = 20.0

    # -- capabilities ------------------------------------------------------

    def capabilities(self) -> BrokerCapabilities:
        config = self._config()
        names = sorted(i["name"] for i in self._instruments_payload()["instruments"])
        limits = config.risk_limits
        return BrokerCapabilities(
            broker_id=self.broker_id,
            account_alias=f"OANDA-PRACTICE-{config.account_id}",
            asset_classes=[AssetClass.FX],
            venues=["OANDA-OTC"],
            order_types=[OrderType.MARKET],
            supports_partial_fills=False,
            supports_streaming=True,
            constraints={
                "venue_id_key": "oanda = v20 instrument name BASE_QUOTE",
                "instruments": ",".join(names),
                "units": "signed units of the BASE currency: BUY > 0, SELL < 0; whole units only",
                "price": "QUOTE currency per one BASE unit",
                "account_mode": config.account_mode.value,
                "home_currency": config.home_currency,
                "max_order_units": str(limits.max_order_units),
                "max_instrument_notional_home": str(limits.max_instrument_notional_home),
                "max_margin_utilization_pct": str(limits.max_margin_utilization_pct),
                "time_in_force": TimeInForce.FOK.value,
                "fees": "spread only; commission 0",
            },
            unsupported=[
                "order_type:LIMIT (fixture transport fills at the touch regardless of price)",
                "partial fills",
                "asset_class:EQUITY", "asset_class:ETF", "asset_class:CFD", "asset_class:SPREAD_BET",
                "asset_class:GILT", "asset_class:OPTION", "asset_class:METAL_FORWARD",
                "live OANDA endpoints (blocked by the sibling configuration guard)",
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
        name, units = self._check_order(order, instrument, quote, fill_schedule)

        async def scenario() -> list[ExecutionReport]:
            engine, _ = await self._boot(name, quote, clock)
            result = await engine.submit_order(self._intent(order, name, units), now=clock)
            return self._reports(order, engine, result, clock)

        return self._call(scenario)

    def reconcile_transactions(
        self,
        order: Order,
        instrument: Instrument,
        quote: Quote,
        *,
        clock: datetime,
    ) -> dict[str, Any]:
        """Fill ``order`` broker-side during a stream outage and recover through the sibling.

        Steps (all sibling logic): bootstrap; disconnect the streams; the
        broker fills the order while the response is lost; a new order during
        the outage is blocked; ``reconcile_and_recover`` catches up from
        ``lastTransactionID`` and reconciles the ledger with the account
        snapshot; the fill is then re-delivered on the transaction stream and
        ignored as a duplicate; finally the order is retried with the same
        client id and recognised as already filled.

        Returns ``reports`` (normalised from the recovered fill), ``signed_units``,
        ``outage_attempt`` (sibling rejection code), ``reconciliation``
        (cursor before/after, fetched/applied/duplicate counts, balances,
        ``in_sync``), ``stream_replay`` (applied/duplicates), ``retry``
        (status, ``reconciled_existing``, transaction id), ``position_units``
        and fixture hashes.
        """
        name, units = self._check_order(order, instrument, quote, None)

        async def scenario() -> dict[str, Any]:
            engine, transport = await self._boot(name, quote, clock)
            intent = self._intent(order, name, units)
            engine.simulate_disconnect(stream_name="all", reason="ukt replay outage", now=clock,
                                       correlation_id=order.correlation_id)
            broker_side = await transport.create_order(intent, now=clock)
            blocked = await engine.submit_order(
                replace(intent, client_order_id=f"{order.client_order_id}-during-outage"),
                now=clock, reconcile_before_retry=False,
            )
            report = await engine.reconcile_and_recover(now=clock, correlation_id=f"recon-{order.client_order_id}")
            if not report.in_sync:
                raise ReconciliationRequired(
                    "oanda_engine ledger did not reconcile with the account snapshot",
                    details={"discrepancies": list(report.discrepancies)},
                )
            fill_raw = broker_side["orderFillTransaction"]
            transport.set_transaction_stream_chunks([fill_raw, fill_raw])
            replayed = await engine.consume_transaction_stream(now=clock, correlation_id=order.correlation_id)
            fresh = self._price(name, quote, clock)
            transport.publish_quote(fresh)
            engine.ingest_quote(fresh)
            retry = await engine.submit_order(intent, now=clock)
            net = sum((t.units for t in engine.ledger.open_trades if t.instrument == name), Decimal("0"))
            return {
                "reports": self._reports(order, engine, retry, clock),
                "instrument": name,
                "signed_units": units,
                "outage_attempt": {"status": blocked.status.value, "rejection_code": blocked.rejection_code},
                "reconciliation": {
                    "in_sync": report.in_sync,
                    "previous_transaction_id": report.previous_transaction_id,
                    "new_transaction_id": report.new_transaction_id,
                    "fetched_count": report.fetched_count,
                    "applied_count": report.applied_count,
                    "duplicate_count": report.duplicate_count,
                    "snapshot_balance": report.snapshot_balance,
                    "ledger_balance": report.ledger_balance,
                    "balance_diff": report.balance_diff,
                    "discrepancies": list(report.discrepancies),
                },
                "stream_replay": {"applied": replayed["applied"], "duplicates": replayed["duplicates"]},
                "retry": {"status": retry.status.value, "reconciled_existing": retry.reconciled_existing,
                          "transaction_id": retry.transaction_id},
                "position_units": net,
                "fixture_sha256": self._fixture_hashes(),
            }

        return self._call(scenario)

    def order_status(self, order: Order, reports: list[ExecutionReport]) -> dict[str, Any]:
        """Re-express ``reports`` as v20 ``ORDER_FILL`` transactions parsed by the sibling.

        Each fill is rebuilt as a signed-unit v20 payload and parsed with
        ``TransactionEvent.from_v20``; duplicates (same ``exec_id``) are
        counted once. Native status is the sibling ``OrderStatus``:
        ``PENDING``, ``FILLED`` or ``REJECTED``.
        """
        sign = Decimal("1") if order.side == Side.BUY else Decimal("-1")
        events: dict[str, TransactionEvent] = {}
        status = OandaStatus.PENDING
        for report in sorted(reports, key=lambda r: r.sequence):
            if report.client_order_id != order.client_order_id:
                raise ValidationFailure("execution report belongs to a different order")
            if report.exec_type == "NEW":
                continue
            if report.exec_type == "REJECTED":
                status = OandaStatus.REJECTED
            elif report.exec_type in ("PARTIAL_FILL", "FILL"):
                events.setdefault(
                    report.exec_id,
                    TransactionEvent.from_v20(
                        {
                            "id": str(1000 + report.sequence), "time": _rfc3339(report.executed_at),
                            "type": "ORDER_FILL", "instrument": order.instrument_id,
                            "units": str(sign * report.last_quantity), "price": str(report.last_price),
                            "clientExtensions": {"id": order.client_order_id},
                        }
                    ),
                )
            else:
                raise ValidationFailure(f"exec_type {report.exec_type!r} is not produced by the oanda adapter")
        filled = sum((abs(e.units) for e in events.values()), Decimal("0"))
        notional = sum((abs(e.units) * (e.price or Decimal("0")) for e in events.values()), Decimal("0"))
        if filled >= order.quantity and status is not OandaStatus.REJECTED:
            status = OandaStatus.FILLED
        return {
            "client_order_id": order.client_order_id,
            "native_status": status.value,
            "cumulative_quantity": filled,
            "average_price": (notional / filled) if filled > 0 else None,
            "signed_units": sign * filled if filled else Decimal("0"),
        }

    # -- self check --------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        stream_path = self.fixture_path("fixtures", "pricing_stream.ndjson")
        price = next(
            row for row in (json.loads(line) for line in stream_path.read_text(encoding="utf-8").splitlines() if line.strip())
            if row.get("type") == "PRICE" and row.get("instrument") == "GBP_USD"
        )
        clock = datetime.fromisoformat(price["time"][:26] + "+00:00")
        native = next(i for i in self._instruments_payload()["instruments"] if i["name"] == "GBP_USD")
        instrument = Instrument(
            instrument_id="FX-GBPUSD", symbol="GBP/USD", name=native["displayName"], asset_class=AssetClass.FX,
            venue_ids={VENUE_KEY: "GBP_USD"}, quote_unit="USD", settlement_currency="USD",
            tick_size=Decimal("0.00001"), lot_size=Decimal(native["minimumTradeSize"]),
            provenance=Provenance(source_id="oanda_engine:fixtures/instruments.json"),
        )
        quote = Quote(
            instrument_id=instrument.instrument_id, bid=Decimal(price["bids"][0]["price"]),
            ask=Decimal(price["asks"][0]["price"]), last=Decimal(price["asks"][0]["price"]), quote_unit="USD",
            source_time=clock, received_time=clock, as_of=clock,
            source_id="oanda_engine:fixtures/pricing_stream.ndjson", executable=True,
        )
        order = Order(
            order_id="ord-selfcheck-oanda", client_order_id="cl-selfcheck-oanda", proposal_id="prop-selfcheck",
            leg_id="leg-1", account_id="ACC-SELFCHECK", portfolio_id="PF-SELFCHECK", broker_id=self.broker_id,
            venue_id="OANDA-OTC", instrument_id=instrument.instrument_id, side=Side.SELL, quantity=Decimal("25000"),
            order_type=OrderType.MARKET, quote_unit="USD", settlement_currency="USD", created_at=clock,
            correlation_id="corr-selfcheck-oanda",
        )
        reports = self.execute_paper_order(order, instrument, quote, clock=clock)
        recon = self.reconcile_transactions(order, instrument, quote, clock=clock)
        if not recon["reconciliation"]["in_sync"] or recon["retry"]["status"] != "ALREADY_FILLED":
            raise IntegrationFailure("oanda_engine transaction reconciliation failed", details={"retry": recon["retry"]})
        return self.evidence(
            invoked=[
                "oanda_engine.engine.OandaTradingEngine.submit_order",
                "oanda_engine.engine.OandaTradingEngine.reconcile_and_recover",
                "oanda_engine.engine.OandaTradingEngine.consume_transaction_stream",
                "oanda_engine.transport.FixtureTransport.create_order",
            ],
            summary={
                "fixture_sha256": recon["fixture_sha256"],
                "fixture_clock": _rfc3339(clock),
                "order": "SELL 25000 GBP_USD MARKET",
                "exec_types": [r.exec_type for r in reports],
                "fill_price": str(reports[-1].last_price),
                "signed_units": str(recon["signed_units"]),
                "position_units": str(recon["position_units"]),
                "outage_rejection_code": recon["outage_attempt"]["rejection_code"],
                "reconciliation": {k: str(v) for k, v in recon["reconciliation"].items() if k != "discrepancies"},
                "stream_duplicates_ignored": recon["stream_replay"]["duplicates"],
                "retry_status": recon["retry"]["status"],
            },
        )

    # -- internals ---------------------------------------------------------

    def _config(self) -> EngineConfig:
        config = EngineConfig.load(self.fixture_path("configs", "default_practice.json"), env={})
        if config.transport != "fixture" or config.environment != "practice":
            raise IntegrationFailure("oanda_engine default config is not the offline fixture transport")
        return replace(
            config,
            fixtures_dir=self.fixture_path("fixtures"),
            risk_limits=replace(config.risk_limits, max_quote_age_seconds=int(self.settings.quote_max_age_seconds)),
        )

    def _instruments_payload(self) -> dict[str, Any]:
        return json.loads(self.fixture_path("fixtures", "instruments.json").read_text(encoding="utf-8"))

    def _fixture_hashes(self) -> dict[str, str]:
        return {
            name: file_sha256(self.fixture_path("fixtures", name))
            for name in ("instruments.json", "account_snapshot.json")
        }

    def _check_order(self, order: Order, instrument: Instrument, quote: Quote,
                     fill_schedule: Optional[list[Decimal]]) -> tuple[str, Decimal]:
        if order.broker_id != self.broker_id:
            raise ValidationFailure(f"order is routed to {order.broker_id!r}, not {self.broker_id!r}")
        if not (order.instrument_id == instrument.instrument_id == quote.instrument_id):
            raise ValidationFailure("order, instrument and quote refer to different instruments")
        if not (order.quote_unit == instrument.quote_unit == quote.quote_unit):
            raise ValidationFailure("order, instrument and quote disagree on the quote unit")
        if order.quantity <= 0:
            raise ValidationFailure("order quantity must be positive")
        if quote.quality == DataQuality.STALE:
            raise StaleData(f"quote for {quote.instrument_id} is flagged STALE")
        if quote.bid is None or quote.ask is None or quote.quality == DataQuality.MISSING or not quote.executable:
            raise MissingMarketData(f"no executable two-sided quote for {quote.instrument_id}")
        self.ensure_supported(instrument, order.order_type)
        name = instrument.venue_ids.get(VENUE_KEY)
        if not name:
            raise CapabilityUnsupported(
                f"{instrument.instrument_id} has no OANDA instrument name (venue_ids['{VENUE_KEY}'])",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        native = next((i for i in self._instruments_payload()["instruments"] if i["name"] == name), None)
        if native is None:
            raise CapabilityUnsupported(
                f"{name!r} is not in the oanda_engine instrument catalogue",
                details={"broker_id": self.broker_id, "instrument": name},
            )
        base, quoted = fx_pair(instrument)
        if name != f"{base}_{quoted}":
            raise ValidationFailure(
                f"pair direction mismatch: instrument is {base}/{quoted} but venue_ids['oanda'] is {name}",
                details={"instrument": name, "pair": f"{base}/{quoted}"},
            )
        if instrument.multiplier != 1:
            raise ValidationFailure("oanda units are base-currency units; instrument.multiplier must be 1")
        if self.validate_fill_schedule(order, fill_schedule) != [order.quantity]:
            raise CapabilityUnsupported(
                "oanda market orders are fill-or-kill; partial fill schedules are unsupported",
                details={"broker_id": self.broker_id},
            )
        units = order.quantity if order.side == Side.BUY else -order.quantity
        if signed_units_to_side(units).value.upper() != order.side.value:
            raise IntegrationFailure("oanda_engine signed-unit convention disagrees with the order side")
        return name, units

    @staticmethod
    def _intent(order: Order, name: str, units: Decimal) -> OrderIntent:
        return OrderIntent(
            instrument=name, units=units, order_type=OandaOrderType.MARKET, time_in_force=TimeInForce.FOK,
            correlation_id=order.correlation_id, client_order_id=order.client_order_id,
        )

    @staticmethod
    def _price(name: str, quote: Quote, stamp: datetime) -> dict[str, Any]:
        return {
            "type": "PRICE", "time": _rfc3339(stamp), "instrument": name, "status": "tradeable", "tradeable": True,
            "bids": [{"price": str(quote.bid), "liquidity": 10000000}],
            "asks": [{"price": str(quote.ask), "liquidity": 10000000}],
            "closeoutBid": str(quote.bid), "closeoutAsk": str(quote.ask),
        }

    async def _boot(self, name: str, quote: Quote, clock: datetime) -> tuple[OandaTradingEngine, FixtureTransport]:
        config = self._config()
        transport = FixtureTransport(config)
        # Only the flagship quote may price this run: drop the sibling's fixture streams.
        transport.set_pricing_stream_chunks([])
        transport.set_transaction_stream_chunks([])
        engine = OandaTradingEngine(config, transport=transport)
        await engine.bootstrap(now=clock, correlation_id="ukt-boot")
        raw = self._price(name, quote, quote.as_of)
        transport.publish_quote(raw)
        engine.ingest_quote(raw)
        return engine, transport

    def _reports(self, order: Order, engine: OandaTradingEngine, result: Any, clock: datetime) -> list[ExecutionReport]:
        if result.status is OandaStatus.REJECTED:
            code = result.rejection_code or "REJECTED"
            details = {"reason_code": code, "reason_codes": [code], "reasons": [result.rejection_reason or ""]}
            factory = _ERRORS.get(code, PolicyDenied)
            raise factory(f"oanda_engine rejected the order: {code}: {result.rejection_reason}", details=details)
        if result.status not in (OandaStatus.FILLED, OandaStatus.ALREADY_FILLED):
            raise IntegrationFailure(f"unexpected oanda_engine order status {result.status.value}")
        fill = engine.ledger.get_fill_by_client_order_id(order.client_order_id)
        if fill is None or fill.price is None:
            raise IntegrationFailure("oanda_engine ledger has no fill transaction for the order")
        if fill.commission != 0 and order.settlement_currency != engine.config.home_currency:
            raise IntegrationFailure("oanda_engine charged a home-currency commission on a foreign-settled order")
        return [
            self._report(order, 1, "NEW", cumulative=Decimal("0"), executed_at=clock),
            self._report(order, 2, "FILL", cumulative=abs(fill.units), executed_at=fill.time,
                         last_quantity=abs(fill.units), last_price=fill.price, fee=abs(fill.commission)),
        ]

    def _report(
        self, order: Order, sequence: int, exec_type: str, *, cumulative: Decimal, executed_at: datetime,
        last_quantity: Decimal = Decimal("0"), last_price: Optional[Decimal] = None,
        fee: Decimal = Decimal("0"),
    ) -> ExecutionReport:
        return ExecutionReport(
            exec_id=self.exec_id(order, sequence), order_id=order.order_id, client_order_id=order.client_order_id,
            broker_id=self.broker_id, venue_id=order.venue_id, sequence=sequence, exec_type=exec_type,
            last_quantity=last_quantity, last_price=last_price, cumulative_quantity=cumulative,
            leaves_quantity=order.quantity - cumulative, quote_unit=order.quote_unit, fee_amount=fee,
            fee_currency=order.settlement_currency, settlement_currency=order.settlement_currency,
            executed_at=executed_at, source=SOURCE,
        )

    def _call(self, scenario: Callable[[], Awaitable[T]]) -> T:
        """Run a sibling coroutine on a private loop in a worker thread, bounded by the call timeout."""

        def runner() -> T:
            loop = asyncio.new_event_loop()
            try:
                return loop.run_until_complete(asyncio.wait_for(scenario(), timeout=self.CALL_TIMEOUT_SECONDS))
            finally:
                loop.close()

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="ukt-oanda") as pool:
                return pool.submit(runner).result()
        except PlatformError:
            raise
        except asyncio.TimeoutError as exc:
            raise IntegrationTimeout(
                f"oanda_engine did not answer within {self.CALL_TIMEOUT_SECONDS}s", details={"project": self.project_dir}
            ) from exc
        except EngineError as exc:
            raise IntegrationFailure(f"oanda_engine error: {type(exc).__name__}: {exc}",
                                     details={"project": self.project_dir}) from exc
        except Exception as exc:
            raise IntegrationFailure(f"oanda_engine failed: {type(exc).__name__}: {exc}",
                                     details={"project": self.project_dir}) from exc
