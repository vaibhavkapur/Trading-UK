"""Project 29 adapter: eligible simulated venue ranking (Rust smart order router).

Sibling: ``multi-asset-smart-order-router`` (Rust, binary ``target/release/masor-cli``).

The router is only ever driven through ``uk_trading.integrations.process.run_bounded``
with a fixed argument array::

    masor-cli demo --config <sibling>/configs/default_router.json
                   --fixtures <temp dir> --json-out <temp dir>/report.json

``masor-cli demo`` accepts a supplied fixture directory, so the adapter writes
``instruments.json``, ``venues.json`` and ``scenario_events.jsonl`` into a
private temp directory built from flagship inputs (instrument, quote, order,
routing envelope) and removes it afterwards. Venue capabilities and fee
schedules are the sibling's own reference data (``fixtures/venues.json``); the
instrument's risk parameters come from the sibling fixture instrument of the
same asset class.

One bounded run per in-envelope venue gives the router's all-in cost for that
venue alone; one more run over every eligible venue gives the smart router's
allocation and the sibling's own baselines (single primary venue, naive best
price). The adapter never adds a venue that is not in the approved envelope.

Units: book prices are sent in the instrument's quote unit (GBX for LSE
equities); the router reports in the reporting currency, which is the platform
base currency. ``*_base`` amounts are base-currency major units (GBP);
``*_quote_unit`` prices are converted back to the instrument's quote unit.
"""

from __future__ import annotations

import calendar
import json
import shutil
import tempfile
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence, Union

from uk_trading.domain.errors import (
    ApprovalExpired,
    CapabilityUnsupported,
    IntegrationFailure,
    MissingFX,
    MissingMarketData,
    ValidationFailure,
)
from uk_trading.domain.hashing import file_sha256
from uk_trading.domain.models import (
    AdapterEvidence,
    AssetClass,
    FXRate,
    Instrument,
    Order,
    OrderLeg,
    OrderType,
    Quote,
    RoutingEnvelope,
    Side,
)
from uk_trading.domain.money import major_currency, to_decimal, to_major, to_quote_unit
from uk_trading.integrations.base import TRANSPORT_SUBPROCESS, IntegrationAdapter
from uk_trading.integrations.process import run_bounded

OrderLike = Union[OrderLeg, Order]

ROUTER_ID_KEY = "router"
SUPPORTED_CURRENCIES = ("GBP", "GBX", "EUR", "USD")
SUPPORTED_TIME_IN_FORCE = ("IOC", "FOK", "LIMIT")

REASON_OUTSIDE_ENVELOPE = "OUTSIDE_APPROVED_ENVELOPE"
REASON_UNKNOWN_VENUE = "VENUE_UNKNOWN_TO_ROUTER"
REASON_ASSET_CLASS = "ASSET_CLASS_UNSUPPORTED_BY_VENUE"
REASON_ORDER_TYPE = "ORDER_TYPE_UNSUPPORTED_BY_VENUE"
REASON_NO_FILL = "ROUTER_PRODUCED_NO_FILL"
REASON_MAX_NOTIONAL = "EXCEEDS_ENVELOPE_MAX_NOTIONAL"
REASON_MAX_COST = "EXCEEDS_ENVELOPE_MAX_COST"

_SIX_DP = Decimal("0.000001")
_STRATEGIES = ("smart_net_price", "naive_best_price", "single_primary_venue")


def _fixed6(value: Decimal, field: str) -> str:
    """Exact 6-decimal string (the router's ``Fixed6``); refuses to round."""
    quantized = value.quantize(_SIX_DP)
    if quantized != value:
        raise ValidationFailure(f"{field}: more than six decimal places cannot be represented by the router")
    return format(quantized, "f")


def _whole(value: Decimal, field: str) -> int:
    if value != value.to_integral_value() or value <= 0:
        raise ValidationFailure(f"{field}: the router needs a positive whole number")
    return int(value)


def _epoch_ns(moment: datetime) -> int:
    utc = moment.astimezone(timezone.utc)
    return calendar.timegm(utc.utctimetuple()) * 1_000_000_000 + utc.microsecond * 1_000


class SmartRouterAdapter(IntegrationAdapter):
    project_number = 29
    project_dir = "multi-asset-smart-order-router"
    capability = "SmartRouterAdapter"
    responsibility = "Eligible simulated venue ranking"
    language = "rust"
    transport = TRANSPORT_SUBPROCESS
    required_proof = "compare routes, reject unsupported venues, report chosen cost"
    operations = ["plan_route", "venue_reference", "replay_fixture_scenario"]
    limitations = [
        "flagship quotes carry no depth: unless per-venue quotes/sizes are supplied, the same top-of-book is "
        "assumed on every candidate venue with displayed size equal to the order quantity",
        "the supplied quote is treated as the router's current book (stamped 1 ms before the order); quote "
        "freshness is enforced by the policy gate, not here",
        "venue fees, latency and capabilities are the sibling's synthetic reference data (fixtures/venues.json)",
        "the CLI report does not expose the router's skip reasons; ineligibility reasons are classified by the "
        "adapter from the venue reference data after the router produced no fill",
        "all-in cost = router gross + variable taker/clearing fees + ticket fee in the base currency; the "
        "router's latency penalty only influences its ranking",
        "instruments are mapped to the router's four asset classes (UK_EQUITY, EU_EQUITY, GOVT_BOND, FX_SPOT); "
        "quantities and lot sizes must be whole numbers; currencies limited to GBP/GBX/EUR/USD",
        "routing is simulated IOC liquidity taking against a synthetic book, not evidence of venue connectivity",
    ]

    # -- sibling reference data ---------------------------------------------

    def _binary(self) -> Path:
        return self.project_path / "target" / "release" / "masor-cli"

    def _venues(self) -> dict[str, dict[str, Any]]:
        path = self.fixture_path("fixtures", "venues.json")
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise IntegrationFailure("sibling venue reference is not valid JSON") from exc
        return {str(row["venue_id"]): row for row in rows}

    def _instrument_template(self, router_class: str) -> dict[str, Any]:
        rows = json.loads(self.fixture_path("fixtures", "instruments.json").read_text(encoding="utf-8"))
        for row in rows:
            if row.get("asset_class") == router_class:
                return dict(row)
        raise CapabilityUnsupported(f"the router has no reference instrument for asset class {router_class}")

    def venue_reference(self) -> dict[str, Any]:
        """The sibling's venue capability/fee registry and fixture instrument coverage."""
        venues = self._venues()
        instruments = json.loads(self.fixture_path("fixtures", "instruments.json").read_text(encoding="utf-8"))
        return {
            "venues": {
                venue_id: {
                    "name": row["name"],
                    "supported_assets": list(row["supported_assets"]),
                    "supported_order_types": list(row["supported_order_types"]),
                    "fee_schedule": dict(row["fee_schedule"]),
                    "one_way_latency_us": row["one_way_latency_us"],
                }
                for venue_id, row in sorted(venues.items())
            },
            "fixture_instruments": {
                row["id"]: {
                    "asset_class": row["asset_class"],
                    "quote_ccy": row["default_quote_ccy"],
                    "primary_venue": row["primary_venue"],
                    "eligible_venues": list(row["eligible_venues"]),
                }
                for row in instruments
            },
            "venue_reference_sha256": file_sha256(self.fixture_path("fixtures", "venues.json")),
            "instrument_reference_sha256": file_sha256(self.fixture_path("fixtures", "instruments.json")),
        }

    # -- validation and translation ------------------------------------------

    @staticmethod
    def _router_asset_class(instrument: Instrument) -> str:
        if instrument.asset_class == AssetClass.EQUITY and instrument.settlement_currency == "GBP":
            return "UK_EQUITY"
        if instrument.asset_class == AssetClass.EQUITY and instrument.settlement_currency == "EUR":
            return "EU_EQUITY"
        if instrument.asset_class == AssetClass.GILT:
            return "GOVT_BOND"
        if instrument.asset_class == AssetClass.FX:
            return "FX_SPOT"
        raise CapabilityUnsupported(
            "the smart order router does not model this product",
            details={
                "asset_class": instrument.asset_class.value,
                "settlement_currency": instrument.settlement_currency,
            },
        )

    def _run(self, fixtures_dir: Path, report_path: Path, timeout_seconds: float) -> dict[str, Any]:
        argv = [
            str(self._binary()),
            "demo",
            "--config",
            str(self.fixture_path("configs", "default_router.json")),
            "--fixtures",
            str(fixtures_dir),
            "--json-out",
            str(report_path),
        ]
        run_bounded(
            argv,
            cwd=self.project_path,
            allowed_root=self.project_path,
            timeout_seconds=timeout_seconds,
            max_output_bytes=self.settings.subprocess_max_output_bytes,
        )
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"), parse_float=Decimal)
        except (OSError, json.JSONDecodeError, InvalidOperation) as exc:
            raise IntegrationFailure("router did not produce a readable JSON report") from exc
        if not isinstance(report, dict) or any(key not in report for key in _STRATEGIES):
            raise IntegrationFailure("router JSON report is missing a strategy section")
        return report

    @staticmethod
    def _parent(report: Mapping[str, Any], strategy: str, parent_id: str) -> dict[str, Any]:
        for parent in report[strategy].get("parents", []):
            if parent.get("parent_id") == parent_id:
                return dict(parent)
        raise IntegrationFailure(f"router report has no parent {parent_id} for {strategy}")

    def _economics(self, parent: Mapping[str, Any], quantity: int, unit: str, base: str) -> dict[str, Any]:
        filled = Decimal(parent["filled_qty"])
        avg_net = parent.get("avg_net_price_rep")
        convertible = major_currency(unit) == base
        return {
            "router_state": str(parent["state"]),
            "fill_quantity": filled,
            "fully_filled": filled == quantity,
            "child_orders": int(parent["child_count"]),
            "gross_notional_base": Decimal(parent["total_gross_rep"]),
            "fees_base": Decimal(parent["total_fees_rep"]),
            "net_notional_base": Decimal(parent["total_net_notional_rep"]),
            "avg_net_price_base": Decimal(avg_net) if avg_net is not None else None,
            "avg_net_price_quote_unit": (
                to_quote_unit(Decimal(avg_net), unit) if avg_net is not None and convertible else None
            ),
            "arrival_mid_base": (
                Decimal(parent["arrival_mid_rep"]) if parent.get("arrival_mid_rep") is not None else None
            ),
            "implementation_shortfall_bps": (
                Decimal(parent["impl_shortfall_bps"]) if parent.get("impl_shortfall_bps") is not None else None
            ),
        }

    # -- operations ---------------------------------------------------------

    def plan_route(
        self,
        order: OrderLike,
        instrument: Instrument,
        quote: Optional[Quote],
        envelope: RoutingEnvelope,
        *,
        now: datetime,
        venue_quotes: Optional[Mapping[str, Quote]] = None,
        displayed_quantity: Optional[Mapping[str, Decimal]] = None,
        fx_rates: Optional[Sequence[FXRate]] = None,
        primary_venue: Optional[str] = None,
        time_in_force: str = "IOC",
        timeout_seconds: Optional[float] = None,
    ) -> dict[str, Any]:
        """Cost every candidate venue with the router and choose inside the approved envelope.

        ``quote`` is the consolidated top of book; ``venue_quotes`` optionally
        overrides it per venue and ``displayed_quantity`` gives the size at the
        touch per venue (default: the order quantity). Raises
        ``CapabilityUnsupported`` when no venue in the envelope can execute.
        """
        # ---- validation: everything below runs before any process is spawned ----
        if not isinstance(order, (OrderLeg, Order)) or not isinstance(instrument, Instrument):
            raise ValidationFailure("plan_route needs a flagship OrderLeg/Order and its Instrument")
        if not isinstance(envelope, RoutingEnvelope):
            raise ValidationFailure("plan_route needs the approved RoutingEnvelope")
        if not isinstance(now, datetime) or now.tzinfo is None:
            raise ValidationFailure("now must be a timezone-aware datetime")
        if order.instrument_id != instrument.instrument_id:
            raise ValidationFailure("order and instrument refer to different instruments")
        if order.quote_unit != instrument.quote_unit:
            raise ValidationFailure("order quote unit does not match the instrument")
        if time_in_force not in SUPPORTED_TIME_IN_FORCE:
            raise ValidationFailure(
                f"time_in_force must be one of {', '.join(SUPPORTED_TIME_IN_FORCE)}",
                details={"time_in_force": str(time_in_force)},
            )
        timeout = self.settings.subprocess_timeout_seconds if timeout_seconds is None else timeout_seconds
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 900:
            raise ValidationFailure("timeout_seconds must be within (0, 900]")
        base = self.settings.base_currency.upper()
        unit = instrument.quote_unit
        if base not in SUPPORTED_CURRENCIES or unit not in SUPPORTED_CURRENCIES:
            raise CapabilityUnsupported(
                "the router supports GBP, GBX, EUR and USD only", details={"quote_unit": unit, "base": base}
            )
        if instrument.multiplier != 1:
            raise CapabilityUnsupported("the router models unit-multiplier instruments only")
        router_class = self._router_asset_class(instrument)
        router_id = instrument.venue_ids.get(ROUTER_ID_KEY)
        if not router_id or not str(router_id).strip():
            raise CapabilityUnsupported(
                f"instrument has no venue_ids[{ROUTER_ID_KEY!r}] router identifier",
                details={"instrument_id": instrument.instrument_id},
            )
        router_id = str(router_id).strip()
        quantity = _whole(order.quantity, "order.quantity")
        lot_size = _whole(instrument.lot_size, "instrument.lot_size")
        tick_size = _fixed6(instrument.tick_size, "instrument.tick_size")

        if now >= envelope.expires_at:
            raise ApprovalExpired(
                "routing envelope has expired; a new proposal and approval are required",
                details={"expires_at": envelope.expires_at.isoformat()},
            )
        if not envelope.eligible_venues:
            raise CapabilityUnsupported("routing envelope lists no eligible venues")
        if order.quantity > envelope.max_quantity:
            raise ValidationFailure(
                "order quantity exceeds the approved routing envelope",
                details={"quantity": str(order.quantity), "max_quantity": str(envelope.max_quantity)},
            )
        limit_price = order.limit_price if order.order_type == OrderType.LIMIT else None
        bound = envelope.limit_price_bound
        if limit_price is not None and bound is not None:
            if (order.side == Side.BUY and limit_price > bound) or (order.side == Side.SELL and limit_price < bound):
                raise ValidationFailure(
                    "limit price is outside the approved envelope bound",
                    details={"limit_price": str(limit_price), "limit_price_bound": str(bound)},
                )
        effective_limit = limit_price if limit_price is not None else bound
        if effective_limit is not None and effective_limit <= 0:
            raise ValidationFailure("limit price must be positive")
        router_limit = (
            _fixed6(to_major(effective_limit, unit), "limit price") if effective_limit is not None else None
        )
        if router_limit is not None and major_currency(unit) != base:
            raise CapabilityUnsupported(
                "the router takes the limit in the reporting currency; a foreign-currency limit needs FX conversion "
                "the adapter does not perform",
                details={"quote_unit": unit, "base": base},
            )

        venues = self._venues()
        envelope_venues = sorted({str(v).strip() for v in envelope.eligible_venues if str(v).strip()})
        costable = [v for v in envelope_venues if v in venues]
        quotes_by_venue: dict[str, Quote] = {}
        sizes_by_venue: dict[str, int] = {}
        for venue_id in costable:
            venue_quote = (venue_quotes or {}).get(venue_id, quote)
            if venue_quote is None or venue_quote.bid is None or venue_quote.ask is None:
                raise MissingMarketData(
                    "a two-sided quote is required to build the router book",
                    details={"venue_id": venue_id, "instrument_id": instrument.instrument_id},
                )
            if venue_quote.instrument_id != instrument.instrument_id or venue_quote.quote_unit != unit:
                raise ValidationFailure("quote does not match the instrument", details={"venue_id": venue_id})
            if venue_quote.bid <= 0:
                raise ValidationFailure("quote bid must be positive", details={"venue_id": venue_id})
            quotes_by_venue[venue_id] = venue_quote
            size = (displayed_quantity or {}).get(venue_id)
            sizes_by_venue[venue_id] = quantity if size is None else _whole(
                to_decimal(size, field=f"displayed_quantity[{venue_id}]"), f"displayed_quantity[{venue_id}]"
            )
        for key in list(venue_quotes or {}) + list(displayed_quantity or {}):
            if key not in envelope_venues:
                raise ValidationFailure(
                    "per-venue market data supplied for a venue outside the approved envelope",
                    details={"venue_id": str(key)},
                )

        fx_events = self._fx_events(fx_rates)
        needed = {major_currency(unit)} | {
            str(venues[v]["fee_schedule"]["fee_ccy"]) for v in costable if router_class in venues[v]["supported_assets"]
        }
        covered = {base} | {pair for event in fx_events for pair in (event["base"], event["quote"])}
        missing_fx = sorted(ccy for ccy in needed if ccy != base and ccy not in covered)
        if missing_fx:
            raise MissingFX(
                f"FX rates to {base} are required for {', '.join(missing_fx)}",
                details={"missing": missing_fx, "base": base},
            )
        if primary_venue is not None and primary_venue not in envelope_venues:
            raise ValidationFailure("primary_venue must be inside the approved envelope")

        template = self._instrument_template(router_class)
        parent_id = f"P-{(order.order_id if isinstance(order, Order) else order.leg_id)}"
        parent_ns = _epoch_ns(now)
        parent_event: dict[str, Any] = {
            "timestamp_ns": parent_ns,
            "type": "PARENT_ORDER",
            "parent_id": parent_id,
            "correlation_id": order.correlation_id if isinstance(order, Order) else parent_id,
            "instrument": router_id,
            "side": order.side.value,
            "target_qty": quantity,
            "reporting_ccy": base,
            "order_type": time_in_force,
        }
        if router_limit is not None:
            parent_event["limit_price"] = router_limit

        def book_event(venue_id: str, seq_ns: int) -> dict[str, Any]:
            venue_quote = quotes_by_venue[venue_id]
            assert venue_quote.bid is not None and venue_quote.ask is not None
            size = sizes_by_venue[venue_id]
            return {
                "timestamp_ns": seq_ns,
                "type": "BOOK_SNAPSHOT",
                "venue": venue_id,
                "instrument": router_id,
                "seq": 1,
                "bids": [{"price": _fixed6(venue_quote.bid, "quote.bid"), "qty": size}],
                "asks": [{"price": _fixed6(venue_quote.ask, "quote.ask"), "qty": size}],
            }

        def instrument_row(eligible: Sequence[str], primary: str) -> dict[str, Any]:
            return {
                "id": router_id,
                "isin": str(template["isin"]) if template["id"] == router_id else f"SYNTHETIC-{router_id}",
                "asset_class": router_class,
                "default_quote_ccy": unit,
                "settlement_ccy": instrument.settlement_currency,
                "tick_size": tick_size,
                "lot_size": lot_size,
                "min_order_qty": int(template["min_order_qty"]),
                "min_notional": str(template["min_notional"]),
                "buy_tax_bps": int(template["buy_tax_bps"]),
                "primary_venue": primary,
                "eligible_venues": list(eligible),
            }

        # ---- bounded router runs ----
        workdir = Path(tempfile.mkdtemp(prefix="uk-trading-router-"))
        runs = 0
        try:
            def run(eligible: Sequence[str], primary: str, label: str) -> dict[str, Any]:
                fixtures_dir = workdir / label
                fixtures_dir.mkdir()
                (fixtures_dir / "venues.json").write_text(
                    json.dumps([venues[v] for v in eligible], sort_keys=True), encoding="utf-8"
                )
                (fixtures_dir / "instruments.json").write_text(
                    json.dumps([instrument_row(eligible, primary)], sort_keys=True), encoding="utf-8"
                )
                events = [dict(event, timestamp_ns=parent_ns - 2_000_000) for event in fx_events]
                events += [book_event(v, parent_ns - 1_000_000) for v in eligible]
                events.append(parent_event)
                (fixtures_dir / "scenario_events.jsonl").write_text(
                    "".join(json.dumps(event, sort_keys=True) + "\n" for event in events), encoding="utf-8"
                )
                return self._run(fixtures_dir, fixtures_dir / "report.json", float(timeout))

            candidates: list[dict[str, Any]] = []
            for venue_id in sorted(set(envelope_venues) | set(venues)):
                row = venues.get(venue_id)
                candidate: dict[str, Any] = {
                    "venue_id": venue_id,
                    "in_envelope": venue_id in envelope_venues,
                    "known_to_router": row is not None,
                    "eligible": False,
                    "reason": None,
                    "reason_detail": None,
                }
                if row is not None:
                    candidate["fee_schedule"] = dict(row["fee_schedule"])
                    candidate["one_way_latency_us"] = row["one_way_latency_us"]
                if venue_id not in envelope_venues:
                    candidate["reason"] = REASON_OUTSIDE_ENVELOPE
                    candidate["reason_detail"] = "venue is not in the approved routing envelope; not costed"
                elif row is None:
                    candidate["reason"] = REASON_UNKNOWN_VENUE
                    candidate["reason_detail"] = "venue is not in the router's venue registry"
                else:
                    report = run([venue_id], venue_id, f"venue-{len(candidates)}")
                    runs += 1
                    economics = self._economics(self._parent(report, "smart_net_price", parent_id), quantity, unit, base)
                    candidate.update(economics)
                    if economics["fill_quantity"] <= 0:
                        if router_class not in row["supported_assets"]:
                            candidate["reason"] = REASON_ASSET_CLASS
                            candidate["reason_detail"] = f"venue does not support {router_class}"
                        elif time_in_force not in row["supported_order_types"]:
                            candidate["reason"] = REASON_ORDER_TYPE
                            candidate["reason_detail"] = f"venue does not support {time_in_force} orders"
                        else:
                            candidate["reason"] = REASON_NO_FILL
                            candidate["reason_detail"] = (
                                f"router state {economics['router_state']}: no executable liquidity within the "
                                "limit, or a router risk control rejected the order"
                            )
                    elif economics["gross_notional_base"] > envelope.max_notional_base:
                        candidate["reason"] = REASON_MAX_NOTIONAL
                        candidate["reason_detail"] = "routed notional exceeds the envelope's max_notional_base"
                    elif economics["fees_base"] > envelope.max_cost_base:
                        candidate["reason"] = REASON_MAX_COST
                        candidate["reason_detail"] = "estimated fees exceed the envelope's max_cost_base"
                    else:
                        candidate["eligible"] = True
                candidates.append(candidate)

            eligible = [c for c in candidates if c["eligible"]]
            if not eligible:
                raise CapabilityUnsupported(
                    "no venue in the approved routing envelope can execute this order; a new proposal and "
                    "approval are required",
                    details={
                        "instrument_id": instrument.instrument_id,
                        "envelope_venues": envelope_venues,
                        "reasons": {c["venue_id"]: c["reason"] for c in candidates if c["in_envelope"]},
                    },
                )
            eligible_ids = [c["venue_id"] for c in eligible]
            if primary_venue is not None and primary_venue in eligible_ids:
                primary = primary_venue
            elif str(template["primary_venue"]) in eligible_ids:
                primary = str(template["primary_venue"])
            else:
                primary = eligible_ids[0]
            final = run(eligible_ids, primary, "smart")
            runs += 1
        finally:
            shutil.rmtree(workdir, ignore_errors=True)

        smart_parent = self._parent(final, "smart_net_price", parent_id)
        smart = self._economics(smart_parent, quantity, unit, base)
        allocations = [
            {
                "venue_id": str(split["venue"]),
                "quantity": Decimal(split["filled_qty"]),
                "child_orders": int(split["child_count"]),
                "gross_notional_base": Decimal(split["gross_rep"]),
                "fees_base": Decimal(split["fees_rep"]),
            }
            for split in smart_parent.get("venue_splits", [])
            if Decimal(split["filled_qty"]) > 0
        ]

        def rank(candidate: Mapping[str, Any]) -> tuple[Decimal, Decimal, str]:
            price = candidate["avg_net_price_base"]
            signed = price if order.side == Side.BUY else -price
            return (-candidate["fill_quantity"], signed, candidate["venue_id"])

        best_single = sorted(eligible, key=rank)[0]
        if len(allocations) == 1 and smart["fully_filled"]:
            chosen = next(c for c in eligible if c["venue_id"] == allocations[0]["venue_id"])
            basis = "smart router allocated the whole order to one venue"
        else:
            chosen = best_single
            basis = (
                "best single venue by router all-in net price (largest fill first); the smart router "
                "recommends the split in 'allocations'"
            )
        cost_keys = (
            "router_state", "fill_quantity", "fully_filled", "gross_notional_base", "fees_base",
            "net_notional_base", "avg_net_price_base", "avg_net_price_quote_unit",
            "arrival_mid_base", "implementation_shortfall_bps",
        )
        baseline = {
            name: self._economics(self._parent(final, name, parent_id), quantity, unit, base) for name in _STRATEGIES
        }
        single = baseline["single_primary_venue"]
        saving: Optional[Decimal] = None
        if smart["fully_filled"] and single["fully_filled"]:
            difference = single["net_notional_base"] - smart["net_notional_base"]
            saving = difference if order.side == Side.BUY else -difference
        return {
            "order_ref": order.order_id if isinstance(order, Order) else order.leg_id,
            "instrument_id": instrument.instrument_id,
            "router_instrument_id": router_id,
            "router_asset_class": router_class,
            "side": order.side.value,
            "quantity": order.quantity,
            "limit_price_quote_unit": effective_limit,
            "quote_unit": unit,
            "base_currency": base,
            "time_in_force": time_in_force,
            "candidates": candidates,
            "eligible_venues": eligible_ids,
            "chosen_venue": chosen["venue_id"],
            "selection_basis": basis,
            "chosen": {key: chosen[key] for key in cost_keys},
            "best_single_venue": best_single["venue_id"],
            "split_recommended": len(allocations) > 1,
            "allocations": allocations,
            "smart_route": smart,
            "baseline": {
                "primary_venue": primary,
                "strategies": baseline,
                "smart_saving_vs_single_primary_base": saving,
            },
            "envelope": {
                "eligible_venues": envelope_venues,
                "max_quantity": envelope.max_quantity,
                "max_notional_base": envelope.max_notional_base,
                "max_cost_base": envelope.max_cost_base,
                "limit_price_bound": envelope.limit_price_bound,
                "expires_at": envelope.expires_at,
            },
            "inputs": {
                "book_source": "flagship quote (top of book) replicated per venue unless venue_quotes were supplied",
                "book_timestamp": now,
                "displayed_quantity": {venue: Decimal(size) for venue, size in sorted(sizes_by_venue.items())},
                "per_venue_quotes_supplied": sorted((venue_quotes or {}).keys()),
                "router_config_sha256": file_sha256(self.fixture_path("configs", "default_router.json")),
                "venue_reference_sha256": file_sha256(self.fixture_path("fixtures", "venues.json")),
                "instrument_template": str(template["id"]),
            },
            "router": {
                "command": "masor-cli demo --config configs/default_router.json --fixtures <temp> --json-out <temp>",
                "config_version": str(final.get("config_version")),
                "bounded_runs": runs,
            },
            "limitations": list(self.limitations),
        }

    @staticmethod
    def _fx_events(fx_rates: Optional[Sequence[FXRate]]) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        for rate in fx_rates or []:
            if not isinstance(rate, FXRate):
                raise ValidationFailure("fx_rates must be flagship FXRate objects")
            if rate.base not in SUPPORTED_CURRENCIES or rate.quote not in SUPPORTED_CURRENCIES:
                raise CapabilityUnsupported(
                    "the router supports GBP, GBX, EUR and USD only", details={"pair": f"{rate.base}/{rate.quote}"}
                )
            events.append(
                {
                    "type": "FX_UPDATE",
                    "base": rate.base,
                    "quote": rate.quote,
                    "bid": _fixed6(rate.bid if rate.bid is not None else rate.mid, "fx bid"),
                    "ask": _fixed6(rate.ask if rate.ask is not None else rate.mid, "fx ask"),
                }
            )
        return events

    def replay_fixture_scenario(self, *, timeout_seconds: Optional[float] = None) -> dict[str, Any]:
        """Run the sibling's own scenario (fixtures/scenario_events.jsonl) and return its baseline study."""
        timeout = self.settings.subprocess_timeout_seconds if timeout_seconds is None else timeout_seconds
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 900:
            raise ValidationFailure("timeout_seconds must be within (0, 900]")
        fixtures_dir = self.fixture_path("fixtures")
        metadata = json.loads(self.fixture_path("fixtures", "metadata.json").read_text(encoding="utf-8"))
        workdir = Path(tempfile.mkdtemp(prefix="uk-trading-router-"))
        try:
            report = self._run(fixtures_dir, workdir / "report.json", float(timeout))
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        strategies: dict[str, Any] = {}
        for name in _STRATEGIES:
            section = report[name]
            strategies[name] = {
                "total_target_qty": Decimal(section["total_target_qty"]),
                "total_filled_qty": Decimal(section["total_filled_qty"]),
                "total_fees_base": Decimal(section["total_fees_rep"]),
                "avg_implementation_shortfall_bps": Decimal(section["avg_impl_shortfall_bps"]),
                "parents": {
                    str(parent["parent_id"]): {
                        "instrument": str(parent["instrument"]),
                        "state": str(parent["state"]),
                        "filled_qty": Decimal(parent["filled_qty"]),
                        "avg_net_price_base": (
                            Decimal(parent["avg_net_price_rep"]) if parent.get("avg_net_price_rep") is not None else None
                        ),
                        "fees_base": Decimal(parent["total_fees_rep"]),
                        "venues": {
                            str(split["venue"]): Decimal(split["filled_qty"]) for split in parent.get("venue_splits", [])
                        },
                    }
                    for parent in section.get("parents", [])
                },
            }
        return {
            "fixture": "fixtures/scenario_events.jsonl",
            "fixture_as_of": str(metadata.get("as_of_utc")),
            "fixture_revision": str(metadata.get("revision")),
            "fixture_sha256": file_sha256(self.fixture_path("fixtures", "scenario_events.jsonl")),
            "config_version": str(report.get("config_version")),
            "reporting_currency": "GBP",
            "strategies": strategies,
        }

    # -- self check ---------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        replay = self.replay_fixture_scenario()
        smart = replay["strategies"]["smart_net_price"]["parents"]["P-UK-001"]
        single = replay["strategies"]["single_primary_venue"]["parents"]["P-UK-001"]
        if smart["filled_qty"] != Decimal("10000") or set(smart["venues"]) != {"CHIX", "TRQX", "XLON"}:
            raise IntegrationFailure("router self-check: fixture AZN.L parent was not routed across the UK venues")
        if not smart["avg_net_price_base"] < single["avg_net_price_base"]:
            raise IntegrationFailure("router self-check: smart route is not cheaper than the single-venue baseline")
        summary = {
            "fixture_as_of": replay["fixture_as_of"],
            "fixture_sha256": replay["fixture_sha256"],
            "config_version": replay["config_version"],
            "azn_buy_10000": {
                "smart_venues": {venue: str(qty) for venue, qty in sorted(smart["venues"].items())},
                "smart_avg_net_price_gbp": str(smart["avg_net_price_base"]),
                "smart_fees_gbp": str(smart["fees_base"]),
                "single_primary_avg_net_price_gbp": str(single["avg_net_price_base"]),
                "single_primary_fees_gbp": str(single["fees_base"]),
            },
            "avg_implementation_shortfall_bps": {
                name: str(replay["strategies"][name]["avg_implementation_shortfall_bps"]) for name in _STRATEGIES
            },
            "venues_in_reference": sorted(self._venues()),
        }
        return self.evidence(
            invoked=[
                "target/release/masor-cli demo --config configs/default_router.json --fixtures fixtures "
                "--json-out <temp>/report.json (via run_bounded)",
            ],
            summary=summary,
        )
