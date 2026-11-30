"""Project 4 - Saxo multi-asset trading engine (offline SIM mock).

Drives the sibling ``saxo_engine.engine.SaxoTradingEngine`` in ``local_mock``
mode. Its ``MockSaxoSimAdapter`` loads accounts, instruments and snapshots
from a fixtures directory only, so the adapter serialises the flagship
``Instrument``/``Quote`` into a throw-away directory in the sibling's fixture
schema (never inside the sibling tree). Reference-data resolution, order
validation, pre-check, fill pricing, commission, OMS, reconciliation and the
whole streaming snapshot/delta/reset/reconnect recovery are the sibling's.

``instrument.venue_ids["saxo"]`` must hold ``"<Uic>:<AssetType>"`` (for example
``"211:Stock"``, ``"211:Etf"`` or ``"31:FxSpot"``). Saxo quotes LSE cash
instruments in GBP, so GBX flagship prices are converted to GBP on the way in
and back to GBX on the way out.
"""

from __future__ import annotations

import json
import tempfile
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, Iterator, Optional

from saxo_engine.config import EngineConfig
from saxo_engine.domain.exceptions import (
    InstrumentNotFoundError,
    InvalidInstrumentKeyError,
    MarketDataUnavailableError,
    OrderValidationError,
    SaxoEngineError,
    StaleMarketDataError,
)
from saxo_engine.domain.models import AssetType, InstrumentKey, OrderIntent
from saxo_engine.domain.models import OrderSide as SaxoSide
from saxo_engine.domain.models import OrderStatus as SaxoStatus
from saxo_engine.domain.models import OrderType as SaxoOrderType
from saxo_engine.domain.money import ManualClock
from saxo_engine.engine import SaxoTradingEngine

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
from uk_trading.domain.money import major_currency, to_major, to_quote_unit
from uk_trading.integrations.brokers.base import BrokerAdapter

SOURCE = "saxo-multi-asset-trading-engine:saxo_engine.adapters.mock_sim.MockSaxoSimAdapter"
VENUE_KEY = "saxo"
ACCOUNT_KEY = "UKT_PAPER_GBP_01"
SUBSCRIPTION = "ukt-sub-1"

_ASSET_TYPES = {AssetClass.EQUITY: AssetType.STOCK, AssetClass.ETF: AssetType.ETF, AssetClass.FX: AssetType.FX_SPOT}
_ORDER_TYPES = {OrderType.MARKET: SaxoOrderType.MARKET, OrderType.LIMIT: SaxoOrderType.LIMIT}
_POLICY_MARKERS = (
    ("exceeds max_single_order_notional_gbp", "MAX_ORDER_NOTIONAL"),
    ("exceeds max_position_notional_gbp", "MAX_POSITION_NOTIONAL"),
    ("Insufficient buying power", "INSUFFICIENT_BUYING_POWER"),
)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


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


class SaxoBrokerAdapter(BrokerAdapter):
    project_number = 4
    project_dir = "saxo-multi-asset-trading-engine"
    capability = "SaxoBrokerAdapter"
    responsibility = "Multi-asset order and stream simulation"
    required_proof = "supported-asset order and stream recovery"
    broker_id = "saxo"
    operations = ["capabilities", "execute_paper_order", "order_status", "replay_stream"]
    limitations = [
        "sibling SIM mock is fixture-directory driven: the adapter writes the flagship instrument, quote and "
        "a paper account into a temporary directory in the sibling's fixture schema per call",
        "orders fill in full at the touch or rest as WORKING; partial fill schedules are unsupported and "
        "non-marketable LIMIT orders return only the NEW acknowledgement",
        "sibling risk controls (configs/sim_config.json: GBP 250,000 per order, GBP 500,000 per position) "
        "are kept; breaches raise PolicyDenied",
        "Saxo quotes LSE instruments in GBP: GBX prices are divided by 100 on entry and multiplied back on exit",
        "commission (0.05%, minimum GBP 3.00, equities/ETFs) is reported in GBP; FX spot is spread-only",
        "FX needs GBP on one side of the pair so the quote itself supplies the GBP conversion; other pairs "
        "raise MissingFX",
        "replay_stream covers top-of-book bid/ask deltas only (one level per side)",
    ]

    PAPER_CASH: ClassVar[Decimal] = Decimal("10000000.00")

    # -- capabilities ------------------------------------------------------

    def capabilities(self) -> BrokerCapabilities:
        config = self._config(self.project_path / "fixtures")
        enabled = [a for a in config.sim_capabilities.enabled_asset_types
                   if a not in config.sim_capabilities.disabled_asset_types]
        asset_classes = [ac for ac, native in _ASSET_TYPES.items() if native in enabled]
        return BrokerCapabilities(
            broker_id=self.broker_id,
            account_alias=f"SAXO-SIM-{ACCOUNT_KEY}",
            asset_classes=asset_classes,
            venues=["XLON", "FX-OTC"],
            order_types=[OrderType.MARKET, OrderType.LIMIT],
            supports_partial_fills=False,
            supports_streaming=True,
            constraints={
                "venue_id_key": "saxo = '<Uic>:<AssetType>' (AssetType one of Stock, Etf, FxSpot)",
                "enabled_asset_types": ",".join(a.value for a in enabled),
                "price_unit": "GBP for LSE Stock/Etf (flagship GBX converted exactly); pair rate for FxSpot",
                "max_single_order_notional_gbp": str(config.risk_controls.max_single_order_notional_gbp),
                "max_position_notional_gbp": str(config.risk_controls.max_position_notional_gbp),
                "commission": "0.05% of GBP notional, minimum GBP 3.00 (Stock/Etf); FxSpot spread-only",
                "fx_margin": "5% of GBP notional",
                "streaming": "REST snapshot + ordered deltas; gap, _resetsubscriptions and _disconnect recovery",
            },
            unsupported=(
                [f"saxo_asset_type:{a.value} (disabled in SIM)" for a in config.sim_capabilities.disabled_asset_types]
                + ["partial fills", "asset_class:CFD", "asset_class:SPREAD_BET", "asset_class:GILT",
                   "asset_class:OPTION", "asset_class:METAL_FORWARD", "order_type:STOP",
                   "live Saxo endpoints (rejected by the sibling SIM-only guard)"]
            ),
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
        key = self._check_order(order, instrument, quote)
        if self.validate_fill_schedule(order, fill_schedule) != [order.quantity]:
            raise CapabilityUnsupported(
                "saxo SIM mock fills orders in full or leaves them working; partial fill schedules are unsupported",
                details={"broker_id": self.broker_id},
            )
        unit = instrument.quote_unit if instrument.asset_class != AssetClass.FX else ""
        try:
            with self._engine(key, instrument, quote, clock) as (engine, manual):
                engine.streaming.subscribe(SUBSCRIPTION, key, correlation_id=order.correlation_id)
                intent = OrderIntent(
                    account_key=ACCOUNT_KEY, instrument_key=key, side=SaxoSide(order.side.value.capitalize()),
                    quantity=order.quantity, order_type=_ORDER_TYPES[order.order_type],
                    limit_price=to_major(order.limit_price, unit) if order.order_type == OrderType.LIMIT else None,
                    external_reference=order.client_order_id, correlation_id=order.correlation_id,
                )
                record = engine.oms.submit_order(intent)
                reports = [self._report(order, 1, "NEW", cumulative=Decimal("0"), executed_at=record.created_at_utc)]
                if record.status == SaxoStatus.FILLED:
                    fills = [f for f in engine.oms.list_fills(ACCOUNT_KEY) if f.external_reference == order.client_order_id]
                    if len(fills) != 1:
                        raise IntegrationFailure("saxo_engine filled order has no single fill record")
                    fill = fills[0]
                    if fill.commission_gbp != 0 and order.settlement_currency != "GBP":
                        raise IntegrationFailure("saxo_engine charged GBP commission on a non-GBP settled order")
                    reports.append(
                        self._report(
                            order, 2, "FILL", cumulative=fill.quantity, executed_at=fill.executed_at_utc,
                            last_quantity=fill.quantity, last_price=to_quote_unit(fill.price, unit),
                            fee=fill.commission_gbp,
                        )
                    )
                elif record.status != SaxoStatus.WORKING:
                    raise IntegrationFailure(f"unexpected saxo_engine order status {record.status.value}")
                recon = engine.oms.reconcile_account(ACCOUNT_KEY, correlation_id=f"recon-{order.client_order_id}")
                if not recon.is_clean:
                    raise IntegrationFailure(
                        "saxo_engine reconciliation found issues", details={"issues": [i.to_dict() for i in recon.issues]}
                    )
                return reports
        except PlatformError:
            raise
        except SaxoEngineError as exc:
            raise self._translate(exc) from exc
        except Exception as exc:
            raise IntegrationFailure(
                f"saxo_engine failed: {type(exc).__name__}: {exc}", details={"project": self.project_dir}
            ) from exc

    def replay_stream(
        self,
        instrument: Instrument,
        quote: Quote,
        events: list[dict[str, Any]],
        *,
        clock: datetime,
    ) -> dict[str, Any]:
        """Replay a quote stream through the sibling ``StreamingSubscriptionManager``.

        ``quote`` is the REST snapshot (sequence 1). Each event is a dict with
        ``kind``:

        * ``"delta"`` - ``sequence`` (int), ``bid``, ``ask`` (Decimals in the
          instrument quote unit); a sequence gap triggers the sibling's
          snapshot resync, a stale/duplicate sequence is ignored;
        * ``"reset"`` / ``"disconnect"`` - Saxo ``_resetsubscriptions`` /
          transport drop, with the post-recovery snapshot ``sequence``,
          ``bid``, ``ask``;
        * ``"heartbeat"``.

        Returns the final book (``bid``/``ask`` in the quote unit,
        ``last_sequence``, ``reset_count``, ``delta_count``), counters
        (``resets``, ``reconnects``, ``backoff_seconds``, ``gaps``,
        ``stale_ignored``, ``deltas_applied``), the final ``context_id`` and
        the sibling trace as ``[{"event_type", "sequence"}]``.
        """
        key = self._native_key(instrument)
        self._check_quote(instrument, quote)
        unit = instrument.quote_unit if instrument.asset_class != AssetClass.FX else ""
        currency = self._currency(instrument)
        seen_bids, seen_asks = {to_major(quote.bid, unit)}, {to_major(quote.ask, unit)}
        frames = [
            self._frame(i, event, key, unit, currency, clock, seen_bids, seen_asks)
            for i, event in enumerate(events, start=1)
        ]
        try:
            with self._engine(key, instrument, quote, clock) as (engine, manual):
                engine.streaming.connect(correlation_id="ukt-stream")
                engine.streaming.subscribe(SUBSCRIPTION, key, correlation_id="ukt-stream")
                manual.advance_seconds(len(frames))
                engine.streaming.process_frames(frames, correlation_id="ukt-stream")
                book = engine.streaming.get_book(key)
                if book is None or book.best_bid is None or book.best_ask is None:
                    raise IntegrationFailure("saxo_engine stream replay left no usable book")
                trace = [{"event_type": e.event_type, "sequence": e.sequence} for e in engine.streaming.trace]
                kinds = [e["event_type"] for e in trace]
                return {
                    "instrument_key": key.canonical_id,
                    "book": {
                        "bid": to_quote_unit(book.best_bid, unit), "ask": to_quote_unit(book.best_ask, unit),
                        "quote_unit": instrument.quote_unit, "last_sequence": book.last_sequence,
                        "reset_count": book.reset_count, "delta_count": book.delta_count, "source": book.source,
                    },
                    "resets": engine.streaming.reset_count,
                    "reconnects": engine.streaming.reconnect_count,
                    "backoff_seconds": list(engine.streaming.backoff_schedule),
                    "gaps": kinds.count("SEQUENCE_GAP_DETECTED"),
                    "stale_ignored": kinds.count("DELTA_IGNORED_STALE"),
                    "deltas_applied": kinds.count("DELTA_APPLIED"),
                    "context_id": engine.streaming.context_id,
                    "trace": trace,
                }
        except PlatformError:
            raise
        except SaxoEngineError as exc:
            raise self._translate(exc) from exc
        except Exception as exc:
            raise IntegrationFailure(
                f"saxo_engine stream replay failed: {type(exc).__name__}: {exc}", details={"project": self.project_dir}
            ) from exc

    def order_status(self, order: Order, reports: list[ExecutionReport]) -> dict[str, Any]:
        """Express ``reports`` in the sibling ``OrderStatus`` vocabulary (prices stay in the flagship unit).

        ``PENDING_VALIDATION`` (nothing acknowledged), ``WORKING``,
        ``PARTIALLY_FILLED``, ``FILLED``, ``CANCELLED`` or ``REJECTED``.
        Duplicate ``exec_id`` deliveries are counted once.
        """
        seen: dict[str, ExecutionReport] = {}
        for report in sorted(reports, key=lambda r: r.sequence):
            if report.client_order_id != order.client_order_id:
                raise ValidationFailure("execution report belongs to a different order")
            seen.setdefault(report.exec_id, report)
        status = SaxoStatus.PENDING_VALIDATION
        filled, notional = Decimal("0"), Decimal("0")
        for report in seen.values():
            if report.exec_type == "NEW":
                status = SaxoStatus.WORKING
            elif report.exec_type in ("PARTIAL_FILL", "FILL"):
                filled += report.last_quantity
                notional += report.last_quantity * (report.last_price or Decimal("0"))
                status = SaxoStatus.FILLED if filled >= order.quantity else SaxoStatus.PARTIALLY_FILLED
            elif report.exec_type in ("CANCELLED", "REJECTED"):
                status = SaxoStatus(report.exec_type)
            else:
                raise ValidationFailure(f"unknown exec_type {report.exec_type!r}")
        return {
            "client_order_id": order.client_order_id,
            "native_status": status.value,
            "cumulative_quantity": filled,
            "average_price": (notional / filled) if filled > 0 else None,
        }

    # -- self check --------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        instruments_path = self.fixture_path("fixtures", "instruments.json")
        snapshots_path = self.fixture_path("fixtures", "market_snapshots.json")
        native = {f"{i['uic']}:{i['asset_type']}": i
                  for i in json.loads(instruments_path.read_text(encoding="utf-8"))["instruments"]}
        snapshots = json.loads(snapshots_path.read_text(encoding="utf-8"))["snapshots"]
        item, snap = native["212:Stock"], snapshots["212:Stock"]
        clock = datetime.fromisoformat(snap["timestamp_utc"].replace("Z", "+00:00"))
        bid, ask = Decimal(snap["bids"][0]["price"]), Decimal(snap["asks"][0]["price"])
        instrument = Instrument(
            instrument_id="SAXO-SHEL-XLON", symbol="SHEL", name=item["description"], asset_class=AssetClass.EQUITY,
            venue_ids={"XLON": "SHEL.L", VENUE_KEY: "212:Stock"}, quote_unit="GBX", settlement_currency="GBP",
            tick_size=to_quote_unit(Decimal(item["tick_size"]), "GBX"), lot_size=Decimal(item["lot_size"]),
            provenance=Provenance(source_id="saxo_engine:fixtures/instruments.json"),
        )
        quote = Quote(
            instrument_id=instrument.instrument_id, bid=to_quote_unit(bid, "GBX"), ask=to_quote_unit(ask, "GBX"),
            last=to_quote_unit(ask, "GBX"), quote_unit="GBX", source_time=clock, received_time=clock, as_of=clock,
            source_id="saxo_engine:fixtures/market_snapshots.json", executable=True,
        )
        order = Order(
            order_id="ord-selfcheck-saxo", client_order_id="cl-selfcheck-saxo", proposal_id="prop-selfcheck",
            leg_id="leg-1", account_id="ACC-SELFCHECK", portfolio_id="PF-SELFCHECK", broker_id=self.broker_id,
            venue_id="XLON", instrument_id=instrument.instrument_id, side=Side.BUY, quantity=Decimal("1000"),
            order_type=OrderType.MARKET, quote_unit="GBX", settlement_currency="GBP", created_at=clock,
            correlation_id="corr-selfcheck-saxo",
        )
        reports = self.execute_paper_order(order, instrument, quote, clock=clock)
        tick = instrument.tick_size
        stream = self.replay_stream(
            instrument, quote,
            [
                {"kind": "delta", "sequence": 2, "bid": quote.bid + tick, "ask": quote.ask + tick},
                {"kind": "delta", "sequence": 5, "bid": quote.bid + 2 * tick, "ask": quote.ask + 2 * tick},
                {"kind": "reset", "sequence": 10, "bid": quote.bid + 3 * tick, "ask": quote.ask + 3 * tick},
                {"kind": "delta", "sequence": 11, "bid": quote.bid + 4 * tick, "ask": quote.ask + 4 * tick},
                {"kind": "disconnect", "sequence": 20, "bid": quote.bid + 5 * tick, "ask": quote.ask + 5 * tick},
                {"kind": "delta", "sequence": 21, "bid": quote.bid + 6 * tick, "ask": quote.ask + 6 * tick},
            ],
            clock=clock,
        )
        if stream["gaps"] != 1 or stream["reconnects"] != 1 or stream["book"]["last_sequence"] != 21:
            raise IntegrationFailure("saxo_engine stream recovery did not converge", details={"stream": str(stream)})
        return self.evidence(
            invoked=[
                "saxo_engine.application.oms.OrderManagementSystem.submit_order",
                "saxo_engine.application.oms.OrderManagementSystem.reconcile_account",
                "saxo_engine.application.streaming.StreamingSubscriptionManager.process_frames",
                "saxo_engine.adapters.mock_sim.MockSaxoSimAdapter.place_order",
            ],
            summary={
                "fixture_sha256": {"instruments.json": file_sha256(instruments_path),
                                   "market_snapshots.json": file_sha256(snapshots_path)},
                "fixture_clock": _iso(clock),
                "order": "BUY 1000 SHEL (212:Stock) MARKET",
                "exec_types": [r.exec_type for r in reports],
                "fill_price_gbx": str(reports[-1].last_price),
                "commission_gbp": str(reports[-1].fee_amount),
                "stream": {
                    "gaps": stream["gaps"], "resets": stream["resets"], "reconnects": stream["reconnects"],
                    "backoff_seconds": stream["backoff_seconds"], "deltas_applied": stream["deltas_applied"],
                    "final_sequence": stream["book"]["last_sequence"], "final_bid_gbx": str(stream["book"]["bid"]),
                    "final_ask_gbx": str(stream["book"]["ask"]), "context_id": stream["context_id"],
                },
            },
        )

    # -- internals ---------------------------------------------------------

    def _config(self, fixtures_dir: Path) -> EngineConfig:
        config = EngineConfig.from_file(self.fixture_path("configs", "sim_config.json"))
        return replace(
            config,
            fixtures_dir=fixtures_dir,
            risk_controls=replace(config.risk_controls, max_quote_age_seconds=int(self.settings.quote_max_age_seconds)),
        )

    def _native_key(self, instrument: Instrument) -> InstrumentKey:
        expected = _ASSET_TYPES.get(instrument.asset_class)
        native = instrument.venue_ids.get(VENUE_KEY)
        if expected is None or not native:
            raise CapabilityUnsupported(
                f"saxo cannot trade {instrument.instrument_id}: needs an EQUITY, ETF or FX instrument with "
                f"venue_ids['{VENUE_KEY}'] = '<Uic>:<AssetType>'",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        uic, _, asset_type = native.partition(":")
        try:
            key = InstrumentKey.from_raw(int(uic), asset_type)
        except (ValueError, InvalidInstrumentKeyError) as exc:
            raise ValidationFailure(
                f"venue_ids['saxo'] must be '<Uic>:<AssetType>', got {native!r}", details={"error": str(exc)}
            ) from exc
        if key.asset_type is not expected:
            raise ValidationFailure(
                f"{instrument.instrument_id} is {instrument.asset_class.value} but Saxo key {native} is "
                f"{key.asset_type.value}"
            )
        return key

    def _currency(self, instrument: Instrument) -> str:
        if instrument.asset_class == AssetClass.FX:
            return fx_pair(instrument)[1]
        currency = major_currency(instrument.quote_unit)
        if currency != "GBP" or instrument.settlement_currency != "GBP":
            raise CapabilityUnsupported(
                "saxo adapter supports GBX/GBP quoted, GBP settled cash instruments only",
                details={"broker_id": self.broker_id, "instrument_id": instrument.instrument_id},
            )
        return currency

    def _check_quote(self, instrument: Instrument, quote: Quote) -> None:
        if quote.instrument_id != instrument.instrument_id:
            raise ValidationFailure("instrument and quote refer to different instruments")
        if quote.quote_unit != instrument.quote_unit:
            raise ValidationFailure("instrument and quote disagree on the quote unit")
        if quote.quality == DataQuality.STALE:
            raise StaleData(f"quote for {quote.instrument_id} is flagged STALE")
        if quote.bid is None or quote.ask is None or quote.quality == DataQuality.MISSING or not quote.executable:
            raise MissingMarketData(f"no executable two-sided quote for {quote.instrument_id}")

    def _check_order(self, order: Order, instrument: Instrument, quote: Quote) -> InstrumentKey:
        if order.broker_id != self.broker_id:
            raise ValidationFailure(f"order is routed to {order.broker_id!r}, not {self.broker_id!r}")
        if order.instrument_id != instrument.instrument_id or order.quote_unit != instrument.quote_unit:
            raise ValidationFailure("order and instrument disagree on instrument or quote unit")
        if order.quantity <= 0:
            raise ValidationFailure("order quantity must be positive")
        if order.order_type == OrderType.LIMIT and (order.limit_price is None or order.limit_price <= 0):
            raise ValidationFailure("limit orders require a positive limit_price")
        self._check_quote(instrument, quote)
        self.ensure_supported(instrument, order.order_type)
        return self._native_key(instrument)

    def _snapshot(self, key: InstrumentKey, currency: str, sequence: int, bid: Decimal, ask: Decimal,
                  timestamp: datetime) -> dict[str, Any]:
        return {
            "uic": key.uic, "asset_type": key.asset_type.value, "currency": currency, "source": "SIM_REALTIME",
            "is_synthetic": False, "fixture_label": None, "sequence": sequence, "timestamp_utc": _iso(timestamp),
            "bids": [{"price": str(bid), "size": "1000000"}], "asks": [{"price": str(ask), "size": "1000000"}],
        }

    def _frame(self, index: int, event: dict[str, Any], key: InstrumentKey, unit: str, currency: str,
               clock: datetime, seen_bids: set[Decimal], seen_asks: set[Decimal]) -> dict[str, Any]:
        kind = event.get("kind") if isinstance(event, dict) else None
        stamp = clock + timedelta(seconds=index)
        if kind == "heartbeat":
            return {"frame_type": "heartbeat", "reference_id": "_heartbeat", "timestamp_utc": _iso(stamp)}
        if kind not in ("delta", "reset", "disconnect"):
            raise ValidationFailure(f"stream event {index} has unknown kind {kind!r}")
        sequence, bid, ask = event.get("sequence"), event.get("bid"), event.get("ask")
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence <= 0:
            raise ValidationFailure(f"stream event {index} needs a positive integer sequence")
        if not isinstance(bid, Decimal) or not isinstance(ask, Decimal) or bid <= 0 or ask < bid:
            raise ValidationFailure(f"stream event {index} needs positive Decimal bid <= ask")
        bid, ask = to_major(bid, unit), to_major(ask, unit)
        # The replay keeps a one-level book: every delta deletes each price level
        # published earlier (size 0, a no-op when absent) and sets the new top.
        stale_bids, stale_asks = sorted(seen_bids - {bid}), sorted(seen_asks - {ask})
        seen_bids.add(bid)
        seen_asks.add(ask)
        if kind == "delta":
            return {
                "frame_type": "delta", "reference_id": SUBSCRIPTION, "uic": key.uic,
                "asset_type": key.asset_type.value, "sequence": sequence, "timestamp_utc": _iso(stamp),
                "bid_updates": [{"price": str(p), "size": "0"} for p in stale_bids]
                + [{"price": str(bid), "size": "1000000"}],
                "ask_updates": [{"price": str(p), "size": "0"} for p in stale_asks]
                + [{"price": str(ask), "size": "1000000"}],
            }
        snapshot = self._snapshot(key, currency, sequence, bid, ask, stamp)
        if kind == "reset":
            return {"frame_type": "control_reset", "reference_id": "_resetsubscriptions",
                    "target_reference_ids": [SUBSCRIPTION], "reason": "ukt replay reset",
                    "timestamp_utc": _iso(stamp), "post_reset_snapshot": snapshot}
        return {"frame_type": "control_disconnect", "reference_id": "_disconnect", "reason": "ukt replay drop",
                "timestamp_utc": _iso(stamp), "post_reconnect_snapshot": snapshot}

    @contextmanager
    def _engine(self, key: InstrumentKey, instrument: Instrument, quote: Quote,
                clock: datetime) -> Iterator[tuple[SaxoTradingEngine, ManualClock]]:
        currency = self._currency(instrument)
        fx_rates = {"GBP": "1.000000"}
        details: dict[str, Any] = {}
        unit = instrument.quote_unit
        if instrument.asset_class == AssetClass.FX:
            unit = ""
            base, quoted = fx_pair(instrument)
            mid = (quote.bid + quote.ask) / Decimal("2")
            if quoted != "GBP":
                if base != "GBP":
                    raise MissingFX(
                        f"saxo adapter needs GBP in the pair to convert {quoted} to GBP; got {base}/{quoted}",
                        details={"pair": f"{base}/{quoted}"},
                    )
                fx_rates[quoted] = str((Decimal("1") / mid).quantize(Decimal("0.000001")))
            details = {"base_currency": base, "quote_currency": quoted}
        bid, ask = to_major(quote.bid, unit), to_major(quote.ask, unit)
        cash = {"GBP": str(self.PAPER_CASH)}
        native_type = key.asset_type.value
        documents = {
            "accounts.json": {
                "client": {"client_key": "UKT_PAPER_CLIENT", "client_id": "ukt-paper", "name": "Flagship paper client",
                           "default_account_key": ACCOUNT_KEY, "default_currency": "GBP", "jurisdiction": "UK",
                           "legal_asset_types": [native_type]},
                "accounts": [{"account_key": ACCOUNT_KEY, "account_id": "UKT-PAPER-001", "client_key": "UKT_PAPER_CLIENT",
                              "display_name": "Flagship paper account", "account_type": "Normal", "currency": "GBP",
                              "active": True, "allowed_asset_types": [native_type], "cash_balances": cash,
                              "margin_available_gbp": str(self.PAPER_CASH)}],
                "fx_rates_to_gbp": fx_rates,
            },
            "instruments.json": {
                "instruments": [{
                    "uic": key.uic, "asset_type": native_type, "symbol": instrument.symbol,
                    "description": instrument.name, "exchange_id": "FX" if details else "LSE", "currency": currency,
                    "tick_size": str(to_major(instrument.tick_size, unit)), "lot_size": str(instrument.lot_size),
                    "min_trade_size": str(instrument.lot_size), "amount_decimals": 0, "price_decimals": 6,
                    "tradable": True, "sim_market_data_entitlement": "REALTIME",
                    "supported_order_types": ["Market", "Limit"], "supported_durations": ["DayOrder"], **details,
                }]
            },
            "market_snapshots.json": {
                "fixture_label": "ukt-flagship-quote", "generated_at_utc": _iso(quote.as_of),
                "snapshots": {key.canonical_id: self._snapshot(key, currency, 1, bid, ask, quote.as_of)},
            },
            "stream_replay.json": {"frames": []},
        }
        with tempfile.TemporaryDirectory(prefix="ukt-saxo-") as tmp:
            root = Path(tmp)
            for name, document in documents.items():
                (root / name).write_text(json.dumps(document, sort_keys=True), encoding="utf-8")
            manual = ManualClock(clock)
            engine = SaxoTradingEngine(config=self._config(root), clock=manual)
            engine.reference_data.discover_client_and_accounts(correlation_id="ukt-discover")
            engine.reference_data.discover_instruments(correlation_id="ukt-discover")
            yield engine, manual

    @staticmethod
    def _translate(exc: SaxoEngineError) -> PlatformError:
        text = str(exc)
        if isinstance(exc, StaleMarketDataError):
            return StaleData(text)
        if isinstance(exc, MarketDataUnavailableError):
            return MissingMarketData(text)
        if isinstance(exc, (InstrumentNotFoundError, InvalidInstrumentKeyError)):
            return CapabilityUnsupported(text)
        if isinstance(exc, OrderValidationError):
            for marker, code in _POLICY_MARKERS:
                if marker in text:
                    return PolicyDenied(text, details={"reason_code": code, "reason_codes": [code]})
            if "not permitted" in text or "not enabled" in text or "not supported" in text or "not tradable" in text:
                return CapabilityUnsupported(text)
            return ValidationFailure(text)
        return IntegrationFailure(f"saxo_engine failed: {type(exc).__name__}: {text}")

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
