"""Project 2 - Trading 212 trading engine (offline demo broker).

Drives the sibling ``t212_engine.service.Trading212EngineService`` in
``offline`` mode. The sibling's ``OfflineDemoBrokerTransport`` can only load
its account, instrument and quote state from a fixtures directory, so the
adapter serialises the flagship ``Instrument``/``Quote`` into a throw-away
directory in the Trading 212 v0 JSON schema (never inside the sibling tree)
and points a fresh service at it. Validation, capability matrix, staleness
guard, fill pricing, stamp duty, rate-limit handling, polling and three-way
cash reconciliation are all the sibling's.

``instrument.venue_ids["trading212"]`` must hold the Trading 212 ticker (for
example ``"AZNl_EQ"``); optional ``venue_ids["isin"]`` supplies the ISIN the
sibling uses to decide UK stamp duty.
"""

from __future__ import annotations

import json
import tempfile
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, Iterator, Optional

from t212_engine.capabilities import DEFAULT_CAPABILITIES
from t212_engine.config import EngineConfig, RiskLimits
from t212_engine.domain import BrokerOrder, HistoricalOrder
from t212_engine.errors import (
    BrokerAPIError,
    StaleDataError,
    T212EngineError,
    UnsupportedCapabilityError,
    ValidationError,
)
from t212_engine.rate_limit import DEFAULT_ENDPOINT_QUOTAS
from t212_engine.service import Trading212EngineService

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    IntegrationTimeout,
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

SOURCE = "trading-212-trading-engine:t212_engine.demo_broker.OfflineDemoBrokerTransport"
VENUE_KEY = "trading212"
PORTFOLIO_PATH = "/api/v0/equity/portfolio"


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class _FakeTime:
    """Deterministic epoch clock; the sibling's rate-limit sleeps advance it instead of blocking."""

    def __init__(self, start: datetime) -> None:
        self._start = start
        self.elapsed = 0.0

    def time(self) -> float:
        return self._start.timestamp() + self.elapsed

    def sleep(self, seconds: float) -> None:
        self.elapsed += float(seconds)

    def now_utc(self) -> datetime:
        return self._start + timedelta(seconds=self.elapsed)


class Trading212BrokerAdapter(BrokerAdapter):
    project_number = 2
    project_dir = "trading-212-trading-engine"
    capability = "Trading212BrokerAdapter"
    responsibility = "UK stocks and UCITS ETF execution"
    required_proof = "capability-aware paper order and polling reconciliation"
    broker_id = "trading212"
    operations = ["capabilities", "execute_paper_order", "order_status", "polling_reconciliation"]
    limitations = [
        "sibling simulator is fixture-directory driven: the adapter writes the flagship instrument, quote "
        "and a GBP paper account into a temporary Trading 212 v0 fixture directory per call",
        "MARKET orders fill in full at the quote's last price (sibling fill model); partial fill schedules "
        "are rejected as unsupported",
        "LIMIT orders rest as NEW in the sibling simulator and are never filled",
        "long-only: SELL needs held_quantity, which the adapter establishes with a sibling-simulated "
        "opening buy at the same quote in the same throw-away account",
        "sibling risk limits are configured from the PAPER_* constants (sibling defaults cap an order at "
        "GBP 5,000); the flagship policy gate is the authority on real limits",
        "prices pass through JSON floats inside the sibling simulator; values are exact for ordinary "
        "tick sizes but are not guaranteed beyond float precision",
        "stamp duty needs a GB ISIN: venue_ids['isin'] when present, otherwise a labelled synthetic "
        "placeholder (GB-prefixed for EQUITY, IE-prefixed for ETF)",
        "GBP account only; USD/EUR instruments would need the sibling's static FX fixture rates and are rejected",
    ]

    PAPER_CASH_GBP: ClassVar[Decimal] = Decimal("10000000.00")
    PAPER_MAX_ORDER_NOTIONAL_GBP: ClassVar[Decimal] = Decimal("5000000.00")
    PAPER_MAX_POSITION_NOTIONAL_GBP: ClassVar[Decimal] = Decimal("5000000.00")
    PAPER_MAX_OPEN_QUANTITY: ClassVar[Decimal] = Decimal("10000000")

    # -- capabilities ------------------------------------------------------

    def capabilities(self) -> BrokerCapabilities:
        matrix = DEFAULT_CAPABILITIES
        limit, period = DEFAULT_ENDPOINT_QUOTAS["portfolio.list"]
        create_limit, create_period = DEFAULT_ENDPOINT_QUOTAS["orders.create"]
        unsupported = [f"order_type:{name}" for name in matrix.unsupported_order_types]
        unsupported += [f"account_type:{name}" for name in matrix.unsupported_account_types]
        unsupported += [f"{name}: {text}" for name, text in sorted(matrix.unsupported_features.items())]
        unsupported += [
            "partial fills (simulator fills MARKET orders in full)",
            "asset_class:FX", "asset_class:CFD", "asset_class:SPREAD_BET", "asset_class:GILT",
            "asset_class:OPTION", "asset_class:METAL_FORWARD",
        ]
        return BrokerCapabilities(
            broker_id=self.broker_id,
            account_alias="T212-INVEST-DEMO-PAPER",
            asset_classes=[AssetClass.EQUITY, AssetClass.ETF],
            venues=["XLON"],
            order_types=[OrderType.MARKET, OrderType.LIMIT],
            supports_partial_fills=False,
            supports_streaming=False,
            constraints={
                "venue_id_key": "trading212 = Trading 212 ticker (e.g. AZNl_EQ); optional isin = ISIN",
                "api_version": matrix.api_version,
                "account_types": ",".join(matrix.supported_account_types),
                "native_order_types": ",".join(matrix.supported_order_types),
                "equity": "STOCK: 0.5% stamp duty on buys of GB-ISIN shares, charged as an order tax in GBP",
                "etf": "ETF: no stamp duty; same order path as shares",
                "fractional": "fractional quantities only when instrument.lot_size < 1",
                "short_selling": "long-only; sells limited to held quantity",
                "limit_orders": "accepted and rested as NEW; never filled by the offline simulator",
                "market_data": "no streaming feed; quotes are polled/fixture based",
                "rate_limit_portfolio": f"{limit} request per {period}s (x-ratelimit-* headers honoured)",
                "rate_limit_order_create": f"{create_limit} requests per {create_period}s",
            },
            unsupported=unsupported,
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
        held_quantity: Optional[Decimal] = None,
    ) -> list[ExecutionReport]:
        """See ``BrokerAdapter``. ``held_quantity`` is required for SELL orders (long-only broker)."""
        return self._run(order, instrument, quote, clock, fill_schedule, held_quantity, rate_limited_polls=None)["reports"]

    def polling_reconciliation(
        self,
        order: Order,
        instrument: Instrument,
        quote: Quote,
        *,
        clock: datetime,
        rate_limited_polls: int = 0,
        held_quantity: Optional[Decimal] = None,
    ) -> dict[str, Any]:
        """Execute ``order`` then poll and reconcile the account through the sibling.

        ``rate_limited_polls`` injects that many HTTP 429 responses on the
        sibling's portfolio endpoint before the poll; the sibling's
        ``RateLimitController`` waits (on a fake clock) and retries. More 429s
        than the sibling retry cap raises ``IntegrationTimeout``. Returns
        ``reports``, ``poll`` (resources polled, positions, active orders,
        cash), ``rate_limit`` (waits, simulated sleep seconds, bucket state)
        and ``reconciliation`` (the sibling's three-way cash report).
        """
        if rate_limited_polls < 0:
            raise ValidationFailure("rate_limited_polls must be non-negative")
        result = self._run(order, instrument, quote, clock, None, held_quantity, rate_limited_polls=rate_limited_polls)
        return result

    def order_status(self, order: Order, reports: list[ExecutionReport]) -> dict[str, Any]:
        """Rebuild the Trading 212 v0 order payload from ``reports`` and parse it with the sibling model.

        Native statuses are the sibling's ``NEW`` / ``FILLED`` / ``CANCELLED`` /
        ``REJECTED``; ``LOCAL`` means no broker acknowledgement was supplied.
        """
        seen: dict[str, ExecutionReport] = {}
        for report in sorted(reports, key=lambda r: r.sequence):
            if report.client_order_id != order.client_order_id:
                raise ValidationFailure("execution report belongs to a different order")
            seen.setdefault(report.exec_id, report)
        ordered = list(seen.values())
        if not ordered:
            return {"client_order_id": order.client_order_id, "native_status": "LOCAL",
                    "cumulative_quantity": Decimal("0"), "average_price": None}
        native = {"NEW": "NEW", "PARTIAL_FILL": "NEW", "FILL": "FILLED", "CANCELLED": "CANCELLED", "REJECTED": "REJECTED"}
        last = ordered[-1]
        if last.exec_type not in native:
            raise ValidationFailure(f"unknown exec_type {last.exec_type!r}")
        sign = Decimal("1") if order.side == Side.BUY else Decimal("-1")
        fills = [r for r in ordered if r.exec_type in ("PARTIAL_FILL", "FILL")]
        filled = sum((r.last_quantity for r in fills), Decimal("0"))
        parsed = BrokerOrder.from_api(
            {
                "id": 1, "ticker": order.instrument_id, "type": order.order_type.value,
                "status": native[last.exec_type], "quantity": str(sign * order.quantity),
                "filledQuantity": str(sign * filled),
                "limitPrice": str(order.limit_price) if order.limit_price is not None else None,
                "stopPrice": None, "timeValidity": "DAY", "creationTime": _iso(ordered[0].executed_at),
            }
        )
        average = None
        if filled > 0:
            notional = sum((r.last_quantity * (r.last_price or Decimal("0")) for r in fills), Decimal("0"))
            average = notional / filled
        return {
            "client_order_id": order.client_order_id,
            "native_status": parsed.status,
            "cumulative_quantity": abs(parsed.filled_quantity),
            "average_price": average,
        }

    # -- self check --------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        instruments_path = self.fixture_path("fixtures", "instruments.json")
        quotes_path = self.fixture_path("fixtures", "quotes.json")
        native = {i["ticker"]: i for i in json.loads(instruments_path.read_text(encoding="utf-8"))}
        quotes_doc = json.loads(quotes_path.read_text(encoding="utf-8"))
        quotes = {q["ticker"]: q for q in quotes_doc["quotes"]}
        clock = datetime.fromisoformat(quotes_doc["as_of"].replace("Z", "+00:00"))
        summary: dict[str, Any] = {
            "fixture_sha256": {"instruments.json": file_sha256(instruments_path), "quotes.json": file_sha256(quotes_path)},
            "fixture_clock": _iso(clock),
        }
        for label, ticker, asset_class, quantity in (
            ("share", "AZNl_EQ", AssetClass.EQUITY, "100"),
            ("etf", "VUAGl_EQ", AssetClass.ETF, "40"),
        ):
            item, raw = native[ticker], quotes[ticker]
            instrument = Instrument(
                instrument_id=f"T212-{item['shortName']}", symbol=item["shortName"], name=item["name"],
                asset_class=asset_class, venue_ids={"XLON": item["shortName"], VENUE_KEY: ticker, "isin": item["isin"]},
                quote_unit=item["currencyCode"], settlement_currency="GBP", tick_size=Decimal("0.01"),
                lot_size=Decimal("1"), provenance=Provenance(source_id="t212_engine:fixtures/instruments.json"),
            )
            quote = Quote(
                instrument_id=instrument.instrument_id, bid=Decimal(raw["bid"]), ask=Decimal(raw["ask"]),
                last=Decimal(raw["last"]), quote_unit=raw["currency"], source_time=clock, received_time=clock,
                as_of=clock, source_id="t212_engine:fixtures/quotes.json", executable=True,
            )
            order = Order(
                order_id=f"ord-selfcheck-t212-{label}", client_order_id=f"cl-selfcheck-t212-{label}",
                proposal_id="prop-selfcheck", leg_id="leg-1", account_id="ACC-SELFCHECK",
                portfolio_id="PF-SELFCHECK", broker_id=self.broker_id, venue_id="XLON",
                instrument_id=instrument.instrument_id, side=Side.BUY, quantity=Decimal(quantity),
                order_type=OrderType.MARKET, quote_unit=instrument.quote_unit, settlement_currency="GBP",
                created_at=clock, correlation_id="corr-selfcheck-t212",
            )
            result = self.polling_reconciliation(order, instrument, quote, clock=clock, rate_limited_polls=2)
            if not result["reconciliation"]["is_reconciled"]:
                raise IntegrationFailure("t212_engine cash reconciliation failed", details=result["reconciliation"])
            fill = result["reports"][-1]
            summary[label] = {
                "ticker": ticker,
                "exec_types": [r.exec_type for r in result["reports"]],
                "fill_price": str(fill.last_price),
                "quote_unit": fill.quote_unit,
                "fee_gbp": str(fill.fee_amount),
                "position_quantity": str(result["poll"]["positions"][0]["quantity"]),
                "rate_limit_waits": result["rate_limit"]["waits"],
                "is_reconciled": result["reconciliation"]["is_reconciled"],
                "free_cash_diff": str(result["reconciliation"]["free_cash_diff"]),
            }
        return self.evidence(
            invoked=[
                "t212_engine.service.Trading212EngineService.submit_order",
                "t212_engine.poller.PollingScheduler.poll_once",
                "t212_engine.rate_limit.RateLimitController.sleep_for_429",
                "t212_engine.reconciliation.PortfolioReconciler.reconcile_cash",
            ],
            summary=summary,
        )

    # -- internals ---------------------------------------------------------

    def _check_inputs(self, order: Order, instrument: Instrument, quote: Quote) -> str:
        if order.broker_id != self.broker_id:
            raise ValidationFailure(f"order is routed to {order.broker_id!r}, not {self.broker_id!r}")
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
        if (quote.bid is None or quote.ask is None or quote.last is None
                or quote.quality == DataQuality.MISSING or not quote.executable):
            raise MissingMarketData(f"no executable bid/ask/last quote for {quote.instrument_id}")
        self.ensure_supported(instrument, order.order_type)
        ticker = instrument.venue_ids.get(VENUE_KEY)
        if not ticker:
            raise CapabilityUnsupported(
                f"{instrument.instrument_id} has no Trading 212 ticker (venue_ids['{VENUE_KEY}'])",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        if instrument.settlement_currency != "GBP" or instrument.quote_unit not in ("GBX", "GBP"):
            raise CapabilityUnsupported(
                "trading212 adapter supports GBX/GBP quoted, GBP settled instruments only",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        return ticker

    def _write_fixtures(self, root: Path, ticker: str, instrument: Instrument, quote: Quote, clock: datetime) -> None:
        native_type = "STOCK" if instrument.asset_class == AssetClass.EQUITY else "ETF"
        isin = instrument.venue_ids.get("isin") or ("GB00SYNTH000" if native_type == "STOCK" else "IE00SYNTH000")
        cash = str(self.PAPER_CASH_GBP)
        documents: dict[str, Any] = {
            "account_info.json": {"id": 21200001, "currencyCode": "GBP"},
            "account_cash.json": {"free": cash, "total": cash, "ppl": "0.00", "result": "0.00",
                                  "invested": "0.00", "pieCash": "0.00", "blocked": "0.00"},
            "instruments.json": [
                {
                    "ticker": ticker, "type": native_type, "workingScheduleId": 10, "isin": isin,
                    "currencyCode": instrument.quote_unit, "name": instrument.name, "shortName": instrument.symbol,
                    "minTradeQuantity": str(instrument.lot_size), "maxOpenQuantity": str(self.PAPER_MAX_OPEN_QUANTITY),
                    "addedOn": "2020-01-01T00:00:00Z", "extendedHours": False,
                    "allowFractional": instrument.lot_size < 1,
                }
            ],
            "exchanges.json": [{"id": 1, "name": "London Stock Exchange",
                                "workingSchedules": [{"id": 10, "timeEvents": []}]}],
            "portfolio.json": [],
            "orders.json": [],
            "history_orders.json": {"items": [], "nextPagePath": None},
            "history_dividends.json": {"items": [], "nextPagePath": None},
            "history_transactions.json": {
                "items": [{"type": "DEPOSIT", "amount": cash, "reference": "ukt-paper-funding",
                           "dateTime": _iso(clock)}],
                "nextPagePath": None,
            },
            "quotes.json": {
                "as_of": _iso(quote.as_of),
                "quotes": [{"ticker": ticker, "currency": instrument.quote_unit, "bid": str(quote.bid),
                            "ask": str(quote.ask), "last": str(quote.last), "timestamp": _iso(quote.as_of)}],
            },
        }
        for name, document in documents.items():
            (root / name).write_text(json.dumps(document, sort_keys=True), encoding="utf-8")

    @contextmanager
    def _service(self, ticker: str, instrument: Instrument, quote: Quote, clock: datetime) -> Iterator[Any]:
        with tempfile.TemporaryDirectory(prefix="ukt-t212-") as tmp:
            root = Path(tmp)
            self._write_fixtures(root, ticker, instrument, quote, clock)
            fake = _FakeTime(clock)
            config = EngineConfig(
                config_version="ukt-offline-paper",
                mode="offline",
                fixtures_dir=root,
                database_path=":memory:",
                max_quote_age_seconds=int(self.settings.quote_max_age_seconds),
                risk_limits=RiskLimits(
                    max_order_notional_gbp=self.PAPER_MAX_ORDER_NOTIONAL_GBP,
                    max_position_notional_gbp=self.PAPER_MAX_POSITION_NOTIONAL_GBP,
                    min_free_cash_buffer_gbp=Decimal("0.00"),
                    allow_extended_hours=False,
                ),
            )
            service = Trading212EngineService(config, clock=fake.time, sleeper=fake.sleep, now_utc=fake.now_utc, env={})
            try:
                if service.offline_broker is None:  # pragma: no cover - mode is fixed
                    raise IntegrationFailure("t212_engine did not select its offline transport")
                # The service re-stamps fixture quotes with "now"; restore the real quote time.
                service.quote_provider.update_quote(
                    ticker, bid=quote.bid, ask=quote.ask, last=quote.last, timestamp=quote.as_of
                )
                yield service, fake
            finally:
                service.close()

    @staticmethod
    def _translate(exc: Exception) -> PlatformError:
        text = str(exc)
        if isinstance(exc, StaleDataError):
            return StaleData(text)
        if isinstance(exc, UnsupportedCapabilityError):
            return CapabilityUnsupported(text)
        if isinstance(exc, ValidationError):
            if "short selling is unsupported" in text:
                return CapabilityUnsupported(text, details={"reason_code": "LONG_ONLY"})
            for marker, code in (
                ("exceeds max_order_notional_gbp", "MAX_ORDER_NOTIONAL"),
                ("exceeds max_position_notional_gbp", "MAX_POSITION_NOTIONAL"),
                ("Insufficient free cash", "INSUFFICIENT_CASH"),
                ("exceeds maxOpenQuantity", "MAX_OPEN_QUANTITY"),
            ):
                if marker in text:
                    return PolicyDenied(text, details={"reason_code": code, "reason_codes": [code]})
            return ValidationFailure(text)
        return IntegrationFailure(f"t212_engine failed: {type(exc).__name__}: {text}")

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

    def _run(
        self, order: Order, instrument: Instrument, quote: Quote, clock: datetime,
        fill_schedule: Optional[list[Decimal]], held_quantity: Optional[Decimal],
        *, rate_limited_polls: Optional[int],
    ) -> dict[str, Any]:
        ticker = self._check_inputs(order, instrument, quote)
        schedule = self.validate_fill_schedule(order, fill_schedule)
        if order.order_type == OrderType.LIMIT and fill_schedule is not None:
            raise CapabilityUnsupported(
                "trading212 simulator rests LIMIT orders as NEW and cannot be instructed to fill them",
                details={"broker_id": self.broker_id},
            )
        if schedule != [order.quantity]:
            raise CapabilityUnsupported(
                "trading212 simulator fills MARKET orders in full; partial fill schedules are unsupported",
                details={"broker_id": self.broker_id},
            )
        if held_quantity is not None and (not isinstance(held_quantity, Decimal) or held_quantity <= 0):
            raise ValidationFailure("held_quantity must be a positive decimal")
        try:
            with self._service(ticker, instrument, quote, clock) as (service, fake):
                if held_quantity is not None:
                    service.submit_order(ticker=ticker, side="BUY", order_type="MARKET", quantity=held_quantity,
                                         correlation_id=f"{order.client_order_id}-opening-inventory")
                try:
                    result = service.submit_order(
                        ticker=ticker, side=order.side.value, order_type=order.order_type.value,
                        quantity=order.quantity,
                        limit_price=order.limit_price if order.order_type == OrderType.LIMIT else None,
                        time_validity="DAY", correlation_id=order.client_order_id,
                    )
                except BrokerAPIError as exc:
                    reports = [self._report(order, 1, "REJECTED", cumulative=Decimal("0"), executed_at=fake.now_utc(),
                                            reject_reason=f"HTTP {exc.status_code}: {exc.body}")]
                    return {"reports": reports}
                native: Optional[BrokerOrder] = result.broker_order
                if native is None:
                    raise IntegrationFailure("t212_engine returned no broker order", details={"summary": result.summary})
                reports = [self._report(order, 1, "NEW", cumulative=Decimal("0"), executed_at=native.creation_time)]
                if native.status == "FILLED":
                    history: Optional[HistoricalOrder] = next(
                        (h for h in service.client.get_historical_orders() if h.order_id == native.order_id), None
                    )
                    if history is None or history.fill_price is None or history.date_executed is None:
                        raise IntegrationFailure("t212_engine filled order is missing from order history")
                    fee = sum((-tax.quantity for tax in history.taxes), Decimal("0"))
                    filled = abs(history.filled_quantity)
                    reports.append(
                        self._report(
                            order, 2, "FILL", cumulative=filled, executed_at=history.date_executed,
                            last_quantity=filled, last_price=history.fill_price, fee=fee,
                        )
                    )
                elif native.status != "NEW":
                    raise IntegrationFailure(f"unexpected Trading 212 order status {native.status!r}")
                if rate_limited_polls is None:
                    return {"reports": reports}
                return self._poll_and_reconcile(service, fake, ticker, reports, rate_limited_polls)
        except PlatformError:
            raise
        except T212EngineError as exc:
            raise self._translate(exc) from exc
        except Exception as exc:  # sibling raised or returned something malformed
            raise IntegrationFailure(
                f"t212_engine simulator failed: {type(exc).__name__}: {exc}", details={"project": self.project_dir}
            ) from exc

    def _poll_and_reconcile(
        self, service: Any, fake: _FakeTime, ticker: str, reports: list[ExecutionReport], rate_limited_polls: int,
    ) -> dict[str, Any]:
        for _ in range(rate_limited_polls):
            service.offline_broker.inject_fault("GET", PORTFOLIO_PATH, {"type": "http_429", "retry_after": 1, "reset_in": 1})
        waits_before = service.rate_limiter.total_waits
        snapshot = service.poll_once(force=True)
        if snapshot.errors:
            raise IntegrationTimeout(
                "trading212 polling exhausted the sibling rate-limit retry budget",
                details={"errors": dict(snapshot.errors), "max_retries": service.config.max_rate_limit_retries},
            )
        recon = service.reconcile_cash()
        bucket = service.rate_limiter.get_state("portfolio.list")
        return {
            "reports": reports,
            "poll": {
                "captured_at": snapshot.captured_at,
                "polled_resources": list(snapshot.polled_resources),
                "positions": [
                    {"ticker": p.ticker, "quantity": p.quantity, "average_price": p.average_price,
                     "current_price": p.current_price}
                    for p in (snapshot.positions or [])
                ],
                "active_orders": [
                    {"ticker": o.ticker, "status": o.status, "quantity": o.quantity, "limit_price": o.limit_price}
                    for o in (snapshot.active_orders or [])
                ],
                "cash": {k: Decimal(v) for k, v in snapshot.cash.to_dict().items()} if snapshot.cash else None,
            },
            "rate_limit": {
                "injected_429": rate_limited_polls,
                "waits": service.rate_limiter.total_waits - waits_before,
                "simulated_sleep_seconds": fake.elapsed,
                "max_retries": service.config.max_rate_limit_retries,
                "portfolio_bucket": {
                    "limit": bucket.limit if bucket else None,
                    "period_seconds": bucket.period_seconds if bucket else None,
                    "remaining": bucket.remaining if bucket else None,
                },
            },
            "reconciliation": {
                "is_reconciled": recon.is_reconciled,
                "tolerance": recon.tolerance,
                "reported_free": recon.reported_free,
                "ledger_expected_free": recon.ledger_expected_free,
                "free_cash_diff": recon.free_cash_diff,
                "invested_diff": recon.invested_diff,
                "total_diff": recon.total_diff,
                "total_buy_costs": recon.total_buy_costs,
                "total_taxes_and_fees": recon.total_taxes_and_fees,
                "blocked_cash": recon.blocked_cash,
                "discrepancies": list(recon.discrepancies),
            },
        }
