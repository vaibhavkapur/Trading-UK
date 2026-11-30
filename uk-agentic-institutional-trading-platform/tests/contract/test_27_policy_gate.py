"""Contract tests for project 27: fca-algorithmic-trading-control-engine.

Required proof: price collar, atomic limit reservation and kill switch
(deterministic pre-trade policy).

Expected values are computed here from the flagship inputs, independently of
the sibling: AZN quote 10,398 / 10,402 GBX (mid 10,400 GBX = 104.00 GBP) and
the golden-path order BUY 1,500 @ 10,450 GBX (notional 156,750.00 GBP).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import ROUND_HALF_EVEN, Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_order, make_quote
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    StoreUnavailable,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import (
    DataQuality,
    IntegrationStatus,
    OrderLeg,
    OrderType,
    RuleFinding,
    Side,
)
from uk_trading.integrations.risk_compliance.policy_gate import (
    REASON_CODES,
    REASON_NOT_EVALUATED,
    RULE_COLLAR,
    RULE_EXPOSURE,
    RULE_INSTRUMENT_EXPOSURE,
    PolicyGateAdapter,
)

pytestmark = pytest.mark.sibling

PROJECT_DIR = "fca-algorithmic-trading-control-engine"
AZN = make_instrument(
    instrument_id="EQ-AZN-XLON",
    symbol="AZN",
    name="AstraZeneca PLC (synthetic)",
    venue_ids={"XLON": "AZN.L"},
    tick_size=Decimal(1),
)
HSBA = make_instrument(
    instrument_id="EQ-HSBA-XLON",
    symbol="HSBA",
    name="HSBC Holdings PLC (synthetic)",
    venue_ids={"XLON": "HSBA.L"},
    tick_size=Decimal("0.1"),
)
QUOTE = make_quote(AZN, "10398", "10402")
MID_GBX = Decimal(10400)
IDLE = {"book_gross_notional_gbp": "0.00", "firm_gross_notional_gbp": "0.00"}
ALL_PASS_RULES = [
    "FCA-REL-02/operational_state_gate",
    "FCA-GOV-01/strategy_approval",
    "FCA-PTC-01/order_economics",
    "FCA-PTC-03/restricted_instrument",
    "FCA-REL-01/market_data_freshness",
    "FCA-PTC-01/max_order_quantity",
    "FCA-PTC-01/max_order_notional",
    "FCA-PTC-02/price_collar",
    "FCA-PTC-04/message_rate_limit",
    "FCA-PTC-05/aggregate_exposure_cap",
]


def limits(**overrides):
    base = {
        "policy_name": "uk-paper-pretrade",
        "effective_utc": "2026-11-01T00:00:00Z",
        "max_order_quantity": "5000",
        "max_order_notional_gbp": "200000.00",
        "price_collar_pct": "2",
        "max_gross_notional_gbp": "500000.00",
        "global_max_gross_notional_gbp": "1000000.00",
        "allowed_instruments": ["EQ-AZN-XLON", "EQ-HSBA-XLON"],
        "restricted_instruments": ["EQ-EMBARGO-XLON"],
        "max_quote_age_seconds": 300,
        "max_messages_per_window": 5,
        "global_max_messages_per_window": 20,
        "rate_limit_window_seconds": 10,
        "strategy": {
            "strategy_id": "PF-DEMO-001",
            "strategy_version": "1.0.0",
            "name": "Agentic paper portfolio",
            "owner": "desk@demo.local",
            "status": "APPROVED",
            "approved_by": "governance.committee@demo.local",
            "approved_utc": "2026-10-30T10:00:00Z",
            "change_id": "CHG-STRAT-001",
            "test_evidence_ref": "contract-tests",
        },
        "change_approval": {
            "change_id": "CHG-2026-1101",
            "requested_by": "quant.dev@demo.local",
            "approved_by": "risk.officer@demo.local",
            "approved_utc": "2026-10-31T16:30:00Z",
            "ticket_ref": "CTRL-201",
            "test_evidence_ref": "contract-tests",
            "summary": "Flagship paper-trading limits.",
        },
    }
    base.update(overrides)
    return base


def leg(quantity="1500", limit_price="10450", side=Side.BUY, instrument=AZN, **kw):
    fields = {
        "leg_id": "leg-1",
        "instrument_id": instrument.instrument_id,
        "side": side,
        "quantity": Decimal(quantity),
        "order_type": OrderType.LIMIT,
        "limit_price": Decimal(limit_price) if limit_price is not None else None,
        "quote_unit": "GBX",
        "settlement_currency": "GBP",
    }
    fields.update(kw)
    return OrderLeg(**fields)


def failed(findings):
    return [f.reason_code for f in findings if not f.passed]


def by_rule(findings, rule_id):
    return next(f for f in findings if f.rule_id == rule_id)


@pytest.fixture(scope="module")
def adapter(settings) -> PolicyGateAdapter:
    return PolicyGateAdapter(settings)


def evaluate(adapter, order=None, quote=QUOTE, instrument=AZN, **kw):
    params = {
        "limits": limits(),
        "exposure": IDLE,
        "kill_switch": False,
        "now": CLOCK,
    }
    params.update(kw)
    return adapter.evaluate(order or leg(), instrument, quote, **params)


# -- compliant order: every rule listed -------------------------------------


def test_compliant_order_passes_with_every_rule_listed(adapter):
    findings = evaluate(adapter)
    assert all(isinstance(f, RuleFinding) for f in findings)
    assert [f.rule_id for f in findings] == ALL_PASS_RULES
    assert all(f.passed and f.reason_code == "OK" for f in findings)
    # 1,500 * 104.50 GBP = 156,750.00 GBP (GBX converted to GBP before the sibling).
    notional = by_rule(findings, "FCA-PTC-01/max_order_notional")
    assert notional.observed == "156750.00 GBP"
    assert notional.limit == "200000.00 GBP"
    # |10,450 - 10,400| / 10,400 = 48.08 bps against a 2% (200 bps) collar.
    expected_bps = (Decimal(50) / MID_GBX * Decimal(10000)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN
    )
    collar = by_rule(findings, RULE_COLLAR)
    assert collar.observed == f"{expected_bps} bps" == "48.08 bps"
    assert collar.limit == "200 bps"
    exposure = by_rule(findings, RULE_EXPOSURE)
    assert exposure.observed == "book=156750.00 GBP firm=156750.00 GBP"


def test_order_object_is_accepted_like_a_leg(adapter):
    order = make_order(
        AZN, broker_id="SIM", venue_id="XLON", quantity="1500", limit_price="10450"
    )
    findings = evaluate(adapter, order=order)
    assert [f.rule_id for f in findings] == ALL_PASS_RULES
    assert not failed(findings)


# -- price collar -------------------------------------------------------------


def test_limit_price_outside_collar_is_denied(adapter):
    findings = evaluate(adapter, order=leg(quantity="100", limit_price="10650"))
    assert failed(findings) == ["PRICE_COLLAR_BREACHED"]
    expected_bps = (Decimal(250) / MID_GBX * Decimal(10000)).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_EVEN
    )
    collar = by_rule(findings, RULE_COLLAR)
    assert collar.observed == f"{expected_bps} bps" == "240.38 bps"
    assert collar.limit == "200 bps"


def test_collar_is_symmetric_and_inclusive(adapter):
    # 2% of 10,400 is exactly 208 GBX: on the boundary passes, one tick over fails.
    assert not failed(evaluate(adapter, order=leg(quantity="100", limit_price="10608")))
    assert not failed(
        evaluate(adapter, order=leg(quantity="100", limit_price="10192", side=Side.SELL))
    )
    assert failed(
        evaluate(adapter, order=leg(quantity="100", limit_price="10191", side=Side.SELL))
    ) == ["PRICE_COLLAR_BREACHED"]


def test_collar_accepts_bps_or_pct_but_not_both(adapter):
    in_bps = limits()
    del in_bps["price_collar_pct"]
    in_bps["price_collar_bps"] = "200"
    findings = evaluate(
        adapter, order=leg(quantity="100", limit_price="10650"), limits=in_bps
    )
    assert failed(findings) == ["PRICE_COLLAR_BREACHED"]
    with pytest.raises(StoreUnavailable):
        evaluate(adapter, limits=limits(price_collar_bps="200"))


# -- exposure caps and reservations -------------------------------------------


def test_order_exceeding_book_cap_with_existing_reservations_is_denied(adapter):
    exposure = {
        "book_gross_notional_gbp": "350000.00",
        "firm_gross_notional_gbp": "350000.00",
    }
    findings = evaluate(adapter, exposure=exposure)
    assert failed(findings) == ["STRATEGY_GROSS_CAP_EXCEEDED"]
    breach = by_rule(findings, "FCA-PTC-05/strategy_gross_exposure_cap")
    assert breach.observed == "506750.00 GBP"  # 350,000 + 156,750
    assert breach.limit == "500000.00 GBP"


def test_book_cap_boundary_is_inclusive_to_the_penny(adapter):
    at_cap = {
        "book_gross_notional_gbp": "343250.00",
        "firm_gross_notional_gbp": "343250.00",
    }
    over = {
        "book_gross_notional_gbp": "343250.01",
        "firm_gross_notional_gbp": "343250.01",
    }
    assert not failed(evaluate(adapter, exposure=at_cap))
    assert failed(evaluate(adapter, exposure=over)) == ["STRATEGY_GROSS_CAP_EXCEEDED"]


def test_firm_cap_is_enforced_after_the_book_cap(adapter):
    exposure = {
        "book_gross_notional_gbp": "100000.00",
        "firm_gross_notional_gbp": "900000.00",
    }
    findings = evaluate(adapter, exposure=exposure)
    assert failed(findings) == ["GLOBAL_GROSS_CAP_EXCEEDED"]
    breach = by_rule(findings, "FCA-PTC-05/global_gross_exposure_cap")
    assert breach.observed == "1056750.00 GBP"
    assert breach.limit == "1000000.00 GBP"


def test_per_instrument_cap(adapter):
    capped = limits(instrument_max_gross_notional_gbp={"EQ-AZN-XLON": "200000.00"})
    ok = evaluate(
        adapter,
        limits=capped,
        exposure=dict(IDLE, instrument_gross_notional_gbp="43250.00"),
    )
    assert [f.rule_id for f in ok] == ALL_PASS_RULES + [RULE_INSTRUMENT_EXPOSURE]
    assert not failed(ok)
    assert by_rule(ok, RULE_INSTRUMENT_EXPOSURE).observed == "200000.00 GBP"
    breach = evaluate(
        adapter,
        limits=capped,
        exposure=dict(IDLE, instrument_gross_notional_gbp="50000.00"),
    )
    assert failed(breach) == ["INSTRUMENT_GROSS_CAP_EXCEEDED"]
    finding = by_rule(breach, RULE_INSTRUMENT_EXPOSURE)
    assert (finding.observed, finding.limit) == ("206750.00 GBP", "200000.00 GBP")
    # An instrument with no configured cap fails closed.
    uncapped = evaluate(
        adapter,
        order=leg(quantity="1000", limit_price="700", instrument=HSBA),
        instrument=HSBA,
        quote=make_quote(HSBA, "699", "701"),
        limits=capped,
        exposure=dict(IDLE, instrument_gross_notional_gbp="0.00"),
    )
    assert failed(uncapped) == ["INSTRUMENT_LIMITS_MISSING"]
    with pytest.raises(StoreUnavailable):
        evaluate(adapter, limits=capped, exposure=IDLE)


def test_reserve_and_release_round_trip(adapter):
    exposure = {
        "book_gross_notional_gbp": "100000.00",
        "firm_gross_notional_gbp": "250000.00",
    }
    reservation = adapter.reserve(
        leg(), AZN, limits=limits(), exposure=exposure, now=CLOCK
    )
    assert reservation["reserved"] is True
    assert reservation["status"] == "RESERVED"
    assert reservation["notional_gbp"] == Decimal("156750.00")
    assert reservation["totals_before"] == {
        "book_gross_notional_gbp": Decimal("100000.00"),
        "firm_gross_notional_gbp": Decimal("250000.00"),
    }
    assert reservation["totals_after"] == {
        "book_gross_notional_gbp": Decimal("256750.00"),
        "firm_gross_notional_gbp": Decimal("406750.00"),
    }
    assert reservation["policy_version"] == adapter.policy_version(limits())
    assert "BEGIN IMMEDIATE" in reservation["atomicity"]
    again = adapter.reserve(leg(), AZN, limits=limits(), exposure=exposure, now=CLOCK)
    assert again["reservation_id"] == reservation["reservation_id"]

    held = {
        "book_gross_notional_gbp": "256750.00",
        "firm_gross_notional_gbp": "406750.00",
    }
    released = adapter.release(
        reservation, AZN, limits=limits(), exposure=held, now=CLOCK
    )
    assert released["status"] == "RELEASED"
    assert released["freed_notional_gbp"] == Decimal("156750.00")
    assert released["totals_after"] == reservation["totals_before"]
    # Partial fill 600 @ 10,410 GBX = 62,460.00 GBP stays committed, the rest is freed.
    committed = adapter.release(
        reservation,
        AZN,
        limits=limits(),
        exposure=held,
        now=CLOCK,
        filled_notional_gbp=Decimal("62460.00"),
    )
    assert committed["status"] == "COMMITTED"
    assert committed["held_notional_gbp"] == Decimal("62460.00")
    assert committed["freed_notional_gbp"] == Decimal("94290.00")
    assert committed["totals_after"]["book_gross_notional_gbp"] == Decimal("162460.00")


def test_reserve_refuses_a_breach_and_leaves_totals_untouched(adapter):
    exposure = {
        "book_gross_notional_gbp": "350000.00",
        "firm_gross_notional_gbp": "350000.00",
    }
    refused = adapter.reserve(leg(), AZN, limits=limits(), exposure=exposure, now=CLOCK)
    assert refused["reserved"] is False
    assert refused["reservation_id"] is None
    assert refused["reason_codes"] == ["STRATEGY_GROSS_CAP_EXCEEDED"]
    assert refused["totals_after"] == refused["totals_before"]
    with pytest.raises(ValidationFailure):
        adapter.release(refused, AZN, limits=limits(), exposure=exposure, now=CLOCK)


def test_limit_book_reserve_commit_release(adapter):
    book = adapter.open_limit_book(AZN, limits=limits(), exposure=IDLE, now=CLOCK)
    try:
        assert book.totals()["book_gross_notional_gbp"] == Decimal("0.00")
    finally:
        book.close()
    semantics = adapter.reservation_semantics()
    assert semantics["exactly_at_cap"]["reserved"] is True
    assert semantics["one_penny_over_cap"]["reserved"] is False
    assert semantics["one_penny_over_cap"]["reason_codes"] == [
        "STRATEGY_GROSS_CAP_EXCEEDED"
    ]
    assert semantics["counted_statuses"] == [
        "RESERVED",
        "COMMITTED",
        "AMBIGUOUS_PENDING_RECONCILIATION",
    ]


# -- kill switch ----------------------------------------------------------------


def test_global_kill_switch_denies(adapter):
    findings = evaluate(adapter, kill_switch=True)
    assert failed(findings) == ["GLOBAL_KILL_SWITCH_ACTIVE"]
    assert findings[0].rule_id == "FCA-REL-02/operational_state_gate"
    # Risk-reducing orders are blocked too under a global halt.
    reducing = evaluate(adapter, kill_switch={"global_halt": True}, risk_reducing=True)
    assert failed(reducing) == ["GLOBAL_KILL_SWITCH_ACTIVE"]


def test_book_halt_and_degraded_modes(adapter):
    halted = evaluate(
        adapter,
        kill_switch={
            "global_halt": False,
            "book_halt": True,
            "reason": "drill",
            "incident_ticket": "INC-1",
        },
    )
    assert failed(halted) == ["STRATEGY_KILL_SWITCH_ACTIVE"]
    degraded = {"global_halt": False, "degraded": True, "reason": "store outage"}
    assert failed(evaluate(adapter, kill_switch=degraded)) == [
        "ENGINE_DEGRADED_FAIL_CLOSED"
    ]
    assert not failed(evaluate(adapter, kill_switch=degraded, risk_reducing=True))


def test_kill_switch_semantics_are_observed_from_the_sibling(adapter):
    semantics = adapter.kill_switch_semantics()
    assert semantics["global_halt"]["blocks_risk_increasing"] == {
        "blocked": True,
        "reason_code": "GLOBAL_KILL_SWITCH_ACTIVE",
    }
    assert semantics["global_halt"]["blocks_risk_reducing"]["blocked"] is True
    assert semantics["book_halt"]["blocks_other_books"]["blocked"] is False
    assert semantics["degraded_fail_closed"]["blocks_risk_reducing"]["blocked"] is False
    assert semantics["restart"] == {
        "self_approved": "RESTART_DUAL_CONTROL_VIOLATION",
        "reconciliation_not_confirmed": "RESTART_RECONCILIATION_NOT_CONFIRMED",
        "unreconciled_reservations": "RESTART_BLOCKED_UNRECONCILED_INTENTS",
        "dual_control": "ACCEPTED",
    }
    assert "does not cancel" in semantics["outstanding_orders"]


# -- fail closed ------------------------------------------------------------------


def test_stale_quote_fails_with_reason_code(adapter):
    findings = evaluate(adapter, now=CLOCK + timedelta(seconds=301))
    assert failed(findings) == ["STALE_MARKET_DATA", REASON_NOT_EVALUATED]
    stale = by_rule(findings, "FCA-REL-01/market_data_freshness")
    assert (stale.observed, stale.limit) == ("301.0 s", "300 s")
    assert by_rule(findings, RULE_COLLAR).passed is False
    assert not failed(evaluate(adapter, now=CLOCK + timedelta(seconds=300)))


def test_missing_quote_fails_closed(adapter):
    findings = evaluate(adapter, quote=None)
    assert failed(findings) == ["MARKET_DATA_MISSING", REASON_NOT_EVALUATED]
    one_sided = make_quote(AZN, "10398", "10402").model_copy(update={"ask": None})
    assert "MARKET_DATA_MISSING" in failed(evaluate(adapter, quote=one_sided))
    flagged = make_quote(AZN, "10398", "10402", quality=DataQuality.STALE)
    stale = evaluate(adapter, quote=flagged)
    assert failed(stale) == ["MARKET_DATA_MISSING", REASON_NOT_EVALUATED]
    assert by_rule(stale, "FCA-REL-01/market_data_freshness").observed == (
        "quote.quality=STALE"
    )


def test_unknown_and_restricted_instruments_fail(adapter):
    stranger = make_instrument(
        instrument_id="EQ-XXX-XLON", symbol="XXX", venue_ids={"XLON": "XXX.L"}
    )
    findings = evaluate(
        adapter,
        order=leg(quantity="100", limit_price="10400", instrument=stranger),
        instrument=stranger,
        quote=make_quote(stranger, "10398", "10402"),
    )
    assert failed(findings) == ["INSTRUMENT_NOT_PERMITTED_FOR_STRATEGY"]
    restricted = make_instrument(
        instrument_id="EQ-EMBARGO-XLON", symbol="EMB", venue_ids={"XLON": "EMB.L"}
    )
    findings = evaluate(
        adapter,
        order=leg(quantity="100", limit_price="10400", instrument=restricted),
        instrument=restricted,
        quote=make_quote(restricted, "10398", "10402"),
    )
    assert failed(findings) == ["INSTRUMENT_RESTRICTED"]


def test_size_notional_and_rate_limits(adapter):
    findings = evaluate(adapter, order=leg(quantity="6000"))
    assert failed(findings)[:2] == [
        "ORDER_SIZE_LIMIT_EXCEEDED",
        "ORDER_NOTIONAL_LIMIT_EXCEEDED",
    ]
    busy = dict(IDLE, book_messages_in_window=5, firm_messages_in_window=5)
    rate = evaluate(adapter, exposure=busy)
    assert failed(rate) == ["STRATEGY_MESSAGE_RATE_EXCEEDED", REASON_NOT_EVALUATED]
    assert by_rule(rate, "FCA-PTC-04/message_rate_limit").limit == "5"
    assert not failed(evaluate(adapter, exposure=dict(IDLE, book_messages_in_window=4)))


def test_unapproved_strategy_is_denied(adapter):
    suspended = limits()
    suspended["strategy"] = dict(suspended["strategy"], status="SUSPENDED")
    assert failed(evaluate(adapter, limits=suspended)) == ["STRATEGY_NOT_APPROVED"]
    unregistered = limits()
    unregistered["strategy"] = {"strategy_id": "PF-DEMO-001"}
    assert failed(evaluate(adapter, limits=unregistered)) == ["STRATEGY_UNREGISTERED"]


def test_missing_inputs_raise_store_unavailable(adapter):
    with pytest.raises(StoreUnavailable):
        evaluate(adapter, limits=None)
    incomplete = limits()
    del incomplete["max_gross_notional_gbp"]
    with pytest.raises(StoreUnavailable):
        evaluate(adapter, limits=incomplete)
    with pytest.raises(StoreUnavailable):
        evaluate(adapter, exposure=None)
    with pytest.raises(StoreUnavailable):
        evaluate(adapter, kill_switch=None)
    with pytest.raises(StoreUnavailable):
        evaluate(adapter, instrument=None)
    self_approved = limits()
    self_approved["change_approval"] = dict(
        self_approved["change_approval"], approved_by="quant.dev@demo.local"
    )
    with pytest.raises(StoreUnavailable):
        evaluate(adapter, limits=self_approved)


def test_invalid_and_unsupported_inputs(adapter):
    with pytest.raises(ValidationFailure):
        evaluate(adapter, limits=limits(max_position_quantity="10000"))
    market = leg(order_type=OrderType.MARKET, limit_price=None)
    with pytest.raises(CapabilityUnsupported):
        evaluate(adapter, order=market)
    with pytest.raises(ValidationFailure):
        evaluate(adapter, instrument=HSBA)
    with pytest.raises(ValidationFailure):
        evaluate(adapter, quote=make_quote(HSBA, "699", "701"))
    with pytest.raises(ValidationFailure):
        evaluate(adapter, exposure={"book_gross_notional_gbp": "1.005",
                                    "firm_gross_notional_gbp": "2.00"})
    with pytest.raises(ValidationFailure):
        evaluate(adapter, now=CLOCK.replace(tzinfo=None))


# -- versioning, determinism, registry ---------------------------------------------


def test_policy_version_is_a_hash_of_the_limits(adapter):
    version = adapter.policy_version(limits())
    assert version.startswith("sha256:") and len(version) == len("sha256:") + 64
    assert version == adapter.policy_version(limits())
    assert version != adapter.policy_version(limits(max_order_quantity="5001"))
    assert version != adapter.policy_version(
        limits(instrument_max_gross_notional_gbp={"EQ-AZN-XLON": "200000.00"})
    )
    described = adapter.describe_policy(limits())
    assert described["policy_version"] == version
    assert described["strategy_id"] == "PF-DEMO-001"
    assert described["sibling_policy_document"]["default_price_collar_bps"] == "200"


def test_every_emitted_reason_code_is_declared(adapter):
    emitted = set()
    for findings in (
        evaluate(adapter),
        evaluate(adapter, kill_switch=True),
        evaluate(adapter, quote=None),
        evaluate(adapter, order=leg(quantity="6000", limit_price="10650")),
    ):
        emitted.update(f.reason_code for f in findings)
    assert emitted <= set(REASON_CODES)


def test_evaluation_is_deterministic(adapter):
    exposure = {
        "book_gross_notional_gbp": "350000.00",
        "firm_gross_notional_gbp": "350000.00",
    }
    first = evaluate(adapter, exposure=exposure)
    second = evaluate(adapter, exposure=exposure)
    assert canonical_hash(first) == canonical_hash(second)
    reserve = [
        adapter.reserve(leg(), AZN, limits=limits(), exposure=IDLE, now=CLOCK)
        for _ in range(2)
    ]
    assert canonical_hash(reserve[0]) == canonical_hash(reserve[1])


def test_registry_resolves_adapter_and_self_check(registry):
    assert registry.adapter_class(27) is PolicyGateAdapter
    adapter = registry.get(27)
    assert adapter.project_dir == PROJECT_DIR
    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.summary["collar_breach"]["reason_codes"] == ["PRICE_COLLAR_BREACHED"]
    assert evidence.summary["kill_switch"]["reason_codes"] == [
        "GLOBAL_KILL_SWITCH_ACTIVE"
    ]
    assert evidence.output_sha256 == adapter.self_check().output_sha256
