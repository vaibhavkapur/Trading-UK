"""Contract tests for project 25: fix-protocol-order-execution-gateway.

Required proof: FIX 4.4 order lifecycle, resend/gap-fill and duplicate
handling (simulated session).

The session runs in-process between the sibling's real initiator gateway and
its mock counterparty over an in-memory transport. A synthetic FIX session is
not evidence of real exchange connectivity.
"""

from __future__ import annotations

import socket
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.helpers import CLOCK, make_instrument, make_order
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    PolicyDenied,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import (
    ExecutionReport,
    IntegrationStatus,
    OrderType,
    Side,
)
from uk_trading.integrations.execution.fix import SYNTHETIC_NOTICE, FIXExecutionAdapter

pytestmark = pytest.mark.sibling

PROJECT_DIR = "fix-protocol-order-execution-gateway"
AZN = make_instrument(
    instrument_id="EQ-AZN-XLON",
    symbol="AZN",
    name="AstraZeneca PLC (synthetic)",
    venue_ids={"XLON": "AZN.L"},
    tick_size=Decimal(1),
)
GOLDEN_FILLS = [(Decimal(600), Decimal(10410)), (Decimal(900), Decimal(10420))]


def order_for(side=Side.BUY, quantity="1500", limit_price="10450", suffix="fix", **kw):
    return make_order(
        AZN,
        broker_id="SIM-FIX",
        venue_id="XLON",
        quantity=quantity,
        side=side,
        limit_price=limit_price,
        suffix=suffix,
        **kw,
    )


def fields(entry):
    return dict(part.split("=", 1) for part in entry["fix"].split("|"))


def of_type(messages, name):
    return [m for m in messages if m["name"] == name]


@pytest.fixture(scope="module")
def adapter(settings) -> FIXExecutionAdapter:
    return FIXExecutionAdapter(settings)


@pytest.fixture(scope="module")
def lifecycle(adapter):
    return adapter.execute_order(
        order_for(),
        AZN,
        fills=GOLDEN_FILLS,
        clock=CLOCK,
        fill_fees=[Decimal("3.12"), Decimal("4.69")],
    )


# -- required proof: order lifecycle ------------------------------------------


def test_new_partial_fill_fill_lifecycle(lifecycle):
    reports = lifecycle["execution_reports"]
    assert all(isinstance(r, ExecutionReport) for r in reports)
    assert [r.exec_type for r in reports] == ["NEW", "PARTIAL_FILL", "FILL"]
    assert [r.sequence for r in reports] == [1, 2, 3]
    assert [r.last_quantity for r in reports] == [Decimal(0), Decimal(600), Decimal(900)]
    assert [r.cumulative_quantity for r in reports] == [
        Decimal(0),
        Decimal(600),
        Decimal(1500),
    ]
    assert [r.leaves_quantity for r in reports] == [
        Decimal(1500),
        Decimal(900),
        Decimal(0),
    ]
    for report in reports:
        assert report.cumulative_quantity + report.leaves_quantity == Decimal(1500)
        assert report.order_id == "ord-test-fix"
        assert report.client_order_id == "cl-test-fix"
        assert report.venue_id == "XLON" and report.broker_id == "SIM-FIX"
        assert report.quote_unit == "GBX"
        assert report.fee_currency == report.settlement_currency == "GBP"
        assert "simulated FIX 4.4" in report.source
    # Prices come back in the instrument's quote unit (pence), not the wire's pounds.
    assert [r.last_price for r in reports] == [None, Decimal(10410), Decimal(10420)]
    assert [r.fee_amount for r in reports] == [Decimal(0), Decimal("3.12"), Decimal("4.69")]
    assert [r.executed_at for r in reports] == [
        CLOCK + timedelta(milliseconds=n) for n in (1, 2, 3)
    ]
    average = (600 * Decimal(10410) + 900 * Decimal(10420)) / 1500
    assert lifecycle["order_state"]["average_price"] == average == Decimal(10416)
    assert lifecycle["order_state"]["fix_ord_status"] == "2"  # Filled
    assert lifecycle["order_state"]["cumulative_quantity"] == Decimal(1500)


def test_exec_ids_come_from_fix_exec_id(lifecycle):
    reports = lifecycle["execution_reports"]
    details = lifecycle["fix_details"]
    assert [d["fix_exec_id"] for d in details] == [
        "EXEC-000001",
        "EXEC-000002",
        "EXEC-000003",
    ]
    assert [r.exec_id for r in reports] == [
        f"cl-test-fix/{d['fix_exec_id']}" for d in details
    ]
    assert len({r.exec_id for r in reports}) == 3
    assert [d["fix_exec_type"] for d in details] == ["0", "F", "F"]
    assert [d["fix_ord_status"] for d in details] == ["0", "1", "2"]
    assert [d["fix_msg_seq_num"] for d in details] == [2, 3, 4]
    execution_reports = of_type(lifecycle["raw_messages"], "ExecutionReport")
    assert [fields(m)["17"] for m in execution_reports] == [
        d["fix_exec_id"] for d in details
    ]


def test_raw_fix_messages_are_returned(lifecycle):
    messages = lifecycle["raw_messages"]
    assert [m["name"] for m in messages] == [
        "Logon",
        "Logon",
        "NewOrderSingle",
        "ExecutionReport",
        "ExecutionReport",
        "ExecutionReport",
        "Logout",
        "Logout",
    ]
    assert all(m["fix"].startswith("8=FIX.4.4|9=") for m in messages)
    assert all(m["delivered"] and not m["poss_dup"] for m in messages)
    new_order = fields(of_type(messages, "NewOrderSingle")[0])
    assert new_order["35"] == "D"
    assert new_order["11"] == "cl-test-fix"
    assert new_order["55"] == "AZN.L"  # instrument.venue_ids["XLON"]
    assert new_order["54"] == "1" and new_order["40"] == "2"
    assert new_order["38"] == "1500"
    assert Decimal(new_order["44"]) == Decimal("104.50")  # 10,450 GBX on the wire as GBP
    assert new_order["15"] == "GBP"
    assert new_order["1"] == "ACC-DEMO-GBP-001"
    fill = fields(of_type(messages, "ExecutionReport")[1])
    assert Decimal(fill["31"]) == Decimal("104.10") and fill["32"] == "600"
    assert fill["14"] == "600" and fill["151"] == "900"
    # Wall-clock tags are masked so the log is reproducible.
    assert new_order["52"] == new_order["60"] == "<wall-clock>"
    assert new_order["10"] == "<checksum>"
    assert lifecycle["masked_tags"]["52"] == "SendingTime"
    sequences = lifecycle["session"]["sequences"]
    assert sequences["in_sync"] is True
    assert sequences["initiator_next_out"] == 4 and sequences["acceptor_next_out"] == 6
    assert lifecycle["session"]["transport"] == "in-memory (no sockets)"
    assert lifecycle["session"]["unexpected_disconnects"] == []


def test_result_states_it_is_not_real_connectivity(lifecycle, adapter):
    assert lifecycle["notice"] == SYNTHETIC_NOTICE
    assert "not evidence of real exchange" in lifecycle["notice"]
    assert SYNTHETIC_NOTICE in adapter.limitations


def test_sell_order_and_partial_only(adapter):
    order = order_for(side=Side.SELL, limit_price="10350", suffix="sell")
    result = adapter.execute_order(
        order, AZN, fills=[(Decimal(600), Decimal(10390))], clock=CLOCK
    )
    reports = result["execution_reports"]
    assert [r.exec_type for r in reports] == ["NEW", "PARTIAL_FILL"]
    assert reports[-1].leaves_quantity == Decimal(900)
    assert reports[-1].fee_amount == Decimal(0)
    assert result["order_state"]["fix_ord_status"] == "1"
    assert fields(of_type(result["raw_messages"], "NewOrderSingle")[0])["54"] == "2"


def test_cancel_remaining_quantity(adapter):
    result = adapter.cancel_order(
        order_for(suffix="cxl"), AZN, clock=CLOCK, fills=[(Decimal(600), Decimal(10410))]
    )
    reports = result["execution_reports"]
    assert [r.exec_type for r in reports] == ["NEW", "PARTIAL_FILL", "CANCELLED"]
    assert reports[-1].cumulative_quantity == Decimal(600)
    assert reports[-1].leaves_quantity == Decimal(0)
    assert result["cancel_client_order_id"] == "cl-test-cxl-CXL"
    cancel = fields(of_type(result["raw_messages"], "OrderCancelRequest")[0])
    assert cancel["35"] == "F"
    assert cancel["41"] == "cl-test-cxl" and cancel["11"] == "cl-test-cxl-CXL"
    assert result["order_state"]["fix_ord_status"] == "4"  # Canceled


# -- required proof: resend / gap fill / duplicates -------------------------------


def test_sequence_gap_is_recovered_without_duplicating_state(adapter):
    result = adapter.sequence_gap_recovery()
    assert result["passed"] is True
    assert result["dropped_acceptor_seqs"] == [2, 3]
    assert result["status_before_recovery"] == "A"  # PendingNew: the ack was lost
    assert result["status_after_recovery"] == "1"  # PartiallyFilled
    assert result["cumulative_quantity"] == Decimal(600)
    assert result["leaves_quantity"] == Decimal(900)
    assert result["executions_applied"] == ["EXEC-000001", "EXEC-000002"]
    assert result["application_state_duplicated"] is False
    metrics = result["metrics"]
    assert metrics["fault_injected_drops"] == 2
    assert metrics["sequence_gaps_detected"] == 1
    assert metrics["resend_requests_sent"] == 1
    assert metrics["gap_fills_sent"] == metrics["gap_fills_received"] == 1
    assert metrics["app_messages_resent"] == 2
    assert metrics["poss_dup_ignored"] == 1  # the resend of the already-processed fill
    assert metrics["duplicate_exec_id_suppressed"] == 0
    assert result["sequences"]["in_sync"] is True
    messages = result["raw_messages"]
    resend = fields(of_type(messages, "ResendRequest")[0])
    assert resend["35"] == "2" and resend["7"] == "2" and resend["16"] == "0"
    gap_fill = fields(of_type(messages, "SequenceReset")[0])
    assert gap_fill["123"] == "Y" and gap_fill["43"] == "Y"
    assert gap_fill["34"] == "2" and gap_fill["36"] == "3"
    resent = [m for m in of_type(messages, "ExecutionReport") if m["poss_dup"]]
    assert [m["seq"] for m in resent] == [3, 4]
    assert all(fields(m)["43"] == "Y" for m in resent)


def test_duplicate_exec_id_is_not_applied_twice(adapter):
    result = adapter.duplicate_execution_handling()
    assert result["passed"] is True
    assert result["duplicate_exec_id"] == "EXEC-000003"
    assert result["duplicate_msg_seq_num"] == 5  # a fresh sequence number
    assert result["duplicate_detected"] is True
    assert result["applied_twice"] is False
    assert result["duplicates_suppressed"] == 1
    assert result["executions_before"] == result["executions_after"]
    assert len(result["executions_after"]) == 3
    assert result["cumulative_quantity_before"] == Decimal(1500)
    assert result["cumulative_quantity_after"] == Decimal(1500)
    assert result["average_price_after"] == Decimal(10416)
    assert result["sequences"]["in_sync"] is True
    same_exec = [
        m for m in of_type(result["raw_messages"], "ExecutionReport")
        if fields(m)["17"] == "EXEC-000003"
    ]
    assert [m["seq"] for m in same_exec] == [4, 5]
    assert not any(m["poss_dup"] for m in same_exec)


def test_reject_scenario(adapter):
    result = adapter.reject_scenario()
    assert result["passed"] is True
    assert result["venue_reject"]["exec_type"] == "REJECTED"
    assert result["venue_reject"]["reject_reason"] == "Simulated venue halt"
    assert result["venue_reject"]["cumulative_quantity"] == Decimal(0)
    assert result["venue_reject"]["leaves_quantity"] == Decimal(0)
    assert [r.exec_type for r in result["execution_reports"]] == ["REJECTED"]
    rejected = fields(of_type(result["raw_messages"], "ExecutionReport")[0])
    assert rejected["150"] == "8" and rejected["39"] == "8" and rejected["103"] == "2"
    assert result["gateway_pre_trade_block"] == {
        "code": "PRICE_COLLAR_BREACH",
        "fix_message_sent": False,
    }


def test_reconnect_recovers_a_fill_missed_while_offline(adapter):
    result = adapter.reconnect_scenario()
    assert result["passed"] is True
    assert result["cumulative_quantity_while_offline"] == Decimal(0)
    assert result["status_after_reconnect"] == "1"
    assert result["cumulative_quantity_after_reconnect"] == Decimal(600)
    assert result["executions_applied"] == ["EXEC-000001", "EXEC-000002"]
    assert result["metrics"]["resend_requests_sent"] == 1
    assert result["sequences"]["in_sync"] is True
    logons = of_type(result["raw_messages"], "Logon")
    assert len(logons) == 4
    assert "141" not in fields(logons[2])  # the reconnect does not reset sequences
    offline = [m for m in result["raw_messages"] if not m["delivered"]]
    assert [m["name"] for m in offline] == ["ExecutionReport"]


# -- invalid and unsupported inputs ---------------------------------------------


def test_invalid_inputs_are_rejected(adapter):
    order = order_for(suffix="bad")
    with pytest.raises(ValidationFailure):  # fills exceed the order quantity
        adapter.execute_order(
            order, AZN, fills=[(Decimal(1000), Decimal(10410))] * 2, clock=CLOCK
        )
    with pytest.raises(ValidationFailure):  # buy filled above its limit
        adapter.execute_order(
            order, AZN, fills=[(Decimal(100), Decimal(10451))], clock=CLOCK
        )
    with pytest.raises(ValidationFailure):
        adapter.execute_order(order, AZN, fills=[(Decimal(100), 10410.0)], clock=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.execute_order(
            order, AZN, fills=GOLDEN_FILLS, clock=CLOCK, fill_fees=[Decimal(1)]
        )
    with pytest.raises(ValidationFailure):
        adapter.execute_order(
            order, AZN, fills=GOLDEN_FILLS, clock=CLOCK.replace(tzinfo=None)
        )
    market = order_for(suffix="mkt", order_type=OrderType.MARKET, limit_price=None)
    with pytest.raises(ValidationFailure):  # no reference price for the gateway's gate
        adapter.execute_order(market, AZN, fills=[], clock=CLOCK)
    other = make_instrument(instrument_id="EQ-OTHER", venue_ids={"XLON": "OTH.L"})
    with pytest.raises(ValidationFailure):
        adapter.execute_order(order, other, fills=[], clock=CLOCK)


def test_unsupported_venue_and_gateway_limits(adapter):
    unmapped = make_instrument(
        instrument_id="EQ-AZN-XLON", symbol="AZN", venue_ids={"CHIX": "AZNl"}
    )
    with pytest.raises(CapabilityUnsupported):
        adapter.execute_order(order_for(), unmapped, fills=[], clock=CLOCK)
    # The FIX gateway's own pre-trade gate caps order quantity at 100,000.
    huge = order_for(quantity="100001", limit_price="10", suffix="huge")
    with pytest.raises(PolicyDenied) as raised:
        adapter.execute_order(huge, AZN, fills=[], clock=CLOCK)
    assert raised.value.details["code"] == "MAX_QTY_EXCEEDED"


def test_market_order_with_reference_price(adapter):
    market = order_for(suffix="mkt", order_type=OrderType.MARKET, limit_price=None)
    result = adapter.execute_order(
        market,
        AZN,
        fills=[(Decimal(1500), Decimal(10402))],
        clock=CLOCK,
        reference_price=Decimal(10400),
    )
    assert [r.exec_type for r in result["execution_reports"]] == ["NEW", "FILL"]
    new_order = fields(of_type(result["raw_messages"], "NewOrderSingle")[0])
    assert new_order["40"] == "1" and "44" not in new_order


# -- no sockets, determinism, registry -------------------------------------------


def test_no_socket_is_opened(adapter, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("the simulated FIX session must not open sockets")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    result = adapter.execute_order(
        order_for(suffix="nosock"), AZN, fills=GOLDEN_FILLS, clock=CLOCK
    )
    assert result["order_state"]["fix_ord_status"] == "2"
    assert adapter.sequence_gap_recovery()["passed"] is True


def test_results_are_deterministic(adapter, lifecycle):
    again = adapter.execute_order(
        order_for(),
        AZN,
        fills=GOLDEN_FILLS,
        clock=CLOCK,
        fill_fees=[Decimal("3.12"), Decimal("4.69")],
    )
    assert canonical_hash(again) == canonical_hash(lifecycle)
    for scenario in (
        adapter.sequence_gap_recovery,
        adapter.duplicate_execution_handling,
        adapter.reject_scenario,
        adapter.reconnect_scenario,
    ):
        assert canonical_hash(scenario()) == canonical_hash(scenario())


def test_registry_resolves_adapter_and_self_check(registry):
    assert registry.adapter_class(25) is FIXExecutionAdapter
    adapter = registry.get(25)
    assert adapter.project_dir == PROJECT_DIR
    evidence = adapter.self_check()
    assert evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.summary["lifecycle"]["exec_types"] == ["NEW", "PARTIAL_FILL", "FILL"]
    assert evidence.summary["lifecycle"]["message_types"] == [
        "A", "A", "D", "8", "8", "8", "5", "5",
    ]
    assert evidence.summary["sequence_gap_recovery"]["passed"] is True
    assert evidence.summary["duplicate_execution_handling"]["duplicates_suppressed"] == 1
    assert evidence.output_sha256 == adapter.self_check().output_sha256
