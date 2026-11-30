"""Contract tests for project 12: multi-broker-agentic-trading-platform (WorkflowAdapter).

Required proof: reuse the sibling's deterministic research -> proposal ->
policy -> approval -> simulated execution -> reconciliation workflow; one
approved paper trade and one denied trade. Expected cash, notional and
exposure figures are recomputed here from the sibling fixture/config JSON with
plain ``Decimal`` arithmetic, independently of the sibling code.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal

import pytest

from tests.helpers import make_instrument
from uk_trading.domain.errors import CapabilityUnsupported, ValidationFailure
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import AssetClass, IntegrationStatus, Side, WorkflowState
from uk_trading.integrations.execution.workflow import STATE_MAP, WorkflowAdapter

pytestmark = pytest.mark.sibling

CENT = Decimal("0.01")


@pytest.fixture(scope="module")
def adapter(settings) -> WorkflowAdapter:
    return WorkflowAdapter(settings)


@pytest.fixture(scope="module")
def fixture_data(adapter) -> dict:
    return json.loads(adapter.fixture_path("fixtures", "uk_market_fixture.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def config(adapter) -> dict:
    return json.loads(adapter.fixture_path("configs", "platform_config.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def brokers(adapter) -> dict:
    raw = json.loads(adapter.fixture_path("configs", "broker_registry.json").read_text(encoding="utf-8"))
    return {b["broker_id"]: b for b in raw["brokers"]}


@pytest.fixture(scope="module")
def approved(adapter) -> dict:
    return adapter.run_reference_workflow("approved")


@pytest.fixture(scope="module")
def denied(adapter) -> dict:
    return adapter.run_reference_workflow("policy_denied")


@pytest.fixture(scope="module")
def rejected(adapter) -> dict:
    return adapter.run_reference_workflow("human_rejected")


# -- registry ------------------------------------------------------------------


def test_registry_resolves_adapter(registry):
    adapter = registry.get(12)
    assert isinstance(adapter, WorkflowAdapter)
    assert registry.by_capability("WorkflowAdapter") is adapter
    descriptor = adapter.describe()
    assert descriptor.project_dir == "multi-broker-agentic-trading-platform"
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert "run_reference_workflow" in descriptor.operations


# -- (a) state machine as data + guard ----------------------------------------------


def test_allowed_transitions_expose_the_sibling_machine(adapter):
    transitions = adapter.allowed_transitions()
    assert len(transitions) == 15
    assert sum(len(v) for v in transitions.values()) == 31
    assert transitions["INIT"] == ["HALTED_KILL_SWITCH", "RESEARCH"]
    assert transitions["POLICY"] == ["APPROVAL", "HALTED_KILL_SWITCH", "HALTED_SECURITY_VIOLATION", "REJECTED_POLICY"]
    assert "SIMULATED_EXECUTION" not in transitions["POLICY"], "execution can never follow policy directly"
    assert "SIMULATED_EXECUTION" not in transitions["PROPOSAL"]
    for terminal in ("COMPLETED", "REJECTED_POLICY", "REJECTED_APPROVAL", "EXPIRED_APPROVAL", "HALTED_KILL_SWITCH"):
        assert transitions[terminal] == []
    # the only way into execution is through APPROVAL
    assert [s for s, targets in transitions.items() if "SIMULATED_EXECUTION" in targets] == ["APPROVAL"]


def test_state_mapping_is_documented_and_total(adapter):
    mapping = adapter.state_mapping()
    assert set(mapping["sibling_to_flagship"]) == set(adapter.allowed_transitions())
    assert mapping["sibling_to_flagship"]["COMPLETED"] == "RECONCILED"
    assert mapping["sibling_to_flagship"]["APPROVAL"] == "AWAITING_APPROVAL"
    assert mapping["sibling_to_flagship"]["REJECTED_POLICY"] == "REJECTED"
    assert mapping["sibling_to_flagship"]["EXPIRED_APPROVAL"] == "EXPIRED"
    assert mapping["sibling_without_flagship_equivalent"] == ["INIT"]
    assert mapping["flagship_without_sibling_equivalent"] == ["APPROVED", "PARTIALLY_FILLED", "CANCELLED"]
    mapped = {m for m in STATE_MAP.values() if m is not None}
    assert mapped | {WorkflowState.APPROVED, WorkflowState.PARTIALLY_FILLED, WorkflowState.CANCELLED} == set(WorkflowState)


def test_flagship_projection_never_skips_approval(adapter):
    projected = adapter.flagship_transitions()
    assert projected["PROPOSED"] == ["AWAITING_APPROVAL", "FAILED", "REJECTED"]
    assert projected["AWAITING_APPROVAL"] == ["EXPIRED", "FAILED", "REJECTED", "SUBMITTED"]
    assert projected["FILLED"] == ["FAILED", "RECONCILED", "UNKNOWN"]
    assert projected["UNKNOWN"] == ["FAILED", "FILLED"]
    assert projected["RECONCILED"] == [] and projected["REJECTED"] == []
    assert [s for s, targets in projected.items() if "SUBMITTED" in targets] == ["AWAITING_APPROVAL"]


def test_validate_transition_guards_both_vocabularies(adapter):
    assert adapter.validate_transition("POLICY", "APPROVAL") is None
    assert adapter.validate_transition("APPROVAL", "SIMULATED_EXECUTION") is None
    assert adapter.validate_transition(WorkflowState.PROPOSED, WorkflowState.AWAITING_APPROVAL) is None
    assert adapter.validate_transition("AWAITING_APPROVAL", "SUBMITTED") is None
    for source, target in (
        ("PROPOSAL", "SIMULATED_EXECUTION"),
        ("POLICY", "SIMULATED_EXECUTION"),
        ("REJECTED_POLICY", "APPROVAL"),
        ("COMPLETED", "RESEARCH"),
        (WorkflowState.PROPOSED, WorkflowState.SUBMITTED),
        (WorkflowState.REJECTED, WorkflowState.SUBMITTED),
        (WorkflowState.RESEARCHING, WorkflowState.FILLED),
    ):
        with pytest.raises(ValidationFailure) as excinfo:
            adapter.validate_transition(source, target)
        assert excinfo.value.code == "VALIDATION_ERROR"


def test_validate_transition_rejects_unknown_and_uncovered_states(adapter):
    with pytest.raises(ValidationFailure):
        adapter.validate_transition("POLICY", "NOT_A_STATE")
    with pytest.raises(ValidationFailure):
        adapter.validate_transition("POLICY", WorkflowState.AWAITING_APPROVAL)  # mixed vocabulary
    with pytest.raises(ValidationFailure):
        adapter.validate_transition(None, "POLICY")
    for source, target in (
        (WorkflowState.AWAITING_APPROVAL, WorkflowState.APPROVED),
        (WorkflowState.SUBMITTED, WorkflowState.PARTIALLY_FILLED),
        (WorkflowState.SUBMITTED, WorkflowState.CANCELLED),
    ):
        with pytest.raises(CapabilityUnsupported):
            adapter.validate_transition(source, target)


# -- (b) required proof: approved paper trade -----------------------------------------


def test_approved_paper_trade_runs_every_stage(approved, adapter):
    assert approved["final_state"] == "COMPLETED"
    assert approved["flagship_final_state"] == "RECONCILED"
    assert approved["sibling_state_path"] == [
        "RESEARCH", "PROPOSAL", "POLICY", "APPROVAL", "SIMULATED_EXECUTION", "RECONCILE", "COMPLETED",
    ]
    assert approved["flagship_state_path"] == [
        "RESEARCHING", "PROPOSED", "AWAITING_APPROVAL", "SUBMITTED", "FILLED", "RECONCILED",
    ]
    for step in approved["state_trail"]:
        adapter.validate_transition(step["from_state"], step["to_state"])
    assert approved["mode"] == "OFFLINE_SIMULATION"
    assert approved["proposal"]["mode"] == "paper"
    assert approved["policy"]["result"] == "PASS"
    assert approved["policy"]["failed_rule_ids"] == []
    assert approved["policy"]["checks_total"] == 14
    assert approved["approval"]["decision"] == "APPROVE"
    assert approved["approval"]["approver_role"] == "human_approver"
    assert approved["approval"]["approver_id"] != approved["proposal"]["proposer_id"]
    assert approved["approval"]["bound_to_proposal_hash"] is True
    assert approved["policy"]["proposal_hash"] == approved["proposal_hash"] == approved["approval"]["proposal_hash"]
    assert approved["audit"]["chain_valid"] is True and approved["audit"]["entries"] == 15
    events = approved["audit"]["event_types"]
    assert events.index("POLICY_EVALUATED") < events.index("APPROVAL_GRANTED") < events.index("OMS_ORDER_SUBMITTING")
    assert events.index("OMS_ORDER_RESULT") < events.index("OMS_RECONCILED")
    assert approved["executed"] is True


def test_approved_fill_and_reconciliation_match_independent_arithmetic(approved, fixture_data, brokers):
    quote = fixture_data["quotes"]["LSE:ULVR"]
    quantity = Decimal(100)
    ask = Decimal(quote["ask"])
    notional = (quantity * ask).quantize(CENT)
    assert notional == Decimal("4620.00")

    # cheapest eligible broker: flat commission + spread bps on notional
    costs = {
        broker_id: (
            Decimal(b["commission_flat_gbp"]) + (notional * Decimal(b["estimated_spread_bps"]) / Decimal(10000))
        ).quantize(CENT)
        for broker_id, b in brokers.items()
    }
    assert costs == {"ig_paper": Decimal("5.77"), "ibkr_paper": Decimal("3.35")}
    options = approved["allocation_options"]
    assert [o["broker_id"] for o in options] == ["ibkr_paper", "ig_paper"]
    assert {o["broker_id"]: Decimal(o["total_estimated_cost_gbp"]) for o in options} == costs
    assert all(o["eligible"] for o in options)

    (fill,) = approved["fills"]
    assert fill["broker_id"] == "ibkr_paper" and fill["instrument"] == "LSE:ULVR" and fill["side"] == "BUY"
    assert Decimal(fill["quantity"]) == quantity
    assert Decimal(fill["price"]) == ask and fill["price_unit"] == "GBP"
    assert Decimal(fill["gross_amount_gbp"]) == notional
    commission = Decimal(brokers["ibkr_paper"]["commission_flat_gbp"])
    assert Decimal(fill["commission_gbp"]) == commission
    assert fill["simulated"] is True and fill["status"] == "FILLED_PAPER"

    start_cash = Decimal(fixture_data["accounts"]["ibkr_paper"]["cash_gbp"])
    expected_cash = start_cash - notional - commission
    assert expected_cash == Decimal("23378.50")
    recon = approved["reconciliation"]
    assert recon["matched"] is True and recon["discrepancies"] == []
    assert Decimal(recon["actual_cash_gbp"]) == Decimal(recon["expected_cash_gbp"]) == expected_cash
    assert Decimal(recon["actual_position_qty"]) == Decimal(recon["expected_position_qty"]) == quantity


def test_proposal_hash_is_reproducible_outside_the_sibling(approved, adapter):
    proposal = approved["proposal"]
    bound = {
        key: proposal[key]
        for key in (
            "intent_id", "correlation_id", "mode", "broker_id", "account_id", "instrument", "side", "quantity",
            "order_type", "limit_price", "currency", "proposer_id", "proposer_role", "created_utc", "expires_utc",
            "quote_timestamp_utc", "evidence_ids", "config_version", "policy_version",
        )
    }
    recomputed = hashlib.sha256(
        json.dumps(bound, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    assert recomputed == approved["proposal_hash"]
    assert adapter.proposal_hash(proposal) == approved["proposal_hash"]
    tampered = dict(proposal, quantity="150")
    assert adapter.proposal_hash(tampered) != approved["proposal_hash"]
    rerouted = dict(proposal, broker_id="ig_paper", account_id="IG-PAPER-UK-001")
    assert adapter.proposal_hash(rerouted) != approved["proposal_hash"]


# -- (b) required proof: denied trades ---------------------------------------------------


def test_policy_denied_trade_never_reaches_approval_or_execution(denied, fixture_data, config, adapter):
    assert denied["final_state"] == "REJECTED_POLICY"
    assert denied["flagship_final_state"] == "REJECTED"
    assert denied["sibling_state_path"] == ["RESEARCH", "PROPOSAL", "POLICY", "REJECTED_POLICY"]
    assert "APPROVAL" not in denied["sibling_state_path"]
    assert denied["policy"]["result"] == "DENY"
    assert denied["policy"]["security_violation"] is False
    assert denied["approval"] is None
    assert denied["fills"] == [] and denied["execution_receipt"] is None and denied["reconciliation"] is None
    assert denied["executed"] is False
    for step in denied["state_trail"]:
        adapter.validate_transition(step["from_state"], step["to_state"])

    # independent check of the two headline limits
    notional = (Decimal(1000) * Decimal(fixture_data["quotes"]["LSE:ULVR"]["ask"])).quantize(CENT)
    limits = config["risk_limits"]
    assert notional == Decimal("46200.00") > Decimal(limits["max_single_order_notional_gbp"])
    post_cash = Decimal(fixture_data["accounts"]["ibkr_paper"]["cash_gbp"]) - notional - Decimal("1.50")
    assert post_cash == Decimal("-18201.50") < Decimal(limits["min_cash_buffer_gbp"])
    assert denied["policy"]["failed_rule_ids"] == [
        "MAX_SINGLE_ORDER_NOTIONAL", "MIN_CASH_BUFFER", "MAX_BROKER_EXPOSURE_PCT", "MAX_INSTRUMENT_WEIGHT_PCT",
    ]
    failed = {c["rule_id"]: c for c in denied["policy"]["checks"] if not c["passed"]}
    assert Decimal(failed["MAX_SINGLE_ORDER_NOTIONAL"]["measured"]) == notional
    assert Decimal(failed["MIN_CASH_BUFFER"]["measured"]) == post_cash
    events = denied["audit"]["event_types"]
    assert events[-2:] == ["POLICY_EVALUATED", "WORKFLOW_STATE_TRANSITION"]
    assert not [e for e in events if e.startswith(("OMS_", "APPROVAL_"))]


def test_human_rejected_trade_is_not_executed(rejected):
    assert rejected["final_state"] == "REJECTED_APPROVAL"
    assert rejected["flagship_final_state"] == "REJECTED"
    assert rejected["policy"]["result"] == "PASS"
    assert rejected["approval"]["decision"] == "REJECT"
    assert rejected["approval"]["approved"] is False
    assert rejected["approval"]["bound_to_proposal_hash"] is True
    assert rejected["fills"] == [] and rejected["execution_receipt"] is None
    assert rejected["sibling_state_path"][-2:] == ["APPROVAL", "REJECTED_APPROVAL"]
    assert "SIMULATED_EXECUTION" not in rejected["sibling_state_path"]
    assert "APPROVAL_REJECTED" in rejected["audit"]["event_types"]


# -- (c) reusable pieces --------------------------------------------------------------------


def test_approval_is_bound_to_exact_terms_role_and_expiry(adapter, config):
    binding = adapter.approval_binding_check()
    assert binding["original_verified"] is True
    assert binding["approval_proposal_hash"] == binding["proposal_hash"]
    assert binding["tampered_quantity_verified"] is False
    assert "hash mismatch" in binding["tampered_quantity_message"].lower()
    assert binding["tampered_price_verified"] is False
    assert binding["model_approval_blocked"] is True
    assert "no model-controlled approval" in binding["model_approval_message"]
    assert binding["expired_approval_blocked"] is True
    assert "expired" in binding["expired_approval_message"].lower()
    assert binding["approval_ttl_seconds"] == config["approval"]["ttl_seconds"] == 300


def test_compare_broker_allocations_for_a_flagship_instrument(adapter, fixture_data, brokers):
    hsba = make_instrument(instrument_id="EQ-HSBA-XLON", symbol="HSBA", name="HSBC (synthetic)", venue_ids={"XLON": "HSBA.L"})
    options = adapter.compare_broker_allocations(hsba, Side.BUY, Decimal(1000))
    ask = Decimal(fixture_data["quotes"]["LSE:HSBA"]["ask"])
    notional = (Decimal(1000) * ask).quantize(CENT)
    assert notional == Decimal("7140.00")
    assert [o["broker_id"] for o in options] == ["ibkr_paper", "ig_paper"]
    for option in options:
        broker = brokers[option["broker_id"]]
        assert option["instrument"] == "LSE:HSBA" and option["instrument_id"] == "EQ-HSBA-XLON"
        assert option["price_unit"] == "GBP" and Decimal(option["limit_price"]) == ask
        assert Decimal(option["gross_notional_gbp"]) == notional
        spread = (notional * Decimal(broker["estimated_spread_bps"]) / Decimal(10000)).quantize(CENT)
        assert Decimal(option["estimated_spread_cost_gbp"]) == spread
        assert Decimal(option["total_estimated_cost_gbp"]) == Decimal(broker["commission_flat_gbp"]) + spread
        start_cash = Decimal(fixture_data["accounts"][option["broker_id"]]["cash_gbp"])
        assert Decimal(option["post_trade_cash_gbp"]) == start_cash - notional - Decimal(broker["commission_flat_gbp"])
        assert option["eligible"] is True
    explicit = make_instrument(instrument_id="EQ-AZN-XLON", symbol="AZN", venue_ids={"mbatp": "LSE:AZN"})
    assert adapter.compare_broker_allocations(explicit, Side.SELL, Decimal(10))[0]["instrument"] == "LSE:AZN"


# -- unsupported / invalid ---------------------------------------------------------------------


def test_unknown_scenario_is_rejected(adapter):
    with pytest.raises(ValidationFailure) as excinfo:
        adapter.run_reference_workflow("live")
    assert excinfo.value.details["supported"] == ["approved", "policy_denied", "human_rejected"]


def test_unsupported_instruments_and_inputs_are_explicit(adapter):
    vod = make_instrument()  # VOD: listed on XLON but not quoted in the sibling fixture
    with pytest.raises(CapabilityUnsupported) as excinfo:
        adapter.compare_broker_allocations(vod, Side.BUY, Decimal(100))
    assert "LSE:VOD" in excinfo.value.message and "LSE:ULVR" in excinfo.value.details["available"]
    gilt = make_instrument(
        instrument_id="GILT-UKT-2034", symbol="UKT34", asset_class=AssetClass.GILT, venue_ids={}, quote_unit="GBP"
    )
    with pytest.raises(CapabilityUnsupported):
        adapter.compare_broker_allocations(gilt, Side.BUY, Decimal(100))
    hsba = make_instrument(instrument_id="EQ-HSBA-XLON", symbol="HSBA", venue_ids={"XLON": "HSBA.L"})
    with pytest.raises(ValidationFailure):
        adapter.compare_broker_allocations(hsba, Side.BUY, Decimal(0))
    with pytest.raises(ValidationFailure):
        adapter.compare_broker_allocations(hsba, Side.BUY, 100.0)
    with pytest.raises(ValidationFailure):
        adapter.proposal_hash({"intent_id": "x"})
    with pytest.raises(ValidationFailure):
        adapter.proposal_hash(dict(adapter.run_reference_workflow("approved")["proposal"], mode="live"))


# -- determinism and evidence ----------------------------------------------------------------------


@pytest.mark.parametrize("scenario", ["approved", "policy_denied", "human_rejected"])
def test_reference_workflow_is_deterministic(adapter, scenario):
    first = adapter.run_reference_workflow(scenario)
    second = adapter.run_reference_workflow(scenario)
    assert canonical_hash(first) == canonical_hash(second)
    json.dumps(first)  # JSON-safe


def test_self_check_evidence(adapter):
    evidence = adapter.self_check()
    again = adapter.self_check()
    assert evidence.output_sha256 == again.output_sha256 == canonical_hash(evidence.summary)
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert "mbatp.workflow.TradingPlatformWorkflow.run" in evidence.invoked
    summary = evidence.summary
    assert summary["approved"]["reconciled"] is True
    assert summary["approved"]["fill"] == {
        "broker_id": "ibkr_paper", "instrument": "LSE:ULVR", "quantity": "100", "price": "46.2", "commission_gbp": "1.5",
    }
    assert summary["policy_denied"] == {
        "final_state": "REJECTED_POLICY",
        "failed_rule_ids": [
            "MAX_SINGLE_ORDER_NOTIONAL", "MIN_CASH_BUFFER", "MAX_BROKER_EXPOSURE_PCT", "MAX_INSTRUMENT_WEIGHT_PCT",
        ],
        "fills": 0,
    }
    assert summary["human_rejected"]["fills"] == 0
    assert summary["approval_binding"] == {
        "original_verified": True,
        "tampered_quantity_verified": False,
        "tampered_price_verified": False,
        "model_approval_blocked": True,
        "expired_approval_blocked": True,
    }
