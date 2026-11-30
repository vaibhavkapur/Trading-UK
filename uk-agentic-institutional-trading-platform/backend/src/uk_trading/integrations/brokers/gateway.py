"""Project 6 - Unified UK broker gateway (offline fixture adapters).

Drives the sibling ``uk_broker_gateway.UnifiedBrokerGateway``: its capability
registry and fail-closed intent validation, pre-trade controls, idempotency
ledger and outbox, the five simulated broker adapters with their own fee
models, the canonical ``OrderState`` machine and the reconciliation worker.
The adapter translates a flagship ``Instrument``/``Quote``/``Order`` into the
sibling's ``Instrument``/quote template/``OrderIntent`` and normalises the
canonical order and fills into flagship ``ExecutionReport``s.

Broker-native identifiers are read from ``instrument.venue_ids`` under the
broker id (``ibkr``, ``trading212``, ``ig``, ``saxo``, ``oanda``) - the same
keys the five broker adapters use. A broker without a mapping, or a product
the broker does not offer, is rejected explicitly; nothing is ever rerouted.
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any, ClassVar, Optional

from uk_broker_gateway.application.gateway import OrderSubmissionResponse, UnifiedBrokerGateway
from uk_broker_gateway.clock import ManualClock
from uk_broker_gateway.config import GatewayConfig, RiskLimitsConfig, load_config
from uk_broker_gateway.domain.capabilities import BrokerCapability, CapabilityRegistry
from uk_broker_gateway.domain.exceptions import (
    AmbiguousOrderError,
    CapabilityNotSupportedError,
    ExplicitRoutingRequiredError,
    GatewayError,
    IdempotencyConflictError,
    InstrumentNotFoundError,
    MarketDataStaleError,
    PreTradeRiskError,
)
from uk_broker_gateway.domain.models import AssetClass as GwAssetClass
from uk_broker_gateway.domain.models import (
    BrokerId,
    BrokerInstrumentRef,
    OrderIntent,
    OrderState,
    ProductClass,
    TimeInForce,
)
from uk_broker_gateway.domain.models import Instrument as GwInstrument
from uk_broker_gateway.domain.models import OrderSide as GwSide
from uk_broker_gateway.domain.models import OrderType as GwOrderType
from uk_broker_gateway.domain.money import CurrencyCode
from uk_broker_gateway.fixtures_loader import load_fixtures
from uk_broker_gateway.ports.broker import FaultType

from uk_trading.config import Settings
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    Conflict,
    IntegrationFailure,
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
    OrderStatus,
    OrderType,
    Provenance,
    Quote,
    Side,
)
from uk_trading.integrations.base import IntegrationAdapter

SOURCE = "unified-uk-broker-gateway:uk_broker_gateway.application.gateway.UnifiedBrokerGateway"

# flagship asset class -> (sibling product class, sibling asset class)
_PRODUCTS: dict[AssetClass, tuple[ProductClass, GwAssetClass]] = {
    AssetClass.EQUITY: (ProductClass.CASH_EQUITY, GwAssetClass.EQUITY),
    AssetClass.ETF: (ProductClass.CASH_EQUITY, GwAssetClass.ETF),
    AssetClass.FX: (ProductClass.FX, GwAssetClass.FX_SPOT),
    AssetClass.CFD: (ProductClass.CFD, GwAssetClass.CFD_INDEX),
}
_ASSET_CLASS_BACK: dict[GwAssetClass, AssetClass] = {
    GwAssetClass.EQUITY: AssetClass.EQUITY,
    GwAssetClass.ETF: AssetClass.ETF,
    GwAssetClass.FX_SPOT: AssetClass.FX,
    GwAssetClass.CFD_EQUITY: AssetClass.CFD,
    GwAssetClass.CFD_INDEX: AssetClass.CFD,
}
_VENUE_BY_PRODUCT = {ProductClass.CASH_EQUITY: "XLON", ProductClass.CFD: "OTC-CFD", ProductClass.FX: "OTC-FX"}

# sibling canonical OrderState -> flagship OrderStatus
_STATE_TO_STATUS: dict[OrderState, OrderStatus] = {
    OrderState.PENDING_VALIDATION: OrderStatus.PENDING_SUBMIT,
    OrderState.OUTBOX_PENDING: OrderStatus.PENDING_SUBMIT,
    OrderState.SUBMITTED: OrderStatus.SUBMITTED,
    OrderState.CANCEL_REQUESTED: OrderStatus.SUBMITTED,
    OrderState.PARTIALLY_FILLED: OrderStatus.PARTIALLY_FILLED,
    OrderState.FILLED: OrderStatus.FILLED,
    OrderState.CANCELLED: OrderStatus.CANCELLED,
    OrderState.EXPIRED: OrderStatus.CANCELLED,
    OrderState.REJECTED: OrderStatus.REJECTED,
    OrderState.UNKNOWN: OrderStatus.UNKNOWN,
}

# Broker-native status names (as emitted by sibling projects 1-5) that are not
# already canonical OrderState names. The sibling gateway defines the canonical
# vocabulary only, so these aliases are the adapter's explicit translation table.
NATIVE_STATUS_ALIASES: dict[str, dict[str, OrderState]] = {
    "ibkr": {
        "CREATED": OrderState.PENDING_VALIDATION, "PENDING_SUBMIT": OrderState.OUTBOX_PENDING,
        "PENDING_CANCEL": OrderState.CANCEL_REQUESTED, "SUBMIT_UNCERTAIN": OrderState.UNKNOWN,
        "RISK_REJECTED": OrderState.REJECTED, "FAILED_SUBMISSION": OrderState.REJECTED,
    },
    "trading212": {
        "LOCAL": OrderState.PENDING_VALIDATION, "NEW": OrderState.SUBMITTED,
        "PENDING_SUBMIT": OrderState.OUTBOX_PENDING, "AMBIGUOUS_OUTCOME": OrderState.UNKNOWN,
        "RECONCILED_NOT_FOUND": OrderState.UNKNOWN,
    },
    "ig": {
        "UNCONFIRMED": OrderState.UNKNOWN, "ACCEPTED": OrderState.FILLED, "OPEN": OrderState.FILLED,
    },
    "saxo": {
        "PRECHECKED": OrderState.OUTBOX_PENDING, "WORKING": OrderState.SUBMITTED,
        "AMBIGUOUS_PENDING_RECON": OrderState.UNKNOWN,
    },
    "oanda": {
        "PENDING": OrderState.SUBMITTED, "ALREADY_FILLED": OrderState.FILLED,
    },
}


def _exec_id(broker_id: str, client_order_id: str, sequence: int) -> str:
    """Same derivation as ``BrokerAdapter.exec_id`` so both paths dedupe on one id."""
    digest = hashlib.sha256(f"{broker_id}|{client_order_id}|{sequence}".encode()).hexdigest()
    return f"exec-{broker_id}-{digest[:16]}"


def _fx_quote_currency(instrument: Instrument) -> str:
    for text in (instrument.quote_unit, instrument.symbol):
        cleaned = text.replace("_", "/").upper()
        if "/" in cleaned:
            return cleaned.partition("/")[2]
    return instrument.quote_unit


class GatewaySession:
    """One sibling gateway instance (idempotency ledger, broker books) on a manual clock.

    Created by ``BrokerGateway.open_session``; pass it to ``submit`` to make
    several submissions share the sibling's idempotency ledger and to
    ``reconcile`` afterwards. ``submissions`` counts intents dispatched to a
    simulated broker, ``replays`` counts idempotent duplicates answered from
    the ledger.
    """

    def __init__(self, gateway: UnifiedBrokerGateway, clock: ManualClock) -> None:
        self.gateway = gateway
        self.clock = clock
        self.submissions = 0
        self.replays = 0

    def close(self) -> None:
        self.gateway.close()


class BrokerGateway(IntegrationAdapter):
    project_number = 6
    project_dir = "unified-uk-broker-gateway"
    capability = "BrokerGateway"
    responsibility = "Common broker execution and capability discovery"
    required_proof = "normalised status and explicit unsupported capabilities"
    operations = ["list_capabilities", "ensure_supported", "normalise_status", "open_session", "submit", "reconcile"]
    limitations = [
        "orders run through the sibling gateway's own five fixture broker adapters, not through sibling "
        "projects 1-5 (the sibling's engine bridge only probes whether those packages are importable)",
        "the sibling gateway has no SPREAD_BET, GILT, OPTION or METAL_FORWARD product class; those are "
        "rejected as unsupported; flagship CFD maps to the sibling CFD_INDEX asset class",
        "the sibling defines the canonical OrderState vocabulary only; broker-native status aliases are an "
        "explicit table in this adapter (NATIVE_STATUS_ALIASES) and unrecognised names normalise to UNKNOWN",
        "FX rates and broker paper accounts come from the sibling fixtures (fixtures/fx_rates.json, "
        "fixtures/accounts.json); sibling risk limits are configured from the PAPER_* constants "
        "(the sibling default caps an order at GBP 50,000)",
        "fills are all-or-nothing at the touch; the only partial fill is the sibling's 50% "
        "PARTIAL_FILL_ONLY fault, exposed as partial_fill=True",
        "the sibling IG and OANDA fixture brokers widen each side of the supplied quote by 2 / 1 bps of the "
        "spread width, so their fills are marginally outside the flagship touch and can be off-tick",
        "flagship instruments carry no margin rate, so sibling CFD/FX margin tracking stays at zero",
        "idempotency and reconciliation state live in a GatewaySession; without one every submit is isolated",
    ]

    PAPER_MAX_ORDER_NOTIONAL_GBP: ClassVar[Decimal] = Decimal("5000000.00")
    PAPER_MAX_ORDER_QUANTITY: ClassVar[Decimal] = Decimal("1000000")

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self._registry = CapabilityRegistry()

    # -- capability discovery ---------------------------------------------

    def list_capabilities(self) -> list[BrokerCapabilities]:
        """Capabilities of all five brokers from the sibling ``CapabilityRegistry`` (sorted by broker id)."""
        config = self._config()
        return [self._capabilities(cap, config) for cap in self._registry.list_all()]

    def ensure_supported(self, broker_id: str, instrument: Instrument, order_type: OrderType) -> None:
        """Raise ``CapabilityUnsupported`` (with the sibling's violation list) unless ``broker_id`` can
        trade ``instrument`` with ``order_type``; uses the sibling's fail-closed ``validate_intent``."""
        broker = self._broker(broker_id)
        native = self._instrument(instrument)
        cap = self._registry.get(broker)
        intent = OrderIntent(
            client_id="capability-probe", idempotency_key="capability-probe", target_broker=broker,
            canonical_symbol=native.canonical_symbol, side=GwSide.BUY, quantity=instrument.lot_size,
            order_type=GwOrderType(order_type.value), time_in_force=self._tif(cap, order_type),
            limit_price=instrument.tick_size if order_type == OrderType.LIMIT else None,
            expected_product_class=native.product_class,
        )
        try:
            self._registry.validate_intent(intent, native)
        except CapabilityNotSupportedError as exc:
            raise CapabilityUnsupported(
                exc.message, details={"broker_id": broker_id, "instrument_id": instrument.instrument_id,
                                      "violations": list(exc.details.get("violations", []))}
            ) from exc

    def normalise_status(self, broker_id: str, native_status: str) -> OrderStatus:
        """Map a broker-native status name onto the flagship ``OrderStatus`` via the sibling ``OrderState``.

        Canonical ``OrderState`` names are parsed by the sibling enum; other
        broker-native names go through ``NATIVE_STATUS_ALIASES``. A name that
        is neither normalises to ``UNKNOWN`` (reconcile before acting), never
        to a guessed state. An unknown broker raises ``CapabilityUnsupported``.
        """
        broker = self._broker(broker_id)
        if not isinstance(native_status, str) or not native_status.strip():
            raise ValidationFailure("native_status must be a non-empty string")
        name = native_status.strip().upper()
        state = NATIVE_STATUS_ALIASES[broker.value].get(name)
        if state is None:
            try:
                state = OrderState(name)
            except ValueError:
                state = OrderState.UNKNOWN
        return _STATE_TO_STATUS[state]

    # -- unified order path ------------------------------------------------

    def open_session(self, *, clock: datetime) -> GatewaySession:
        """Start a sibling gateway (in-memory store, fixture brokers) with its clock set to ``clock``."""
        try:
            manual = ManualClock(clock)
            config = self._config()
            fixtures = load_fixtures(config.fixtures_dir, manual)
            return GatewaySession(UnifiedBrokerGateway(config=config, fixtures=fixtures, clock=manual), manual)
        except PlatformError:
            raise
        except Exception as exc:
            raise self._failure(exc) from exc

    def submit(
        self,
        order: Order,
        instrument: Instrument,
        quote: Quote,
        *,
        clock: datetime,
        session: Optional[GatewaySession] = None,
        partial_fill: bool = False,
    ) -> list[ExecutionReport]:
        """Push ``order`` to ``order.broker_id`` through the sibling gateway and normalise the outcome.

        Reports: ``NEW`` then ``FILL`` (or ``PARTIAL_FILL`` with
        ``partial_fill=True``) when the simulated broker fills at the touch;
        only ``NEW`` when a limit order rests; a single ``REJECTED`` when the
        simulated broker refuses. With a ``session``, re-submitting the same
        order is answered from the sibling idempotency ledger (identical
        reports, no second broker dispatch); the same ``client_order_id`` with
        different terms raises ``Conflict``. Unsupported broker/product pairs
        raise ``CapabilityUnsupported`` before anything is dispatched.
        """
        broker = self._broker(order.broker_id)
        self._check_inputs(order, instrument, quote)
        native = self._instrument(instrument)
        own = session is None
        active = session or self.open_session(clock=clock)
        try:
            gateway = active.gateway
            age = int((active.clock.now_utc() - quote.as_of).total_seconds())
            gateway.fixtures.instruments[native.canonical_symbol] = native
            gateway.fixtures.quote_templates[native.canonical_symbol] = {
                "bid": str(quote.bid), "ask": str(quote.ask), "currency": native.quote_currency.value,
                "age_seconds": age, "entitled": True, "freshness": "REALTIME",
            }
            cap = self._registry.get(broker)
            intent = OrderIntent(
                client_id=order.account_id, idempotency_key=order.client_order_id, target_broker=broker,
                canonical_symbol=native.canonical_symbol, side=GwSide(order.side.value), quantity=order.quantity,
                order_type=GwOrderType(order.order_type.value), time_in_force=self._tif(cap, order.order_type),
                limit_price=order.limit_price if order.order_type == OrderType.LIMIT else None,
                expected_product_class=native.product_class, correlation_id=order.correlation_id,
            )
            if partial_fill:
                gateway.inject_fault(broker, FaultType.PARTIAL_FILL_ONLY)
            try:
                response = gateway.submit_order(intent)
            finally:
                if partial_fill:
                    gateway.clear_faults(broker)
            if response.replayed:
                active.replays += 1
            else:
                active.submissions += 1
            return self._reports(order, response)
        except PlatformError:
            raise
        except GatewayError as exc:
            raise self._translate(exc, order) from exc
        except Exception as exc:
            raise self._failure(exc) from exc
        finally:
            if own:
                active.close()

    def reconcile(self, session: GatewaySession, *, broker_id: Optional[str] = None) -> dict[str, Any]:
        """Run the sibling ``ReconciliationWorker`` over ``session`` (one broker or all five).

        Returns the sibling report without its random run id: ``status``
        (``MATCHED`` / ``DISCREPANCY``), ``brokers_checked``, unknown-order
        and fill counters, ``discrepancies`` and the session counters.
        """
        broker = self._broker(broker_id) if broker_id is not None else None
        try:
            report = session.gateway.reconcile(broker=broker, correlation_id="ukt-reconcile").to_dict()
        except GatewayError as exc:
            raise self._failure(exc) from exc
        report.pop("run_id", None)
        report["submissions"] = session.submissions
        report["replays"] = session.replays
        return report

    # -- self check --------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        config = self._config()
        clock = datetime.fromisoformat("2026-11-28T10:00:00+00:00")
        session = self.open_session(clock=clock)
        try:
            native = session.gateway.fixtures.instruments["SHEL.L"]
            template = session.gateway.fixtures.quote_templates["SHEL.L"]
            instrument = Instrument(
                instrument_id="GW-SHEL-XLON", symbol="SHEL", name=native.name, asset_class=AssetClass.EQUITY,
                venue_ids={"XLON": "SHEL.L", **{b.value: ref.native_id for b, ref in native.broker_refs.items()}},
                quote_unit=native.quote_currency.value, settlement_currency=native.settlement_currency.value,
                tick_size=native.tick_size, lot_size=native.lot_size,
                provenance=Provenance(source_id="uk_broker_gateway:fixtures/instruments.json"),
            )
            quote = Quote(
                instrument_id=instrument.instrument_id, bid=Decimal(str(template["bid"])),
                ask=Decimal(str(template["ask"])), last=Decimal(str(template["ask"])),
                quote_unit=instrument.quote_unit, source_time=clock, received_time=clock, as_of=clock,
                source_id="uk_broker_gateway:fixtures/quotes.json", executable=True,
            )
            outcomes: dict[str, Any] = {}
            for cap in self.list_capabilities():
                order = Order(
                    order_id=f"ord-selfcheck-gw-{cap.broker_id}", client_order_id=f"cl-selfcheck-gw-{cap.broker_id}",
                    proposal_id="prop-selfcheck", leg_id="leg-1", account_id="ACC-SELFCHECK",
                    portfolio_id="PF-SELFCHECK", broker_id=cap.broker_id, venue_id="XLON",
                    instrument_id=instrument.instrument_id, side=Side.BUY, quantity=Decimal("100"),
                    order_type=OrderType.LIMIT, limit_price=quote.ask, quote_unit=instrument.quote_unit,
                    settlement_currency=instrument.settlement_currency, created_at=clock,
                    correlation_id="corr-selfcheck-gw",
                )
                try:
                    first = self.submit(order, instrument, quote, clock=clock, session=session)
                    again = self.submit(order, instrument, quote, clock=clock, session=session)
                    outcomes[cap.broker_id] = {
                        "exec_types": [r.exec_type for r in first], "fee": str(first[-1].fee_amount),
                        "idempotent_replay_identical": first == again,
                    }
                except CapabilityUnsupported as exc:
                    outcomes[cap.broker_id] = {"unsupported": exc.details.get("violations", [exc.message])[:1]}
            report = self.reconcile(session)
        finally:
            session.close()
        if report["status"] != "MATCHED" or not all("unsupported" in outcomes[b] for b in ("ig", "oanda")):
            raise IntegrationFailure("unified gateway self check failed", details={"status": report["status"]})
        samples = {
            "ibkr:SUBMIT_UNCERTAIN": "ibkr", "trading212:NEW": "trading212", "ig:ACCEPTED": "ig",
            "saxo:WORKING": "saxo", "oanda:ALREADY_FILLED": "oanda", "saxo:PARTIALLY_FILLED": "saxo",
            "oanda:NOT_A_STATUS": "oanda",
        }
        return self.evidence(
            invoked=[
                "uk_broker_gateway.domain.capabilities.CapabilityRegistry.validate_intent",
                "uk_broker_gateway.application.gateway.UnifiedBrokerGateway.submit_order",
                "uk_broker_gateway.application.reconciliation.ReconciliationWorker.reconcile",
                "uk_broker_gateway.domain.models.OrderState",
            ],
            summary={
                "config_version": config.config_version,
                "fixture_sha256": {
                    name: file_sha256(self.fixture_path("fixtures", name))
                    for name in ("instruments.json", "quotes.json", "accounts.json", "fx_rates.json")
                },
                "fixture_clock": "2026-11-28T10:00:00Z",
                "brokers": [c.broker_id for c in self.list_capabilities()],
                "order": "BUY 100 SHEL.L LIMIT at the fixture ask, sent to each broker twice",
                "outcomes": outcomes,
                "normalised_status": {
                    key: self.normalise_status(broker, key.split(":", 1)[1]).value for key, broker in samples.items()
                },
                "reconciliation": {k: report[k] for k in ("status", "brokers_checked", "submissions", "replays",
                                                          "unknown_orders_remaining", "duplicate_fills_suppressed")},
            },
        )

    # -- internals ---------------------------------------------------------

    def _config(self) -> GatewayConfig:
        config = load_config(self.fixture_path("configs", "offline_gateway.json"))
        config = replace(
            config,
            sqlite_path=":memory:",
            risk_limits=RiskLimitsConfig(
                max_order_notional_gbp=self.PAPER_MAX_ORDER_NOTIONAL_GBP,
                max_order_quantity=self.PAPER_MAX_ORDER_QUANTITY,
                max_quote_age_seconds=int(self.settings.quote_max_age_seconds),
                price_collar_bps=config.risk_limits.price_collar_bps,
            ),
        )
        config.validate_safety()
        return config

    @staticmethod
    def _broker(broker_id: str) -> BrokerId:
        try:
            return BrokerId(broker_id)
        except ValueError as exc:
            raise CapabilityUnsupported(
                f"broker {broker_id!r} is not part of the unified gateway",
                details={"broker_id": broker_id, "known": sorted(b.value for b in BrokerId)},
            ) from exc

    @staticmethod
    def _tif(cap: BrokerCapability, order_type: OrderType) -> TimeInForce:
        if TimeInForce.DAY in cap.time_in_force:
            return TimeInForce.DAY
        return TimeInForce.FOK if order_type == OrderType.MARKET else TimeInForce.GTC

    def _capabilities(self, cap: BrokerCapability, config: GatewayConfig) -> BrokerCapabilities:
        supported = sorted({_ASSET_CLASS_BACK[a] for a in cap.asset_classes}, key=lambda a: a.value)
        flagship_types = [t for t in (OrderType.MARKET, OrderType.LIMIT) if GwOrderType(t.value) in cap.order_types]
        unsupported = [f"asset_class:{a.value}" for a in AssetClass if a not in supported and a != AssetClass.CASH]
        unsupported += [f"product_class:{p.value}" for p in ProductClass if p not in cap.product_classes]
        for flag, label in (
            (cap.supports_fractional_quantity, "fractional quantity"), (cap.supports_short_selling, "short selling"),
            (cap.supports_guaranteed_stop, "guaranteed stop"), (cap.supports_hedging, "hedging"),
        ):
            if not flag:
                unsupported.append(label)
        endpoint = config.brokers.get(cap.broker)
        return BrokerCapabilities(
            broker_id=cap.broker.value,
            account_alias=endpoint.account_id if endpoint else f"{cap.broker.value}-fixture",
            asset_classes=supported,
            venues=sorted({_VENUE_BY_PRODUCT[p] for p in cap.product_classes}),
            order_types=flagship_types,
            supports_partial_fills=True,
            supports_streaming=False,
            constraints={
                "venue_id_key": f"{cap.broker.value} = {cap.native_identifier_scheme}",
                "display_name": cap.display_name,
                "product_classes": ",".join(sorted(p.value for p in cap.product_classes)),
                "account_types": ",".join(sorted(a.value for a in cap.account_types)),
                "native_order_types": ",".join(sorted(o.value for o in cap.order_types)),
                "time_in_force": ",".join(sorted(t.value for t in cap.time_in_force)),
                "fee_model": cap.fee_model_summary,
                "settlement": cap.settlement_notes,
            },
            unsupported=unsupported,
        )

    def _instrument(self, instrument: Instrument) -> GwInstrument:
        mapping = _PRODUCTS.get(instrument.asset_class)
        if mapping is None:
            raise CapabilityUnsupported(
                f"the unified gateway has no product class for {instrument.asset_class.value}",
                details={"instrument_id": instrument.instrument_id, "asset_class": instrument.asset_class.value,
                         "violations": [f"no gateway product class for {instrument.asset_class.value}"]},
            )
        product, asset = mapping
        quote_code = _fx_quote_currency(instrument) if instrument.asset_class == AssetClass.FX else instrument.quote_unit
        try:
            quote_currency = CurrencyCode(quote_code)
            settlement = CurrencyCode(instrument.settlement_currency)
        except ValueError as exc:
            raise CapabilityUnsupported(
                f"the unified gateway does not model currency unit {exc}", details={"instrument_id": instrument.instrument_id}
            ) from exc
        refs = {
            broker: BrokerInstrumentRef(
                broker=broker, native_id=instrument.venue_ids[broker.value], native_symbol=instrument.symbol,
                exchange=_VENUE_BY_PRODUCT[product],
            )
            for broker in BrokerId if broker.value in instrument.venue_ids
        }
        return GwInstrument(
            canonical_symbol=instrument.instrument_id, name=instrument.name, product_class=product, asset_class=asset,
            quote_currency=quote_currency, settlement_currency=settlement, tick_size=instrument.tick_size,
            lot_size=instrument.lot_size, contract_multiplier=instrument.multiplier,
            isin=instrument.venue_ids.get("isin"), mic=_VENUE_BY_PRODUCT[product], margin_rate=None,
            uk_stamp_duty_applicable=instrument.asset_class == AssetClass.EQUITY, broker_refs=refs,
        )

    @staticmethod
    def _check_inputs(order: Order, instrument: Instrument, quote: Quote) -> None:
        if not (order.instrument_id == instrument.instrument_id == quote.instrument_id):
            raise ValidationFailure("order, instrument and quote refer to different instruments")
        if not (order.quote_unit == instrument.quote_unit == quote.quote_unit):
            raise ValidationFailure("order, instrument and quote disagree on the quote unit")
        if order.quantity <= 0:
            raise ValidationFailure("order quantity must be positive")
        if order.order_type == OrderType.LIMIT and (order.limit_price is None or order.limit_price <= 0):
            raise ValidationFailure("limit orders require a positive limit_price")
        if quote.quality == DataQuality.STALE:
            raise StaleData(f"quote for {quote.instrument_id} is flagged STALE")
        if quote.bid is None or quote.ask is None or quote.quality == DataQuality.MISSING or not quote.executable:
            raise MissingMarketData(f"no executable two-sided quote for {quote.instrument_id}")

    @staticmethod
    def _reports(order: Order, response: OrderSubmissionResponse) -> list[ExecutionReport]:
        canonical = response.order

        def report(sequence: int, exec_type: str, *, cumulative: Decimal, executed_at: datetime,
                   last_quantity: Decimal = Decimal("0"), last_price: Optional[Decimal] = None,
                   fee: Decimal = Decimal("0"), reject_reason: Optional[str] = None) -> ExecutionReport:
            return ExecutionReport(
                exec_id=_exec_id(order.broker_id, order.client_order_id, sequence), order_id=order.order_id,
                client_order_id=order.client_order_id, broker_id=order.broker_id, venue_id=order.venue_id,
                sequence=sequence, exec_type=exec_type, last_quantity=last_quantity, last_price=last_price,
                cumulative_quantity=cumulative,
                leaves_quantity=Decimal("0") if exec_type == "REJECTED" else order.quantity - cumulative,
                quote_unit=order.quote_unit, fee_amount=fee, fee_currency=order.settlement_currency,
                settlement_currency=order.settlement_currency, executed_at=executed_at,
                reject_reason=reject_reason, source=f"{SOURCE}[{canonical.broker.value}]",
            )

        if canonical.state is OrderState.UNKNOWN:
            raise ReconciliationRequired(
                f"gateway order {canonical.order_id} is UNKNOWN after an ambiguous transport fault",
                details={"broker_id": order.broker_id, "warnings": list(response.warnings)},
            )
        if canonical.state is OrderState.REJECTED:
            return [report(1, "REJECTED", cumulative=Decimal("0"), executed_at=canonical.updated_at_utc,
                           reject_reason=canonical.rejection_reason or "REJECTED")]
        reports = [report(1, "NEW", cumulative=Decimal("0"), executed_at=canonical.created_at_utc)]
        cumulative = Decimal("0")
        for fill in response.fills:
            cumulative += fill.quantity
            reports.append(
                report(
                    len(reports) + 1, "FILL" if cumulative >= order.quantity else "PARTIAL_FILL",
                    cumulative=cumulative, executed_at=fill.executed_at_utc, last_quantity=fill.quantity,
                    last_price=fill.price, fee=fill.total_fees,
                )
            )
        expected = {OrderState.SUBMITTED: 0, OrderState.PARTIALLY_FILLED: 1, OrderState.FILLED: 1}
        if expected.get(canonical.state) != len(response.fills):
            raise IntegrationFailure(
                f"gateway order state {canonical.state.value} does not match {len(response.fills)} fill(s)"
            )
        return reports

    @staticmethod
    def _translate(exc: GatewayError, order: Order) -> PlatformError:
        details = {"broker_id": order.broker_id, "gateway_error": type(exc).__name__, **dict(exc.details)}
        if isinstance(exc, (CapabilityNotSupportedError, ExplicitRoutingRequiredError, InstrumentNotFoundError)):
            return CapabilityUnsupported(exc.message, details=details)
        if isinstance(exc, MarketDataStaleError):
            return StaleData(exc.message, details=details)
        if isinstance(exc, IdempotencyConflictError):
            return Conflict(exc.message, details=details)
        if isinstance(exc, AmbiguousOrderError):
            return ReconciliationRequired(exc.message, details=details)
        if isinstance(exc, PreTradeRiskError):
            if "tick_size" in exc.message or "lot_size" in exc.message:
                return ValidationFailure(exc.message, details=details)
            code = "PRICE_COLLAR" if "collar" in exc.message else "PRE_TRADE_RISK_LIMIT"
            return PolicyDenied(exc.message, details={**details, "reason_code": code, "reason_codes": [code]})
        return IntegrationFailure(f"uk_broker_gateway error: {type(exc).__name__}: {exc.message}", details=details)

    def _failure(self, exc: Exception) -> IntegrationFailure:
        return IntegrationFailure(
            f"uk_broker_gateway failed: {type(exc).__name__}: {exc}", details={"project": self.project_dir}
        )
