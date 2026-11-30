"""Project 3 - IG algorithmic trading engine (offline CFD / spread-bet simulator).

Drives the sibling ``ig_engine`` stack exactly as its own demo wires it:
``InstrumentCatalogue`` + ``MockLightstreamerClient`` + ``RiskGuard`` +
``ExposureCalculator`` + ``MockIGBroker`` + ``ExecutionService``. Dealing
rules, margin factors and point values are IG-specific and are not part of the
flagship ``Instrument`` contract, so they are read from the sibling's
documented catalogue fixture (``fixtures/markets.json``); the flagship quote is
published into the sibling stream as a ``PriceTick``. Exposure, margin, risk
decisions and two-step deal confirmation are all the sibling's.

``instrument.venue_ids["ig"]`` must hold the IG EPIC (for example
``"IX.D.FTSE.CFD.IP"`` for the CFD or ``"IX.D.FTSE.DAILY.IP"`` for the spread
bet). ``order.quantity`` is the IG deal size: number of contracts for a CFD,
stake per point for a spread bet.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from typing import Any, Optional

from ig_engine.auth import MockAuthBackend, SessionTokenManager
from ig_engine.broker import MockIGBroker
from ig_engine.catalogue import InstrumentCatalogue
from ig_engine.config import EngineConfig, load_config
from ig_engine.errors import EngineError, InstrumentNotFoundError
from ig_engine.execution import ExecutionService
from ig_engine.exposure import ExposureCalculator
from ig_engine.replay import ManualClock
from ig_engine.risk import RiskGuard
from ig_engine.store import ExecutionStore
from ig_engine.streaming import MockLightstreamerClient
from ig_engine.types import (
    AccountState,
    DealConfirmation,
    DealStatus,
    Direction,
    OrderAction,
    OrderIntent,
    PriceTick,
    ProductType,
)
from ig_engine.types import Instrument as IGInstrument
from ig_engine.types import OrderType as IGOrderType

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingFX,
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
from uk_trading.integrations.brokers.base import BrokerAdapter

SOURCE = "ig-algorithmic-trading-engine:ig_engine.broker.MockIGBroker"
VENUE_KEY = "ig"

MARGIN_CODES = ("MARGIN_UTILIZATION_EXCEEDED", "INSUFFICIENT_AVAILABLE_MARGIN")
_PRODUCT_BY_ASSET_CLASS = {AssetClass.CFD: ProductType.CFD, AssetClass.SPREAD_BET: ProductType.SPREAD_BET}
_SIZING = {ProductType.CFD: "contracts", ProductType.SPREAD_BET: "stake_per_point"}


class _Stack:
    """One throw-away sibling engine stack."""

    def __init__(self, **parts: Any) -> None:
        self.__dict__.update(parts)


class IGBrokerAdapter(BrokerAdapter):
    project_number = 3
    project_dir = "ig-algorithmic-trading-engine"
    capability = "IGBrokerAdapter"
    responsibility = "CFD/spread-bet instrument and margin semantics"
    required_proof = "simulated derivatives exposure and a rejected margin breach"
    broker_id = "ig"
    operations = ["capabilities", "execute_paper_order", "order_status", "exposure", "check_margin"]
    limitations = [
        "dealing rules, margin factors and point values come from the sibling catalogue fixture "
        "fixtures/markets.json; only EPICs in that catalogue are supported and the fixture hash is "
        "returned with every exposure result",
        "risk caps come from the sibling configs/engine.example.json; the demo account "
        "(fixtures/account.json, GBP 50,000) is used unless account_equity is supplied",
        "flagship orders carry no stop level, so the sibling STOP_LOSS_REQUIRED rule is disabled and its "
        "stop-risk caps are not evaluated",
        "every order is an IG OPEN deal in a fresh account: SELL opens a short, nothing is netted or closed",
        "MARKET only: the sibling simulator fills LIMIT deals at market, so LIMIT is rejected as unsupported",
        "deals fill in full or are rejected; partial fill schedules are unsupported",
        "non-GBP EPICs need an explicit fx_rates_to_gbp argument; the sibling's static FX fixture is never used",
        "spread-only pricing: fee_amount is always 0; overnight funding is not modelled",
    ]

    # -- capabilities ------------------------------------------------------

    def capabilities(self) -> BrokerCapabilities:
        catalogue = self._catalogue()
        config = self._config()
        epics = sorted(i.epic for i in catalogue.list_all())
        products = sorted({i.product_type.value for i in catalogue.list_all()})
        return BrokerCapabilities(
            broker_id=self.broker_id,
            account_alias="IG-DEMO-" + self._account(None, config).account_id,
            asset_classes=[AssetClass.CFD, AssetClass.SPREAD_BET],
            venues=["IG-OTC"],
            order_types=[OrderType.MARKET],
            supports_partial_fills=False,
            supports_streaming=True,
            constraints={
                "venue_id_key": "ig = IG EPIC from the sibling catalogue",
                "epics": ",".join(epics),
                "product_types": ",".join(products),
                "sizing_cfd": "quantity = number of contracts; each contract is worth value_of_one_pip per point",
                "sizing_spread_bet": "quantity = stake in account currency per point",
                "margin": "notional x margin_factor% (per EPIC) must fit available funds and "
                          f"{config.risk.max_margin_utilization_pct}% of equity",
                "max_single_order_notional_gbp": str(config.risk.max_single_order_notional_gbp),
                "fees": "spread only; no commission, no stamp duty",
            },
            unsupported=[
                "order_type:LIMIT (sibling simulator ignores the limit level)",
                "partial fills",
                "closing/netting existing deals",
                "guaranteed stops and attached stop/limit levels",
                "asset_class:EQUITY", "asset_class:ETF", "asset_class:FX (spot)", "asset_class:GILT",
                "asset_class:OPTION", "asset_class:METAL_FORWARD",
                "live IG endpoints (blocked by the sibling DemoAllowlist)",
            ],
        )

    # -- derivative specific operations ------------------------------------

    def exposure(
        self,
        instrument: Instrument,
        quote: Quote,
        *,
        side: Side,
        size: Decimal,
        clock: datetime,
        fx_rates_to_gbp: Optional[dict[str, Decimal]] = None,
    ) -> dict[str, Any]:
        """Instrument-specific exposure and margin requirement from the sibling ``ExposureCalculator``.

        ``size`` is contracts for a CFD and stake per point for a spread bet;
        the result states which (``sizing``), the value of one point for the
        whole deal, the entry price (offer for BUY, bid for SELL, in the
        flagship quote unit) and notional/margin in the account currency.
        Nothing is submitted.
        """
        self._check_quote(instrument, quote)
        self._check_size(size)
        stack = self._stack(instrument, quote, clock, None, fx_rates_to_gbp)
        try:
            return self._exposure(stack, Direction(side.value), size)
        except PlatformError:
            raise
        except Exception as exc:
            raise self._failure(exc) from exc
        finally:
            stack.store.close()

    def check_margin(
        self,
        order: Order,
        instrument: Instrument,
        quote: Quote,
        *,
        clock: datetime,
        account_equity: Optional[Decimal] = None,
        fx_rates_to_gbp: Optional[dict[str, Decimal]] = None,
    ) -> dict[str, Any]:
        """Run the sibling ``RiskGuard`` for ``order`` without submitting it.

        Returns the exposure dictionary plus ``approved=True`` and the account
        funds used. A margin breach (``MARGIN_UTILIZATION_EXCEEDED`` or
        ``INSUFFICIENT_AVAILABLE_MARGIN``) raises ``PolicyDenied`` with
        ``details["reason_code"]``, ``details["reason_codes"]`` and the
        required/available margin. ``account_equity`` overrides the sibling
        demo account balance (GBP).
        """
        self._check_order(order, instrument, quote)
        stack = self._stack(instrument, quote, clock, account_equity, fx_rates_to_gbp)
        try:
            account = stack.broker.get_account()
            decision = stack.guard.evaluate(self._intent(order, stack.epic), account, [], stack.clock.now())
            exposure = self._exposure(stack, Direction(order.side.value), order.quantity)
            funds = {"account_equity": account.equity, "account_available": account.available}
            if not decision.approved:
                self._raise_for_rejection(decision.reasons, {**exposure, **funds})
            return {**exposure, **funds, "approved": True}
        except PlatformError:
            raise
        except Exception as exc:
            raise self._failure(exc) from exc
        finally:
            stack.store.close()

    # -- port --------------------------------------------------------------

    def execute_paper_order(
        self,
        order: Order,
        instrument: Instrument,
        quote: Quote,
        *,
        clock: datetime,
        fill_schedule: Optional[list[Decimal]] = None,
        account_equity: Optional[Decimal] = None,
        fx_rates_to_gbp: Optional[dict[str, Decimal]] = None,
    ) -> list[ExecutionReport]:
        """See ``BrokerAdapter``. Pre-trade rejections by the sibling ``RiskGuard`` raise typed
        errors (``PolicyDenied`` for margin/exposure caps); a rejected broker confirmation is
        returned as a single ``REJECTED`` report."""
        self._check_order(order, instrument, quote)
        if self.validate_fill_schedule(order, fill_schedule) != [order.quantity]:
            raise CapabilityUnsupported(
                "ig deals fill in full or are rejected; partial fill schedules are unsupported",
                details={"broker_id": self.broker_id},
            )
        stack = self._stack(instrument, quote, clock, account_equity, fx_rates_to_gbp)
        try:
            result = stack.service.submit_intent(self._intent(order, stack.epic))
            if not result.risk_decision.approved:
                exposure = self._exposure(stack, Direction(order.side.value), order.quantity)
                self._raise_for_rejection(result.risk_decision.reasons, exposure)
            confirmation = result.confirmation
            if confirmation is None:
                raise IntegrationFailure("ig_engine returned no deal confirmation", details={"error": result.error})
            if confirmation.deal_status is DealStatus.REJECTED or confirmation.level is None:
                return [self._report(order, 1, "REJECTED", cumulative=Decimal("0"),
                                     executed_at=confirmation.confirmed_at_utc, reject_reason=confirmation.reason)]
            return [
                self._report(order, 1, "NEW", cumulative=Decimal("0"), executed_at=stack.clock.now()),
                self._report(
                    order, 2, "FILL", cumulative=confirmation.size, executed_at=confirmation.confirmed_at_utc,
                    last_quantity=confirmation.size, last_price=confirmation.level / stack.scale,
                ),
            ]
        except PlatformError:
            raise
        except Exception as exc:
            raise self._failure(exc) from exc
        finally:
            stack.store.close()

    def order_status(self, order: Order, reports: list[ExecutionReport]) -> dict[str, Any]:
        """Persist the deal outcome in a sibling ``ExecutionStore`` and read it back.

        Native status is the sibling ``DealStatus`` (``ACCEPTED`` / ``REJECTED``)
        or ``UNCONFIRMED`` when no confirmation report was supplied.
        """
        outcome: Optional[ExecutionReport] = None
        for report in sorted(reports, key=lambda r: r.sequence):
            if report.client_order_id != order.client_order_id:
                raise ValidationFailure("execution report belongs to a different order")
            if report.exec_type in ("FILL", "REJECTED"):
                outcome = outcome or report
            elif report.exec_type != "NEW":
                raise ValidationFailure(f"exec_type {report.exec_type!r} is not produced by the ig adapter")
        if outcome is None:
            return {"client_order_id": order.client_order_id, "native_status": "UNCONFIRMED",
                    "cumulative_quantity": Decimal("0"), "average_price": None}
        accepted = outcome.exec_type == "FILL"
        store = ExecutionStore(":memory:")
        try:
            store.record_confirmation(
                DealConfirmation(
                    deal_reference=order.client_order_id[:30], deal_id="DIAAAA00000001" if accepted else None,
                    epic=order.instrument_id, direction=Direction(order.side.value),
                    deal_status=DealStatus.ACCEPTED if accepted else DealStatus.REJECTED,
                    status="OPEN" if accepted else "REJECTED",
                    reason="SUCCESS" if accepted else (outcome.reject_reason or "REJECTED"),
                    size=outcome.last_quantity if accepted else order.quantity,
                    level=outcome.last_price, stop_level=None, limit_level=None, profit=None,
                    profit_currency=None, affected_deals=[], confirmed_at_utc=outcome.executed_at,
                ),
                order.correlation_id,
            )
            stored = store.get_confirmation(order.client_order_id[:30])
        finally:
            store.close()
        if stored is None:
            raise IntegrationFailure("ig_engine store lost the deal confirmation")
        return {
            "client_order_id": order.client_order_id,
            "native_status": stored.deal_status.value,
            "cumulative_quantity": stored.size if accepted else Decimal("0"),
            "average_price": stored.level if accepted else None,
            "native_reason": stored.reason,
        }

    # -- self check --------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        catalogue = self._catalogue()
        summary: dict[str, Any] = {"catalogue_sha256": file_sha256(self.fixture_path("fixtures", "markets.json"))}
        breach: dict[str, Any] = {}
        for label, epic, asset_class, size in (
            ("cfd", "IX.D.FTSE.CFD.IP", AssetClass.CFD, "2"),
            ("spread_bet", "IX.D.FTSE.DAILY.IP", AssetClass.SPREAD_BET, "2"),
        ):
            native = catalogue.get(epic)
            clock = native.snapshot.update_time_utc
            instrument = Instrument(
                instrument_id=f"IG-{label.upper()}-FTSE", symbol="FTSE100", name=native.instrument_name,
                asset_class=asset_class, venue_ids={VENUE_KEY: epic}, quote_unit="GBP", settlement_currency="GBP",
                tick_size=Decimal("0.1"), lot_size=native.dealing_rules.size_increment,
                multiplier=native.value_of_one_pip, provenance=Provenance(source_id="ig_engine:fixtures/markets.json"),
            )
            quote = Quote(
                instrument_id=instrument.instrument_id, bid=native.snapshot.bid, ask=native.snapshot.offer,
                last=native.snapshot.mid, quote_unit="GBP", source_time=clock, received_time=clock, as_of=clock,
                source_id="ig_engine:fixtures/markets.json", executable=True,
            )
            order = Order(
                order_id=f"ord-selfcheck-ig-{label}", client_order_id=f"cl-selfcheck-ig-{label}",
                proposal_id="prop-selfcheck", leg_id="leg-1", account_id="ACC-SELFCHECK",
                portfolio_id="PF-SELFCHECK", broker_id=self.broker_id, venue_id="IG-OTC",
                instrument_id=instrument.instrument_id, side=Side.BUY, quantity=Decimal(size),
                order_type=OrderType.MARKET, quote_unit="GBP", settlement_currency="GBP",
                created_at=clock, correlation_id="corr-selfcheck-ig",
            )
            exposure = self.exposure(instrument, quote, side=Side.BUY, size=order.quantity, clock=clock)
            reports = self.execute_paper_order(order, instrument, quote, clock=clock)
            summary[label] = {
                "epic": epic,
                "sizing": exposure["sizing"],
                "value_per_point": str(exposure["value_per_point"]),
                "entry_price": str(exposure["reference_price"]),
                "notional_gbp": str(exposure["notional_account_ccy"]),
                "margin_gbp": str(exposure["required_margin_account_ccy"]),
                "exec_types": [r.exec_type for r in reports],
            }
            if label == "cfd":
                try:
                    self.check_margin(order, instrument, quote, clock=clock, account_equity=Decimal("10000"))
                except PolicyDenied as exc:
                    breach = {"reason_code": exc.details["reason_code"], "reason_codes": exc.details["reason_codes"],
                              "account_equity": "10000"}
        if breach.get("reason_code") not in MARGIN_CODES:
            raise IntegrationFailure("ig_engine did not reject the margin breach", details=breach)
        summary["margin_breach"] = breach
        return self.evidence(
            invoked=[
                "ig_engine.exposure.ExposureCalculator.calculate_exposure",
                "ig_engine.risk.RiskGuard.evaluate",
                "ig_engine.execution.ExecutionService.submit_intent",
                "ig_engine.broker.MockIGBroker.open_position",
            ],
            summary=summary,
        )

    # -- internals ---------------------------------------------------------

    def _config(self) -> EngineConfig:
        config = load_config(self.fixture_path("configs", "engine.example.json"))
        return replace(
            config,
            streaming=replace(config.streaming, max_quote_age_seconds=int(self.settings.quote_max_age_seconds)),
            risk=replace(config.risk, require_stop_loss=False),
        )

    def _catalogue(self) -> InstrumentCatalogue:
        return InstrumentCatalogue.from_fixture(self.fixture_path("fixtures", "markets.json"))

    def _account(self, equity: Optional[Decimal], config: EngineConfig) -> AccountState:
        account = MockIGBroker.load_account_fixture(self.fixture_path("fixtures", "account.json"))
        if account.currency != config.account_currency:
            raise IntegrationFailure("ig_engine account and config currencies differ")
        if equity is None:
            return account
        if not isinstance(equity, Decimal) or equity <= 0:
            raise ValidationFailure("account_equity must be a positive decimal")
        zero = Decimal("0.00")
        return replace(account, balance=equity, deposit=zero, profit_loss=zero, available=equity, equity=equity)

    def _native(self, instrument: Instrument, catalogue: InstrumentCatalogue) -> IGInstrument:
        product = _PRODUCT_BY_ASSET_CLASS.get(instrument.asset_class)
        epic = instrument.venue_ids.get(VENUE_KEY)
        if product is None or not epic:
            raise CapabilityUnsupported(
                f"ig cannot trade {instrument.instrument_id}: needs a CFD or SPREAD_BET instrument with "
                f"venue_ids['{VENUE_KEY}'] set to an IG EPIC",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        try:
            native = catalogue.get(epic)
        except InstrumentNotFoundError as exc:
            raise CapabilityUnsupported(
                f"EPIC {epic!r} is not in the ig_engine catalogue", details={"broker_id": self.broker_id, "epic": epic}
            ) from exc
        if native.product_type is not product:
            raise ValidationFailure(
                f"{instrument.instrument_id} is {instrument.asset_class.value} but EPIC {epic} is {native.product_type.value}",
                details={"epic": epic},
            )
        if instrument.multiplier != native.value_of_one_pip:
            raise ValidationFailure(
                f"instrument multiplier {instrument.multiplier} does not match IG value of one point "
                f"{native.value_of_one_pip} for {epic}",
                details={"epic": epic},
            )
        return native

    def _stack(
        self, instrument: Instrument, quote: Quote, clock: datetime,
        account_equity: Optional[Decimal], fx_rates_to_gbp: Optional[dict[str, Decimal]],
    ) -> _Stack:
        try:
            config = self._config()
            catalogue = self._catalogue()
            native = self._native(instrument, catalogue)
            rates: dict[str, Decimal] = {config.account_currency: Decimal("1")}
            if native.currency_code != config.account_currency:
                rate = (fx_rates_to_gbp or {}).get(native.currency_code)
                if rate is None:
                    raise MissingFX(
                        f"no {native.currency_code}->{config.account_currency} rate supplied for {native.epic}",
                        details={"currency": native.currency_code},
                    )
                rates[native.currency_code] = rate
            account = replace(self._account(account_equity, config), updated_at_utc=clock)
            manual = ManualClock(clock)
            allowlist = config.allowlist()
            session = SessionTokenManager(
                base_url=config.base_url, allowlist=allowlist, session_config=config.session,
                backend=MockAuthBackend(account_id=account.account_id, lightstreamer_endpoint=config.stream_url),
                clock=manual.now,
            )
            session.login()
            stream = MockLightstreamerClient(
                stream_url=config.stream_url, allowlist=allowlist, config=config.streaming,
                session_manager=session, clock=manual.now,
            )
            stream.connect()
            stream.subscribe_account(account.account_id)
            stream.subscribe_trade_confirms(account.account_id)
            stream.subscribe_market(native.epic)
            calc = ExposureCalculator(fx_rates_to_account=rates, account_currency=config.account_currency)
            broker = MockIGBroker(catalogue=catalogue, exposure_calc=calc, account=account,
                                  session_manager=session, stream_client=stream, clock=manual.now)
            guard = RiskGuard(risk_config=config.risk, catalogue=catalogue, stream_client=stream, exposure_calc=calc)
            store = ExecutionStore(":memory:")
            service = ExecutionService(config=config, catalogue=catalogue, stream_client=stream, broker=broker,
                                       exposure_calc=calc, risk_guard=guard, store=store, clock=manual.now)
            scale = native.scaling_factor
            stream.publish_price_tick(
                PriceTick(epic=native.epic, bid=quote.bid * scale, offer=quote.ask * scale,
                          market_status=native.market_status, timestamp_utc=quote.as_of, seq=1)
            )
            return _Stack(config=config, catalogue=catalogue, epic=native.epic, scale=scale, clock=manual,
                          stream=stream, calc=calc, broker=broker, guard=guard, store=store, service=service)
        except PlatformError:
            raise
        except Exception as exc:
            raise self._failure(exc) from exc

    def _exposure(self, stack: _Stack, direction: Direction, size: Decimal) -> dict[str, Any]:
        native: IGInstrument = stack.catalogue.get(stack.epic)
        entry = native.entry_price(direction)
        breakdown = stack.calc.calculate_exposure(native, direction, size, entry)
        return {
            "epic": native.epic,
            "product_type": native.product_type.value,
            "sizing": _SIZING[native.product_type],
            "size": size,
            "direction": direction.value,
            "value_of_one_point_per_unit": native.value_of_one_pip,
            "value_per_point": size * native.value_of_one_pip,
            "point_currency": native.currency_code,
            "reference_price": entry / stack.scale,
            "notional_quote_ccy": breakdown.notional_quote_ccy,
            "notional_account_ccy": breakdown.notional_account_ccy,
            "required_margin_account_ccy": breakdown.required_margin_account_ccy,
            "margin_factor": native.margin_factor,
            "margin_factor_unit": native.margin_factor_unit.value,
            "account_currency": breakdown.account_currency,
            "fx_rate_to_account": breakdown.fx_rate_to_account,
            "catalogue_sha256": file_sha256(self.fixture_path("fixtures", "markets.json")),
        }

    @staticmethod
    def _intent(order: Order, epic: str) -> OrderIntent:
        return OrderIntent(
            intent_id=order.client_order_id, correlation_id=order.correlation_id, action=OrderAction.OPEN,
            epic=epic, direction=Direction(order.side.value), size=order.quantity,
            order_type=IGOrderType.MARKET, created_at_utc=order.created_at,
        )

    @staticmethod
    def _check_size(size: Decimal) -> None:
        if not isinstance(size, Decimal) or size <= 0:
            raise ValidationFailure("size must be a positive decimal")

    def _check_quote(self, instrument: Instrument, quote: Quote) -> None:
        if quote.instrument_id != instrument.instrument_id:
            raise ValidationFailure("instrument and quote refer to different instruments")
        if quote.quote_unit != instrument.quote_unit:
            raise ValidationFailure("instrument and quote disagree on the quote unit")
        if quote.quality == DataQuality.STALE:
            raise StaleData(f"quote for {quote.instrument_id} is flagged STALE")
        if quote.bid is None or quote.ask is None or quote.quality == DataQuality.MISSING or not quote.executable:
            raise MissingMarketData(f"no executable two-sided quote for {quote.instrument_id}")

    def _check_order(self, order: Order, instrument: Instrument, quote: Quote) -> None:
        if order.broker_id != self.broker_id:
            raise ValidationFailure(f"order is routed to {order.broker_id!r}, not {self.broker_id!r}")
        if order.instrument_id != instrument.instrument_id or order.quote_unit != instrument.quote_unit:
            raise ValidationFailure("order and instrument disagree on instrument or quote unit")
        self._check_quote(instrument, quote)
        self._check_size(order.quantity)
        self.ensure_supported(instrument, order.order_type)

    @staticmethod
    def _raise_for_rejection(reasons: list[str], exposure: dict[str, Any]) -> None:
        codes = [reason.split(":", 1)[0] for reason in reasons]
        margin = [code for code in codes if code in MARGIN_CODES]
        details: dict[str, Any] = {
            "reason_code": (margin or codes or ["UNKNOWN"])[0],
            "reason_codes": codes,
            "reasons": list(reasons),
            "required_margin_account_ccy": str(exposure["required_margin_account_ccy"]),
            "notional_account_ccy": str(exposure["notional_account_ccy"]),
        }
        for key in ("account_equity", "account_available"):
            if key in exposure:
                details[key] = str(exposure[key])
        if any(code in ("STALE_QUOTE", "FUTURE_TIMESTAMP_QUOTE") for code in codes):
            raise StaleData("; ".join(reasons), details=details)
        if "NO_STREAM_QUOTE" in codes:
            raise MissingMarketData("; ".join(reasons), details=details)
        if not margin and any(code.startswith(("SIZE_", "INVALID_")) for code in codes):
            raise ValidationFailure("; ".join(reasons), details=details)
        raise PolicyDenied("ig_engine RiskGuard rejected the deal: " + "; ".join(codes), details=details)

    def _failure(self, exc: Exception) -> IntegrationFailure:
        kind = "ig_engine error" if isinstance(exc, EngineError) else "ig_engine failed"
        return IntegrationFailure(f"{kind}: {type(exc).__name__}: {exc}", details={"project": self.project_dir})

    def _report(
        self, order: Order, sequence: int, exec_type: str, *, cumulative: Decimal, executed_at: datetime,
        last_quantity: Decimal = Decimal("0"), last_price: Optional[Decimal] = None,
        reject_reason: Optional[str] = None,
    ) -> ExecutionReport:
        return ExecutionReport(
            exec_id=self.exec_id(order, sequence), order_id=order.order_id, client_order_id=order.client_order_id,
            broker_id=self.broker_id, venue_id=order.venue_id, sequence=sequence, exec_type=exec_type,
            last_quantity=last_quantity, last_price=last_price, cumulative_quantity=cumulative,
            leaves_quantity=Decimal("0") if exec_type == "REJECTED" else order.quantity - cumulative,
            quote_unit=order.quote_unit, fee_amount=Decimal("0"), fee_currency=order.settlement_currency,
            settlement_currency=order.settlement_currency, executed_at=executed_at,
            reject_reason=reject_reason, source=SOURCE,
        )


__all__: tuple[str, ...] = ("IGBrokerAdapter", "MARGIN_CODES", "VENUE_KEY")
