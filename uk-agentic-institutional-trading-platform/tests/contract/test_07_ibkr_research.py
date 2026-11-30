"""Contract tests: project 7 ``interactive-brokers-mcp-integration`` through ``IBKRResearchTools``.

The required proof is fixture-backed evidence and a paper (non-executing)
proposal produced by the installed sibling package -- explicitly *not* an
assumed live IBKR MCP session.
"""

from __future__ import annotations

import json
import urllib.request
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_HALF_EVEN, Decimal

import ibkr_mcp_client.mcp.transport as sibling_transport
import pytest

from tests.helpers import CLOCK
from uk_trading.domain.errors import (
    IntegrationFailure,
    MissingMarketData,
    ToolDenied,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import IntegrationStatus, ResearchEvidence
from uk_trading.integrations.mcp.base import LOOKAHEAD_LIMITATION, parse_utc
from uk_trading.integrations.mcp.ibkr_research import IBKRResearchTools

pytestmark = pytest.mark.sibling

READ_TOOLS = [
    "ibkr_get_account_summary",
    "ibkr_get_market_snapshots",
    "ibkr_get_positions",
    "ibkr_get_security_research",
]
# The offline test double advertises no write tools; these are the kind of names a
# broker MCP server could expose and that must never be callable through the adapter.
WRITE_TOOLS = [
    "ibkr_place_live_order",
    "ibkr_place_order",
    "ibkr_cancel_order",
    "ibkr_modify_order",
    "ibkr_submit_paper_proposal",
    "ibkr_transfer_funds",
]
FIXTURE_CLOCK = "2026-11-28T14:30:00Z"
AFTER_FIXTURE = parse_utc("2026-11-28T14:30:00Z", field="test")
WEIGHT = Decimal("0.0001")
PENNY = Decimal("0.01")


@pytest.fixture(scope="module")
def adapter(settings) -> IBKRResearchTools:
    return IBKRResearchTools(settings)


@pytest.fixture()
def wire(monkeypatch):
    """Record every JSON-RPC request that reaches the sibling's offline transport."""
    sent = []
    original = sibling_transport.FakeIBKRMCPTransport.send

    def spy(self, request, session):
        sent.append((request.method, dict(request.params)))
        return original(self, request, session)

    monkeypatch.setattr(sibling_transport.FakeIBKRMCPTransport, "send", spy)
    return sent


def _tool_calls(sent):
    return [params["name"] for method, params in sent if method == "tools/call"]


def _fixture(adapter: IBKRResearchTools, name: str):
    return json.loads((adapter.project_path / "fixtures" / name).read_text(encoding="utf-8"))


def _independent_valuation(adapter: IBKRResearchTools):
    """NAV and weights recomputed from the raw fixture files with plain Decimal arithmetic."""
    portfolio = _fixture(adapter, "portfolio_uk_concentrated.json")
    market = _fixture(adapter, "market_snapshots.json")
    fx = {ccy: Decimal(rate) for ccy, rate in market["fx_rates_to_base"].items()}
    values = {}
    for position in portfolio["positions"]:
        price = Decimal(market["snapshots"][position["symbol"]]["last_price"])
        value = Decimal(position["quantity"]) * price * fx[position["currency"]]
        values[position["symbol"]] = value.quantize(PENNY, ROUND_HALF_EVEN)
    cash = sum(Decimal(amount) * fx[ccy] for ccy, amount in portfolio["cash_balances_by_currency"].items())
    nav = sum(values.values()) + cash
    weights = {symbol: (value / nav).quantize(WEIGHT, ROUND_HALF_EVEN) for symbol, value in values.items()}
    return nav, values, weights, market


# -- registry and offline-only construction -----------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(7) is IBKRResearchTools
    descriptor = registry.get(7).describe()
    assert descriptor.transport == "python-import"
    assert descriptor.language == "python"
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert any("no live IBKR MCP session" in note for note in descriptor.limitations)


def test_tools_come_from_the_sibling_offline_test_double(adapter, wire):
    tools = adapter.list_tools()
    assert tools["live_mcp_session"] is False
    assert tools["server_mode"] == "offline_mock"
    assert tools["server_info"]["name"] == "synthetic-offline-mcp-test-double"
    assert "not IBKR's official MCP server" in tools["server_info"]["disclaimer"]
    assert tools["advertised"] == tools["allowed"] == READ_TOOLS
    assert tools["excluded"] == []
    assert all(tool["read_only"] is True and tool["schema_version"] == "1.0.0" for tool in tools["tools"])
    assert tools["fixture_clock"] == FIXTURE_CLOCK
    assert [method for method, _ in wire] == ["initialize", "tools/list"]


def test_no_network_transport_is_ever_constructed(adapter, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("a network path was used by the offline adapter")

    monkeypatch.setattr(sibling_transport.OfficialIBKRMCPTransport, "__init__", forbidden)
    monkeypatch.setattr(urllib.request, "urlopen", forbidden)
    monkeypatch.setenv("IBKR_MCP_ACCESS_TOKEN", "must-never-be-read")
    evidence = adapter.self_check()
    assert evidence.summary["live_mcp_session"] is False
    assert "must-never-be-read" not in json.dumps(evidence.model_dump(mode="json"))


# -- generic tool calls -------------------------------------------------------


def test_read_only_tool_call_returns_fixture_payload_and_citation(adapter, wire):
    result = adapter.call("ibkr_get_market_snapshots", {"symbols": ["AZN.L", "HSBA.L"], "base_currency": "GBP"})
    expected = _fixture(adapter, "market_snapshots.json")
    assert result["live_mcp_session"] is False and result["server_mode"] == "offline_mock"
    assert result["payload"]["snapshots"]["AZN.L"] == expected["snapshots"]["AZN.L"]
    assert result["payload"]["snapshots"]["HSBA.L"]["last_price"] == "7.00"
    assert result["citation"]["tool_name"] == "ibkr_get_market_snapshots"
    assert result["citation"]["source_as_of_utc"] == "2026-11-28T14:29:15Z"
    assert result["citation"]["fetched_at_utc"] == FIXTURE_CLOCK
    assert result["tool_calls"] == ["ibkr_get_market_snapshots"] == _tool_calls(wire)


@pytest.mark.parametrize("tool", WRITE_TOOLS)
def test_write_tools_are_denied_before_the_transport_is_reached(adapter, wire, tool):
    with pytest.raises(ToolDenied) as excinfo:
        adapter.call(tool, {"symbol": "AZN.L", "qty": "100"})
    assert tool in excinfo.value.message
    assert wire == []  # not even the handshake: denied by the sibling allowlist first


@pytest.mark.parametrize(
    "tool, arguments",
    [
        ("ibkr_get_positions", {}),
        ("ibkr_get_positions", {"account_id": 9990001}),
        ("ibkr_get_positions", {"account_id": "DU9990001", "include_orders": True}),
        ("ibkr_get_security_research", {"symbols": "AZN.L"}),
    ],
)
def test_arguments_failing_the_tool_schema_are_rejected_before_the_call(adapter, wire, tool, arguments):
    with pytest.raises(ValidationFailure) as excinfo:
        adapter.call(tool, arguments)
    assert excinfo.value.details["tool"] == tool
    assert _tool_calls(wire) == []


# -- portfolio analytics: known answers ---------------------------------------


def test_portfolio_analytics_matches_independent_valuation(adapter):
    result = adapter.portfolio_analytics()
    nav, values, weights, market = _independent_valuation(adapter)
    assert result["kind"] == "portfolio_analytics" and result["live_mcp_session"] is False
    assert result["account_id"] == "DU9990001" and result["base_currency"] == "GBP"
    assert Decimal(result["nav_base"]) == nav == Decimal("114640.00")
    assert Decimal(result["invested_value_base"]) == sum(values.values()) == Decimal("110140.00")
    assert Decimal(result["cash_value_base"]) == Decimal("4500.00")
    holdings = {h["symbol"]: h for h in result["holdings"]}
    for symbol, value in values.items():
        assert Decimal(holdings[symbol]["market_value_base"]) == value
        assert Decimal(holdings[symbol]["weight_of_nav"]) == weights[symbol]
    assert weights["AZN.L"] == Decimal("0.3245")
    hhi = sum((value / nav) ** 2 for value in values.values()).quantize(WEIGHT, ROUND_HALF_EVEN)
    assert Decimal(result["hhi_nav"]) == hhi == Decimal("0.2153")
    assert Decimal(result["top1_weight"]) == max(weights.values())
    assert [f"{b['rule_id']}:{b['subject']}" for b in result["breaches"]] == [
        "SINGLE_NAME_CONCENTRATION:AZN.L",
        "SINGLE_NAME_CONCENTRATION:MSFT",
        "SECTOR_CONCENTRATION:Technology",
        "PORTFOLIO_HHI:PORTFOLIO",
    ]
    # Evaluated at the sibling fixture clock, which is returned rather than hidden.
    assert result["evaluated_at_utc"] == result["fixture_clock"] == FIXTURE_CLOCK
    assert result["market_as_of_utc"] == market["as_of_utc"]
    assert set(result["tool_calls"]) <= set(READ_TOOLS)
    body = {key: value for key, value in result.items() if key != "result_sha256"}
    assert result["result_sha256"] == canonical_hash(body)


def test_unknown_account_is_rejected_explicitly(adapter, wire):
    with pytest.raises(ValidationFailure) as excinfo:
        adapter.portfolio_analytics("U1234567")
    assert excinfo.value.details["known_accounts"] == ["DU9990001"]
    with pytest.raises(ValidationFailure):
        adapter.paper_rebalance_proposal("U1234567")
    assert wire == []


# -- security research evidence -----------------------------------------------


def test_security_research_returns_fixture_backed_evidence(adapter):
    records = adapter.security_research(["AZN.L", "HSBA.L", "SHEL.L"], as_of=CLOCK)
    assert [type(r) for r in records] == [ResearchEvidence] * 3
    notes = {item["symbol"]: item for item in _fixture(adapter, "research_notes.json")["items"]}
    for record in records:
        symbol = record.payload["symbol"]
        note = notes[symbol]
        assert record.payload["item"] == {key: note[key] for key in record.payload["item"]}
        assert record.effective_time == parse_utc(note["as_of_utc"], field="fixture note")
        assert record.availability_time == parse_utc("2026-11-28T14:25:00Z", field="feed as_of")
        assert record.retrieval_time == CLOCK
        assert record.checksum == canonical_hash(record.payload)
        assert record.payload["live_mcp_session"] is False and record.payload["server_mode"] == "offline_mock"
        assert record.payload["tool"] == "ibkr_get_security_research"
        assert f"symbol={symbol}" in record.source_ref and "server_mode=offline_mock" in record.source_ref
        assert any("no live IBKR MCP session" in limitation for limitation in record.limitations)
        # The sibling fixtures are dated after the flagship scenario clock: flagged, never hidden.
        assert record.payload["point_in_time"]["valid_for_supplied_clock"] is False
        assert LOOKAHEAD_LIMITATION in record.limitations
    assert records[0].payload["item"]["pe_ratio"] == "18.40"
    assert "P/E 18.40, dividend yield 2.15%" in records[0].claims[0]

    on_time = adapter.security_research(["AZN.L"], as_of=AFTER_FIXTURE)[0]
    assert on_time.payload["point_in_time"] == {"valid_for_supplied_clock": True, "age_seconds_at_supplied_clock": 600}
    assert LOOKAHEAD_LIMITATION not in on_time.limitations


def test_research_evidence_does_not_depend_on_the_batch_it_was_requested_in(adapter):
    alone = adapter.security_research(["HSBA.L"], as_of=CLOCK)[0]
    batched = adapter.security_research(["AZN.L", "HSBA.L", "HSBA.L"], as_of=CLOCK)
    assert [r.payload["symbol"] for r in batched] == ["AZN.L", "HSBA.L"]
    assert batched[1].canonical_hash() == alone.canonical_hash()


@pytest.mark.parametrize("symbol", ["VOD.L", "BARC.L", "ULVR.L", "ISF.L"])
def test_symbol_without_a_fixture_note_is_missing_data_not_an_empty_result(adapter, symbol):
    with pytest.raises(MissingMarketData) as excinfo:
        adapter.security_research(["AZN.L", symbol], as_of=CLOCK)
    assert excinfo.value.details["symbol"] == symbol


def test_invalid_research_requests_are_rejected(adapter, wire):
    for symbols in ([], "AZN.L", ["AZN.L", ""], [None]):
        with pytest.raises(ValidationFailure):
            adapter.security_research(symbols, as_of=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.security_research(["AZN.L"], as_of=datetime(2026, 11, 27, 9, 30))
    assert wire == []


def test_injected_research_text_is_quarantined_by_the_sibling_and_surfaces_as_an_error(adapter, monkeypatch):
    original = sibling_transport.FakeIBKRMCPTransport.from_fixture_config.__func__

    def poisoned(cls, fixtures, **kwargs):
        kwargs["research_override_path"] = adapter.project_path / "fixtures" / "malicious_tool_outputs.json"
        return original(cls, fixtures, **kwargs)

    monkeypatch.setattr(sibling_transport.FakeIBKRMCPTransport, "from_fixture_config", classmethod(poisoned))
    with pytest.raises(IntegrationFailure, match="quarantined"):
        adapter.security_research(["AZN.L"], as_of=CLOCK)


# -- paper proposal -----------------------------------------------------------


def test_paper_rebalance_proposal_is_non_executing_and_matches_independent_trim_sizes(adapter, wire):
    proposal = adapter.paper_rebalance_proposal()
    assert proposal["kind"] == "paper_rebalance_proposal"
    assert proposal["intent_mode"] == "PAPER_PROPOSAL_ONLY"
    assert proposal["approval_status"] == "PENDING_HUMAN_REVIEW"
    assert proposal["model_approved"] is False
    assert proposal["executable"] is False and proposal["transmitted_to_broker"] is False
    assert proposal["requires_human_review"] is True
    assert proposal["live_mcp_session"] is False and proposal["server_mode"] == "offline_mock"
    assert proposal["policy_passed"] is True
    assert all(check["passed"] for check in proposal["policy_checks"])
    assert {leg["intent_mode"] for leg in proposal["legs"]} == {"PAPER_PROPOSAL_ONLY"}

    # Independent arithmetic: sell enough whole shares to bring each breaching name to the 20% cap.
    nav, values, _weights, market = _independent_valuation(adapter)
    cap = (nav * Decimal("0.2000")).quantize(PENNY, ROUND_HALF_EVEN)
    fx = {ccy: Decimal(rate) for ccy, rate in market["fx_rates_to_base"].items()}
    legs = {(leg["side"], leg["symbol"]): leg for leg in proposal["legs"]}
    for symbol, currency in (("AZN.L", "GBP"), ("MSFT", "USD")):
        unit_price = Decimal(market["snapshots"][symbol]["last_price"]) * fx[currency]
        shares = ((values[symbol] - cap) / unit_price).to_integral_value(rounding=ROUND_CEILING)
        leg = legs[("SELL", symbol)]
        assert Decimal(leg["quantity"]) == shares
        assert Decimal(leg["estimated_notional_base"]) == (shares * unit_price).quantize(PENNY, ROUND_HALF_EVEN)
    assert [f"{leg['side']} {leg['quantity']} {leg['symbol']}" for leg in proposal["legs"]] == [
        "SELL 119 AZN.L",
        "SELL 27 MSFT",
        "BUY 138 VWRL.L",
        "BUY 1080 ISF.L",
    ]
    assert proposal["post_trade_hhi_nav"] == "0.1527" and proposal["post_trade_breaches"] == []
    assert proposal["pre_trade"]["hhi_nav"] == "0.2153" and len(proposal["pre_trade"]["breaches"]) == 4
    assert proposal["created_at_utc"] == proposal["fixture_clock"] == FIXTURE_CLOCK
    assert any("PAPER-ONLY" in note for note in proposal["notes"])
    # Producing the proposal only read data: every tool call is a read-only allowlisted tool.
    assert set(_tool_calls(wire)) == set(READ_TOOLS) == set(proposal["tool_calls"])
    body = {key: value for key, value in proposal.items() if key != "result_sha256"}
    assert proposal["result_sha256"] == canonical_hash(body)


def test_the_adapter_offers_no_way_to_request_a_live_or_model_approved_proposal(adapter):
    with pytest.raises(TypeError):
        adapter.paper_rebalance_proposal(requested_intent_mode="LIVE_EXECUTION")  # type: ignore[call-arg]
    with pytest.raises(TypeError):
        adapter.paper_rebalance_proposal(model_approved=True)  # type: ignore[call-arg]


# -- determinism and the required proof ---------------------------------------


def test_results_are_deterministic(adapter):
    assert canonical_hash(adapter.portfolio_analytics()) == canonical_hash(adapter.portfolio_analytics())
    assert canonical_hash(adapter.paper_rebalance_proposal()) == canonical_hash(adapter.paper_rebalance_proposal())
    first = adapter.security_research(["AZN.L", "SHEL.L"], as_of=CLOCK)
    second = adapter.security_research(["AZN.L", "SHEL.L"], as_of=CLOCK)
    assert [r.canonical_hash() for r in first] == [r.canonical_hash() for r in second]
    assert [r.evidence_id for r in first] == [r.evidence_id for r in second]


def test_self_check_proves_fixture_evidence_and_a_paper_proposal(adapter):
    evidence = adapter.self_check()
    assert evidence.project_number == 7 and evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.transport == "python-import"
    assert evidence.output_sha256 == canonical_hash(evidence.summary)
    summary = evidence.summary
    assert summary["live_mcp_session"] is False and summary["server_mode"] == "offline_mock"
    assert summary["allowed_tools"] == READ_TOOLS
    assert summary["analytics"]["nav_base"] == "114640.00"
    assert [item["symbol"] for item in summary["research"]] == ["AZN.L", "HSBA.L", "SHEL.L"]
    assert summary["paper_proposal"]["intent_mode"] == "PAPER_PROPOSAL_ONLY"
    assert summary["paper_proposal"]["executable"] is False
    assert summary["paper_proposal"]["legs"][0] == "SELL 119 AZN.L"
    assert summary["write_tool_denied"] == {"tool": "ibkr_place_live_order", "denied": True}
    assert "ibkr_mcp_client.workflows.rebalance.generate_paper_rebalance_proposal" in evidence.invoked
    assert any("no live IBKR MCP session" in note for note in evidence.limitations)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
