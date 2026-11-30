"""Contract tests for project 30: institutional-market-surveillance-engine.

Required proof: replay a synthetic indicator and produce a reviewable case.

Cases are review flags only. The self-match score is recomputed here from the
sibling's documented scoring: 52 base + 15 explicit counterparty link
+ 7 per matched identity field + 10 for notional >= 10,000 GBP.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from tests.helpers import CLOCK
from uk_trading.domain.errors import ValidationFailure
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import CaseStatus, IntegrationStatus, SurveillanceCase
from uk_trading.integrations.risk_compliance.surveillance import (
    DEFAULT_REFERENCE_SCENARIO,
    SurveillanceAdapter,
)

pytestmark = pytest.mark.sibling

PROJECT_DIR = "institutional-market-surveillance-engine"
MODEL_DISCLAIMER = "Review flag only; not a finding of unlawful conduct."


def event(number, kind, order_id, side, quantity, price, offset_ms, **extra):
    base = {
        "event_id": f"evt-{number}",
        "event_type": kind,
        "order_id": order_id,
        "account_id": "ACC-DEMO-GBP-001",
        "instrument_id": "EQ-AZN-XLON",
        "venue_id": "XLON",
        "side": side,
        "quantity": Decimal(quantity),
        "price": Decimal(price),  # GBX
        "quote_unit": "GBX",
        "timestamp": CLOCK + timedelta(milliseconds=offset_ms),
        "sequence": number,
    }
    base.update(extra)
    return base


def golden_path():
    """BUY 1,500 AZN: placed, acknowledged, partial fill, completion."""
    return [
        event(1, "ORDER_PLACED", "ord-1", "BUY", "1500", "10450", 0),
        event(2, "ORDER_ACKNOWLEDGED", "ord-1", "BUY", "1500", "10450", 5),
        event(3, "ORDER_PARTIALLY_FILLED", "ord-1", "BUY", "600", "10410", 50,
              exec_id="CL-1/EXEC-000002"),
        event(4, "ORDER_FILLED", "ord-1", "BUY", "900", "10420", 90,
              exec_id="CL-1/EXEC-000003"),
    ]


def self_match():
    """One account buys and sells 500 @ 10,400 GBX against itself within 5 ms."""
    return [
        event(1, "ORDER_PLACED", "ord-b", "BUY", "500", "10400", 0),
        event(2, "ORDER_PLACED", "ord-s", "SELL", "500", "10400", 100),
        event(3, "ORDER_FILLED", "ord-b", "BUY", "500", "10400", 180,
              exec_id="X-1", counterparty_order_id="ord-s"),
        event(4, "ORDER_FILLED", "ord-s", "SELL", "500", "10400", 185,
              exec_id="X-1", counterparty_order_id="ord-b"),
    ]


@pytest.fixture(scope="module")
def adapter(settings) -> SurveillanceAdapter:
    return SurveillanceAdapter(settings)


# -- required proof -----------------------------------------------------------


def test_reference_scenario_replays_into_a_reviewable_case(adapter):
    replay = adapter.replay_reference_scenario()
    assert replay["scenario_id"] == DEFAULT_REFERENCE_SCENARIO == "TRN-S07-ANOM-LAY"
    assert replay["expected_indicator"] == "IND-LAY-03"
    assert replay["matched_expected_indicator"] is True
    assert replay["reviewable"] is True
    assert replay["events_replayed"] == 12
    assert replay["fixture_clock"] == "2026-03-10T09:16:01.000000Z"
    assert set(replay["fixtures"]) == {
        "fixtures/training_events.jsonl",
        "fixtures/market_context.json",
        "fixtures/ground_truth.json",
    }
    assert all(len(digest) == 64 for digest in replay["fixtures"].values())
    assert len(replay["cases"]) == 1
    case = SurveillanceCase.model_validate(replay["cases"][0])
    assert case.rule_id == "IND-LAY-03"
    assert case.rule_version == "1.0.0"
    assert case.indicator == "LAYERING_LIKE_PATTERN"
    assert case.status == CaseStatus.OPEN
    assert len(case.event_refs) == 12
    assert len(case.evidence_hash) == 64
    assert case.disclaimer == MODEL_DISCLAIMER
    assert case.summary["indicator_only"] is True
    assert "NOT CONFIRMED MISCONDUCT" in case.summary["sibling_disclaimer"]
    assert case.disposition is None and case.reviewer_id is None


def test_other_sibling_scenarios(adapter):
    self_trade = adapter.replay_reference_scenario("TRN-S06-ANOM-PST")
    assert [c["rule_id"] for c in self_trade["cases"]] == ["IND-PST-02"]
    assert self_trade["matched_expected_indicator"] is True
    benign = adapter.replay_reference_scenario("TRN-S01-NORMAL")
    assert benign["label"] == "BENIGN"
    assert benign["cases"] == []
    assert benign["matched_expected_indicator"] is True
    assert benign["reviewable"] is False


def test_flagship_self_match_events_produce_a_known_case(adapter):
    cases = adapter.analyse_events(self_match())
    assert len(cases) == 1
    case = cases[0]
    assert isinstance(case, SurveillanceCase)
    assert case.rule_id == "IND-PST-02"
    assert case.indicator == "POTENTIAL_SELF_TRADING"
    assert case.status == CaseStatus.OPEN
    assert case.event_refs == ["evt-1", "evt-2", "evt-3", "evt-4"]
    assert case.created_at == CLOCK + timedelta(milliseconds=185)
    assert case.disclaimer == MODEL_DISCLAIMER
    summary = case.summary
    # GBX is converted to GBP before ingestion: 500 * 104.00 GBP = 52,000.00 GBP.
    assert summary["metrics"]["matched_price"] == "104.0000"
    assert summary["metrics"]["matched_notional"] == "52000.00"
    assert summary["metrics"]["cross_latency_ms"] == 5
    expected_score = Decimal(52) + Decimal(15) + Decimal(7) * 1 + Decimal(10)
    assert summary["score"] == expected_score == Decimal(84)
    assert summary["severity"] == "HIGH"  # >= 80
    assert summary["instrument_id"] == "EQ-AZN-XLON"
    assert summary["entity_key"] == "ACC-DEMO-GBP-001"
    assert summary["order_ids"] == ["ord-b", "ord-s"]
    assert summary["market_context_missing"] is True


def test_ordinary_order_lifecycle_raises_no_case(adapter):
    assert adapter.analyse_events(golden_path()) == []
    report = adapter.ingestion_report(golden_path())
    assert report["ingestion_stats"]["raw_events_received"] == 4
    assert report["ingestion_stats"]["canonical_events_accepted"] == 4
    assert report["ingestion_stats"]["malformed_events_rejected"] == 0
    assert report["reconstructed_orders"] == 1
    assert report["case_ids"] == []
    assert adapter.analyse_events([]) == []


def test_market_context_is_translated(adapter):
    context = [
        {
            "instrument_id": "EQ-AZN-XLON",
            "timestamp": CLOCK,
            "bid": Decimal(10398),
            "ask": Decimal(10402),
            "quote_unit": "GBX",
            "volatility_bps": Decimal("12.5"),
        }
    ]
    case = adapter.analyse_events(self_match(), market_context=context)[0]
    assert case.summary["market_context_missing"] is False
    assert "market_context_missing" not in case.summary["data_quality_notes"]
    bare = adapter.analyse_events(self_match())[0]
    assert case.summary["confidence"] > bare.summary["confidence"]
    assert case.case_id == bare.case_id
    assert case.evidence_hash != bare.evidence_hash  # context is part of the evidence


# -- determinism and idempotency ------------------------------------------------


def test_replay_is_deterministic_and_idempotent(adapter):
    first = adapter.analyse_events(self_match())
    second = adapter.analyse_events(self_match())
    assert canonical_hash(first) == canonical_hash(second)
    duplicated = adapter.analyse_events(self_match() + self_match())
    shuffled = adapter.analyse_events(list(reversed(self_match())))
    for cases in (duplicated, shuffled):
        assert [c.case_id for c in cases] == [first[0].case_id]
        assert cases[0].evidence_hash == first[0].evidence_hash
        assert canonical_hash(cases) == canonical_hash(first)
    stats = adapter.ingestion_report(self_match() + self_match())["ingestion_stats"]
    assert stats["raw_events_received"] == 8
    assert stats["canonical_events_accepted"] == 4
    assert stats["duplicates_dropped"] == 4
    scenario = [adapter.replay_reference_scenario() for _ in range(2)]
    assert canonical_hash(scenario[0]) == canonical_hash(scenario[1])


def test_evidence_hash_changes_with_the_evidence(adapter):
    base = adapter.analyse_events(self_match())[0]
    moved = self_match()
    moved[3] = dict(moved[3], timestamp=CLOCK + timedelta(milliseconds=190))
    other = adapter.analyse_events(moved)[0]
    assert other.evidence_hash != base.evidence_hash


# -- invalid and unsupported inputs ---------------------------------------------


def test_invalid_events_are_rejected(adapter):
    bad_type = self_match()
    bad_type[0] = dict(bad_type[0], event_type="ORDER_TELEPORTED")
    with pytest.raises(ValidationFailure):
        adapter.analyse_events(bad_type)
    pii = self_match()
    pii[0] = dict(pii[0], email="trader@example.test")
    with pytest.raises(ValidationFailure) as raised:
        adapter.analyse_events(pii)
    assert raised.value.details["unknown_keys"] == ["email"]
    no_exec = self_match()
    del no_exec[2]["exec_id"]
    with pytest.raises(ValidationFailure):
        adapter.analyse_events(no_exec)
    naive = self_match()
    naive[0] = dict(naive[0], timestamp=CLOCK.replace(tzinfo=None))
    with pytest.raises(ValidationFailure):
        adapter.analyse_events(naive)
    no_unit = self_match()
    del no_unit[0]["quote_unit"]
    with pytest.raises(ValidationFailure):
        adapter.analyse_events(no_unit)
    floaty = self_match()
    floaty[0] = dict(floaty[0], price=10400.0)
    with pytest.raises(ValidationFailure):
        adapter.analyse_events(floaty)
    with pytest.raises(ValidationFailure):
        adapter.analyse_events("not-events")
    with pytest.raises(ValidationFailure):
        adapter.replay_reference_scenario("NO-SUCH-SCENARIO")
    with pytest.raises(ValidationFailure):
        adapter.analyse_events(
            self_match(), market_context=[{"instrument_id": "EQ-AZN-XLON"}]
        )


# -- registry ---------------------------------------------------------------------


def test_indicator_catalogue(adapter):
    described = adapter.describe_indicators()
    assert described["rule_version"] == "1.0.0"
    assert sorted(described["indicators"]) == ["IND-LAY-03", "IND-PST-02", "IND-UCR-01"]
    assert "NOT CONFIRMED MISCONDUCT" in described["disclaimer"]


def test_registry_resolves_adapter_and_self_check(registry):
    assert registry.adapter_class(30) is SurveillanceAdapter
    adapter = registry.get(30)
    assert adapter.project_dir == PROJECT_DIR
    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.summary["case"]["rule_id"] == "IND-LAY-03"
    assert evidence.summary["case"]["status"] == "OPEN"
    assert evidence.summary["case"]["disclaimer"] == MODEL_DISCLAIMER
    assert evidence.output_sha256 == adapter.self_check().output_sha256
