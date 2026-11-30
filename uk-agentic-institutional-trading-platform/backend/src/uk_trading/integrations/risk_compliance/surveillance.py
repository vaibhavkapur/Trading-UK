"""Project 30 adapter: order-lifecycle surveillance review flags.

Sibling: ``institutional-market-surveillance-engine`` (package ``surveillance_engine``).

Flagship-normalised order lifecycle events are translated into the sibling's
raw event dictionaries and replayed through ``SurveillanceEngine.replay`` (no
repository, no audit sink), which runs the sibling's real ingestion,
de-duplication, detectors (IND-UCR-01 unusual cancellation ratio, IND-PST-02
potential self-trading, IND-LAY-03 layering-like pattern), scoring and case
builder. Sibling cases are mapped onto the flagship ``SurveillanceCase``.

Cases are review flags for a human reviewer. They are never findings of
misconduct; the model's disclaimer is kept and the sibling's own disclaimer is
carried in ``summary``.

Units: the sibling rejects minor units (GBX). Prices are converted to the major
currency with ``uk_trading.domain.money.to_major`` before ingestion, so every
event must state its ``quote_unit``.
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Mapping, Optional, Sequence

from surveillance_engine.adapters.fixtures_loader import (
    load_json_file,
    load_jsonl_events,
    load_market_snapshots,
)
from surveillance_engine.application.engine import ReplayResult, SurveillanceEngine
from surveillance_engine.domain.models import (
    INDICATOR_DISCLAIMER,
    PRICE_QUANTUM,
    IndicatorType,
    MarketSnapshot,
)
from surveillance_engine.domain.models import CaseStatus as SiblingCaseStatus
from surveillance_engine.domain.models import SurveillanceCase as SiblingCase
from surveillance_engine.domain.models import to_decimal as sibling_decimal

from uk_trading.domain.errors import IntegrationFailure, ValidationFailure
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import AdapterEvidence, CaseStatus, SurveillanceCase
from uk_trading.domain.money import major_currency, to_decimal, to_major
from uk_trading.integrations.base import IntegrationAdapter

# Flagship lifecycle vocabulary -> sibling EventType. Sibling-native names are accepted too.
EVENT_TYPES: dict[str, str] = {
    "ORDER_PLACED": "NEW_ORDER",
    "ORDER_ACKNOWLEDGED": "ACK",
    "ORDER_AMENDED": "REPLACE",
    "ORDER_CANCELLED": "CANCEL",
    "ORDER_PARTIALLY_FILLED": "PARTIAL_FILL",
    "ORDER_FILLED": "FILL",
    "ORDER_REJECTED": "REJECT",
    "ORDER_EXPIRED": "EXPIRE",
    "NEW_ORDER": "NEW_ORDER",
    "ACK": "ACK",
    "REPLACE": "REPLACE",
    "CANCEL": "CANCEL",
    "PARTIAL_FILL": "PARTIAL_FILL",
    "FILL": "FILL",
    "REJECT": "REJECT",
    "EXPIRE": "EXPIRE",
}
_FILL_TYPES = ("PARTIAL_FILL", "FILL")

REQUIRED_EVENT_KEYS = (
    "event_id",
    "event_type",
    "order_id",
    "account_id",
    "instrument_id",
    "venue_id",
    "side",
    "quantity",
    "price",
    "quote_unit",
    "timestamp",
)
OPTIONAL_EVENT_KEYS = (
    "sequence",
    "received_at",
    "exec_id",
    "counterparty_order_id",
    "trader_id",
    "beneficial_owner_id",
    "desk_id",
    "algo_id",
    "participant_role",
    "cancel_reason",
    "correlation_id",
)
CONTEXT_KEYS = (
    "instrument_id",
    "timestamp",
    "bid",
    "ask",
    "quote_unit",
    "volatility_bps",
    "spread_bps",
    "market_state",
    "news_flag",
)

DEFAULT_REFERENCE_SCENARIO = "TRN-S07-ANOM-LAY"
_TEN_THOUSAND = Decimal("10000")


def _timestamp(value: Any, field: str) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise ValidationFailure(f"{field}: naive datetime is not accepted")
        return value.astimezone(timezone.utc)
    if isinstance(value, str) and value.strip():
        text = value.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise ValidationFailure(f"{field}: {value!r} is not an ISO-8601 timestamp") from exc
        if parsed.tzinfo is None:
            raise ValidationFailure(f"{field}: timestamp must carry a UTC offset")
        return parsed.astimezone(timezone.utc)
    raise ValidationFailure(f"{field}: a timezone-aware timestamp is required")


def _sibling_ts(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _text(event: Mapping[str, Any], key: str, index: int) -> str:
    value = event.get(key)
    if value is None or not str(value).strip():
        raise ValidationFailure(f"events[{index}].{key} is required")
    return str(value).strip()


class SurveillanceAdapter(IntegrationAdapter):
    project_number = 30
    project_dir = "institutional-market-surveillance-engine"
    capability = "SurveillanceAdapter"
    responsibility = "Order lifecycle review and case creation"
    required_proof = "replay a synthetic indicator and produce a reviewable case"
    operations = ["analyse_events", "ingestion_report", "replay_reference_scenario", "describe_indicators"]
    limitations = [
        "three sibling indicators only: IND-UCR-01, IND-PST-02, IND-LAY-03 (order-flow patterns, no cross-market or news logic)",
        "detection is batch replay over the supplied events; the flagship owns case storage and review workflow",
        "without market_context the sibling lowers confidence (market_context_missing) and cannot apply its "
        "volatility/auction benign-context suppression",
        "prices are converted to major currency units and quantised to 0.0001 by the sibling",
        "fill events need an exec_id so the sibling's semantic de-duplication cannot merge distinct fills",
        "cases are review flags only; the sibling never classifies an alert as proven misconduct",
    ]

    # -- sibling configuration ---------------------------------------------

    def _config(self) -> dict[str, Any]:
        return load_json_file(self.fixture_path("configs", "surveillance_config_v1.json"))

    # -- translation --------------------------------------------------------

    @staticmethod
    def _translate_event(event: Mapping[str, Any], index: int) -> tuple[dict[str, Any], str]:
        if not isinstance(event, Mapping):
            raise ValidationFailure(f"events[{index}] must be a mapping")
        unknown = sorted(set(event) - set(REQUIRED_EVENT_KEYS) - set(OPTIONAL_EVENT_KEYS))
        if unknown:
            raise ValidationFailure(
                f"events[{index}] has unsupported keys (personal data must never be sent to surveillance)",
                details={"unknown_keys": unknown},
            )
        kind = _text(event, "event_type", index).upper()
        if kind not in EVENT_TYPES:
            raise ValidationFailure(f"events[{index}].event_type {kind!r} is not a supported lifecycle event")
        sibling_type = EVENT_TYPES[kind]
        side = _text(event, "side", index).upper()
        if side not in ("BUY", "SELL"):
            raise ValidationFailure(f"events[{index}].side must be BUY or SELL")
        unit = _text(event, "quote_unit", index)
        quantity = to_decimal(event.get("quantity"), field=f"events[{index}].quantity")
        price = to_decimal(event.get("price"), field=f"events[{index}].price")
        if quantity < 0 or price < 0:
            raise ValidationFailure(f"events[{index}]: quantity and price must be non-negative")
        occurred = _timestamp(event.get("timestamp"), f"events[{index}].timestamp")
        received = (
            _timestamp(event["received_at"], f"events[{index}].received_at")
            if event.get("received_at") is not None
            else occurred
        )
        sequence = event.get("sequence", 0)
        if isinstance(sequence, bool) or not isinstance(sequence, int) or sequence < 0:
            raise ValidationFailure(f"events[{index}].sequence must be a non-negative integer")
        exec_id = event.get("exec_id")
        if sibling_type in _FILL_TYPES and (exec_id is None or not str(exec_id).strip()):
            raise ValidationFailure(f"events[{index}]: fill events require exec_id")
        instrument_id = _text(event, "instrument_id", index)

        def optional(key: str) -> Optional[str]:
            value = event.get(key)
            return str(value).strip() if value is not None and str(value).strip() else None

        raw = {
            "event_id": _text(event, "event_id", index),
            "correlation_id": optional("correlation_id") or f"corr-{_text(event, 'order_id', index)}",
            "event_ts_utc": _sibling_ts(occurred),
            "ingest_ts_utc": _sibling_ts(received),
            "venue": _text(event, "venue_id", index),
            "venue_seq": sequence,
            "instrument": instrument_id,
            "order_id": _text(event, "order_id", index),
            "event_type": sibling_type,
            "side": side,
            "quantity": str(quantity),
            # Minor units (GBX) are rejected by the sibling: convert to the major currency first.
            "price": str(to_major(price, unit)),
            "currency": major_currency(unit),
            "account_id": _text(event, "account_id", index),
            "trader_id": optional("trader_id"),
            "beneficial_owner_id": optional("beneficial_owner_id"),
            "desk_id": optional("desk_id"),
            "algo_id": optional("algo_id"),
            "participant_role": optional("participant_role") or "AGENCY",
            "counterparty_order_id": optional("counterparty_order_id"),
            "execution_id": optional("exec_id"),
            "cancel_reason": optional("cancel_reason"),
            "scenario_id": None,
            "source_system": "UK_TRADING_FLAGSHIP",
        }
        return raw, instrument_id

    @staticmethod
    def _translate_context(context: Optional[Sequence[Mapping[str, Any]]]) -> list[MarketSnapshot]:
        snapshots: list[MarketSnapshot] = []
        for index, item in enumerate(context or []):
            if not isinstance(item, Mapping):
                raise ValidationFailure(f"market_context[{index}] must be a mapping")
            unknown = sorted(set(item) - set(CONTEXT_KEYS))
            if unknown:
                raise ValidationFailure(f"market_context[{index}] has unknown keys", details={"unknown_keys": unknown})
            for key in ("instrument_id", "timestamp", "bid", "ask", "quote_unit", "volatility_bps"):
                if item.get(key) is None:
                    raise ValidationFailure(f"market_context[{index}].{key} is required")
            unit = str(item["quote_unit"])
            bid = to_major(to_decimal(item["bid"], field=f"market_context[{index}].bid"), unit)
            ask = to_major(to_decimal(item["ask"], field=f"market_context[{index}].ask"), unit)
            if bid <= 0 or ask < bid:
                raise ValidationFailure(f"market_context[{index}]: bid/ask must be positive and not crossed")
            mid = (bid + ask) / Decimal("2")
            spread_bps = (
                to_decimal(item["spread_bps"], field=f"market_context[{index}].spread_bps")
                if item.get("spread_bps") is not None
                else (ask - bid) / mid * _TEN_THOUSAND
            )
            snapshots.append(
                MarketSnapshot(
                    instrument=str(item["instrument_id"]).strip().upper(),
                    timestamp_utc=_timestamp(item["timestamp"], f"market_context[{index}].timestamp"),
                    bid_price=sibling_decimal(bid, PRICE_QUANTUM),
                    ask_price=sibling_decimal(ask, PRICE_QUANTUM),
                    mid_price=sibling_decimal(mid, PRICE_QUANTUM),
                    spread_bps=sibling_decimal(spread_bps, Decimal("0.01")),
                    volatility_bps=sibling_decimal(
                        to_decimal(item["volatility_bps"], field=f"market_context[{index}].volatility_bps"),
                        Decimal("0.01"),
                    ),
                    market_state=str(item.get("market_state") or "CONTINUOUS").upper(),
                    news_flag=bool(item.get("news_flag", False)),
                    currency=major_currency(unit),
                )
            )
        return snapshots

    def _replay(
        self,
        raw_events: Sequence[Any],
        snapshots: Sequence[MarketSnapshot],
        dataset_name: str,
        correlation_id: str,
    ) -> ReplayResult:
        try:
            engine = SurveillanceEngine(self._config())
            return engine.replay(
                raw_events=raw_events,
                market_snapshots=snapshots,
                dataset_name=dataset_name,
                correlation_id=correlation_id,
            )
        except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
            raise IntegrationFailure(f"sibling surveillance engine failed: {exc}") from exc

    @staticmethod
    def _to_case(case: SiblingCase, instrument_labels: Mapping[str, str]) -> SurveillanceCase:
        if case.status != SiblingCaseStatus.OPEN or not case.indicator_only:
            raise IntegrationFailure("sibling returned a case that is not an open indicator-only review flag")
        alert = case.alert
        instrument = instrument_labels.get(alert.instrument, alert.instrument)
        evidence_bundle = {
            "rule_id": alert.indicator_type.value,
            "rule_version": alert.config_version,
            "sibling_case_id": case.case_id,
            "sibling_evidence_digest_sha256": case.evidence_digest_sha256,
            "evidence_timeline": case.evidence_timeline,
            "market_context_timeline": case.market_context_timeline,
        }
        return SurveillanceCase(
            case_id=case.case_id,
            rule_id=alert.indicator_type.value,
            rule_version=alert.config_version,
            indicator=IndicatorType(alert.indicator_type).name,
            event_refs=list(alert.supporting_event_ids),
            evidence_hash=canonical_hash(evidence_bundle),
            status=CaseStatus.OPEN,
            created_at=case.created_ts_utc,
            summary={
                "severity": alert.severity.value,
                "score": alert.score,
                "confidence": alert.confidence,
                "entity_key": alert.entity_key,
                "instrument_id": instrument,
                "window_start": alert.window_start_utc,
                "window_end": alert.window_end_utc,
                "description": alert.summary,
                "metrics": dict(alert.metrics),
                "order_ids": list(alert.supporting_order_ids),
                "correlation_ids": list(alert.correlation_ids),
                "data_quality_notes": list(alert.data_quality_notes),
                "benign_context_notes": list(alert.benign_context_notes),
                "market_context_missing": alert.market_context.is_missing,
                "sibling_alert_id": alert.alert_id,
                "sibling_evidence_digest_sha256": case.evidence_digest_sha256,
                "evidence_event_count": len(case.evidence_timeline),
                "indicator_only": True,
                "sibling_disclaimer": case.classification_disclaimer,
                "price_unit": "major currency units (GBX converted to GBP before ingestion)",
            },
        )

    def _run(
        self,
        events: Sequence[Mapping[str, Any]],
        market_context: Optional[Sequence[Mapping[str, Any]]],
        correlation_id: str,
    ) -> tuple[ReplayResult, dict[str, str]]:
        if isinstance(events, (str, bytes)) or not isinstance(events, Sequence):
            raise ValidationFailure("events must be a sequence of mappings")
        raw_events: list[dict[str, Any]] = []
        labels: dict[str, str] = {}
        for index, event in enumerate(events):
            raw, instrument_id = self._translate_event(event, index)
            raw_events.append(raw)
            labels[instrument_id.upper()] = instrument_id
        result = self._replay(
            raw_events, self._translate_context(market_context), "flagship-order-lifecycle", correlation_id
        )
        if result.timeline.rejected_records:
            raise ValidationFailure(
                "sibling surveillance ingestion rejected events",
                details={"rejected": [dict(record) for record in result.timeline.rejected_records]},
            )
        return result, labels

    # -- operations ---------------------------------------------------------

    def analyse_events(
        self,
        events: Sequence[Mapping[str, Any]],
        *,
        market_context: Optional[Sequence[Mapping[str, Any]]] = None,
        correlation_id: str = "flagship-surveillance",
    ) -> list[SurveillanceCase]:
        """Replay order lifecycle events through the sibling detectors.

        Deterministic and idempotent: the same events in any order, or delivered
        more than once, yield the same case ids and evidence hashes.
        """
        result, labels = self._run(events, market_context, correlation_id)
        return [self._to_case(case, labels) for case in result.cases]

    def ingestion_report(
        self,
        events: Sequence[Mapping[str, Any]],
        *,
        market_context: Optional[Sequence[Mapping[str, Any]]] = None,
        correlation_id: str = "flagship-surveillance",
    ) -> dict[str, Any]:
        """Sibling ingestion and detector diagnostics for the same replay as ``analyse_events``."""
        result, labels = self._run(events, market_context, correlation_id)
        summary = result.summary_dict()
        return {
            "sibling_run_id": result.run_id,
            "config_version": result.config_version,
            "ingestion_stats": summary["ingestion_stats"],
            "reconstructed_orders": summary["reconstructed_orders"],
            "alerts_by_indicator": summary["alerts_by_indicator"],
            "alerts_by_severity": summary["alerts_by_severity"],
            "suppressed_duplicate_alerts": summary["suppressed_duplicate_alerts"],
            "benign_suppressions": summary["benign_suppressions"],
            "data_quality_observations": summary["data_quality_observations"],
            "case_ids": [case.case_id for case in result.cases],
            "instruments": sorted(labels.values()),
            "disclaimer": INDICATOR_DISCLAIMER,
        }

    def describe_indicators(self) -> dict[str, Any]:
        config = self._config()
        detectors = config.get("detectors", {})
        return {
            "rule_version": str(config.get("config_version")),
            "indicators": {
                str(spec.get("indicator_id")): {"detector": name, "enabled": bool(spec.get("enabled", True)), "thresholds": spec}
                for name, spec in sorted(detectors.items())
            },
            "scoring": config.get("scoring", {}),
            "disclaimer": INDICATOR_DISCLAIMER,
        }

    def replay_reference_scenario(self, scenario_id: str = DEFAULT_REFERENCE_SCENARIO) -> dict[str, Any]:
        """Replay one of the sibling's labelled synthetic scenarios into reviewable cases.

        Runs entirely from the sibling's own fixture files (training or held-out
        event stream plus ``market_context.json``); nothing flagship-specific is
        mixed in. The fixture hashes and clock are returned.
        """
        if not isinstance(scenario_id, str) or not scenario_id.strip():
            raise ValidationFailure("scenario_id must be a non-empty string")
        ground_truth_path = self.fixture_path("fixtures", "ground_truth.json")
        ground_truth = load_json_file(ground_truth_path)
        label: Optional[dict[str, Any]] = None
        dataset = ""
        for name in ("training", "heldout"):
            for entry in ground_truth.get(name, []):
                if entry.get("scenario_id") == scenario_id:
                    label, dataset = dict(entry), name
        if label is None:
            known = sorted(
                str(entry.get("scenario_id"))
                for name in ("training", "heldout")
                for entry in ground_truth.get(name, [])
            )
            raise ValidationFailure(
                f"unknown sibling surveillance scenario {scenario_id!r}", details={"known_scenarios": known}
            )
        events_path = self.fixture_path("fixtures", f"{dataset}_events.jsonl")
        context_path = self.fixture_path("fixtures", "market_context.json")
        scenario_events = [
            event for event in load_jsonl_events(events_path) if event.get("scenario_id") == scenario_id
        ]
        if not scenario_events:
            raise IntegrationFailure(f"sibling fixture has no events for scenario {scenario_id}")
        result = self._replay(
            scenario_events, load_market_snapshots(context_path), f"sibling-{scenario_id}", f"corr-{scenario_id}"
        )
        cases = [self._to_case(case, {}) for case in result.cases]
        expected = label.get("expected_indicator")
        return {
            "scenario_id": scenario_id,
            "dataset": dataset,
            "label": label.get("label"),
            "expected_indicator": expected,
            "matched_expected_indicator": (
                any(case.rule_id == expected for case in cases) if expected else not cases
            ),
            "fixture_clock": min(str(event.get("event_ts_utc")) for event in scenario_events),
            "fixtures": {
                f"fixtures/{dataset}_events.jsonl": file_sha256(events_path),
                "fixtures/market_context.json": file_sha256(context_path),
                "fixtures/ground_truth.json": file_sha256(ground_truth_path),
            },
            "config_version": result.config_version,
            "ingestion_stats": result.timeline.stats.to_dict(),
            "events_replayed": len(scenario_events),
            "cases": [case.model_dump(mode="json") for case in cases],
            "reviewable": bool(cases) and all(case.status == CaseStatus.OPEN and case.event_refs for case in cases),
            "disclaimer": INDICATOR_DISCLAIMER,
        }

    # -- self check ---------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        replay = self.replay_reference_scenario(DEFAULT_REFERENCE_SCENARIO)
        if not replay["reviewable"] or not replay["matched_expected_indicator"]:
            raise IntegrationFailure(
                "surveillance self-check: the sibling layering fixture did not produce a reviewable case",
                details={"cases": len(replay["cases"])},
            )
        again = self.replay_reference_scenario(DEFAULT_REFERENCE_SCENARIO)
        if canonical_hash(replay) != canonical_hash(again):
            raise IntegrationFailure("surveillance self-check: replay is not deterministic")
        case = replay["cases"][0]
        summary = {
            "scenario_id": replay["scenario_id"],
            "expected_indicator": replay["expected_indicator"],
            "fixture_clock": replay["fixture_clock"],
            "fixtures": replay["fixtures"],
            "events_replayed": replay["events_replayed"],
            "ingestion_stats": replay["ingestion_stats"],
            "case": {
                "case_id": case["case_id"],
                "rule_id": case["rule_id"],
                "rule_version": case["rule_version"],
                "indicator": case["indicator"],
                "status": case["status"],
                "severity": case["summary"]["severity"],
                "score": case["summary"]["score"],
                "event_refs": len(case["event_refs"]),
                "evidence_hash": case["evidence_hash"],
                "disclaimer": case["disclaimer"],
            },
        }
        return self.evidence(
            invoked=[
                "surveillance_engine.adapters.fixtures_loader.load_jsonl_events(fixtures/training_events.jsonl)",
                "surveillance_engine.adapters.fixtures_loader.load_market_snapshots(fixtures/market_context.json)",
                "surveillance_engine.application.engine.SurveillanceEngine.replay",
            ],
            summary=summary,
        )
