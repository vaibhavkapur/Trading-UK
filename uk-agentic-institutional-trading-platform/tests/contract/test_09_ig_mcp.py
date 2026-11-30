"""Contract tests: project 9 ``ig-mcp-server`` through ``IGMCPClient``.

Covers read-only derivative research over the real stdio server and the
bounded sizing calculation, which must never create a proposal record.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

import pytest

from tests.helpers import CLOCK
from uk_trading.domain.errors import (
    IntegrationFailure,
    IntegrationTimeout,
    MissingMarketData,
    ToolDenied,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import IntegrationStatus, ResearchEvidence
from uk_trading.integrations.mcp.ig import IGMCPClient
from uk_trading.integrations.mcp.stdio_client import (
    McpStdioClient,
    looks_like_write_tool,
)
from uk_trading.integrations.process import resolve_toolchain_binary

pytestmark = pytest.mark.sibling

ADVERTISED = [
    "create_demo_proposal",
    "execute_demo_proposal",
    "get_deal_confirmation",
    "get_market",
    "get_positions",
    "get_sentiment",
    "search_markets",
]
ALLOWED = ["get_market", "get_positions", "get_sentiment", "search_markets"]
EXCLUDED = sorted(IGMCPClient.excluded_tools)
FTSE_BET = "IX.D.FTSE.DAILY.IP"
FTSE_CFD = "IX.D.FTSE.CFD.IP"
PROPOSAL_ARGS = {
    "intent": "PAPER",
    "epic": FTSE_BET,
    "direction": "BUY",
    "size": "2",
    "stopDistancePoints": "40",
    "rationale": "contract test",
}


@pytest.fixture(scope="module")
def adapter(settings) -> IGMCPClient:
    return IGMCPClient(settings)


@pytest.fixture()
def wire(monkeypatch):
    """Record every JSON-RPC request the stdio client writes to a server."""
    sent = []
    original = McpStdioClient._request

    def spy(self, method, params):
        sent.append((method, dict(params)))
        return original(self, method, params)

    monkeypatch.setattr(McpStdioClient, "_request", spy)
    return sent


def _tool_calls(sent):
    return [params["name"] for method, params in sent if method == "tools/call"]


def _sibling_state(project: Path):
    files = sorted(
        (str(p.relative_to(project)), p.stat().st_size, p.stat().st_mtime_ns)
        for p in (project / "artifacts").rglob("*")
        if p.is_file()
    )
    return sorted(p.name for p in project.iterdir()), files


def _market_fixture(adapter: IGMCPClient, epic: str):
    markets = json.loads((adapter.project_path / "fixtures" / "markets.json").read_text(encoding="utf-8"))["markets"]
    return next(m for m in markets if m["epic"] == epic)


# -- registry and discovery ---------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(9) is IGMCPClient
    descriptor = registry.get(9).describe()
    assert descriptor.transport == "mcp-stdio"
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert "size_proposal" in descriptor.operations


def test_real_stdio_round_trip_lists_and_classifies_tools(adapter):
    tools = adapter.list_tools()
    assert tools["server"] == {"name": "ig-mcp-server", "version": "0.1.0"}
    assert tools["advertised"] == ADVERTISED
    assert tools["allowed"] == ALLOWED
    assert tools["excluded"] == EXCLUDED == ["create_demo_proposal", "execute_demo_proposal", "get_deal_confirmation"]
    assert set(tools["excluded_reasons"]) == set(EXCLUDED)
    # The proposal tool is not a reviewed-pure calculator: nothing with a write marker is allowlisted.
    assert tools["reviewed_pure_tools"] == []
    assert not any(looks_like_write_tool(name) for name in tools["allowed"])


# -- read-only research -------------------------------------------------------


def test_market_research_matches_the_sibling_fixture(adapter):
    evidence = adapter.market_research(FTSE_BET, as_of=CLOCK)
    assert isinstance(evidence, ResearchEvidence)
    fixture = _market_fixture(adapter, FTSE_BET)
    market = evidence.payload["data"]["market"]
    for key in ("bid", "offer", "productType", "marketStatus", "valueOfOnePip", "marginFactor", "contractSize"):
        assert market[key] == fixture[key]
    assert market["dealingRules"] == fixture["dealingRules"]
    assert market["freshness"]["state"] == "FRESH"
    assert market["freshness"]["quoteAgeMs"] == fixture["quoteAgeMs"] == 1200
    # Relative fixture quote age anchored to the supplied clock; no wall-clock field survives.
    assert evidence.effective_time == CLOCK - timedelta(milliseconds=1200)
    assert evidence.retrieval_time == CLOCK
    assert evidence.payload["point_in_time"] == {"valid_for_supplied_clock": True, "age_seconds_at_supplied_clock": 1}
    assert "updateTimeUtc" not in market and "evaluatedAtUtc" not in market["freshness"]
    assert evidence.checksum == canonical_hash(evidence.payload)
    assert evidence.source_ref.startswith("mcp-stdio://ig-mcp-server/ig-mcp-server/get_market")
    assert "bid 8245.5 / offer 8246.5 points" in evidence.claims[0]


def test_search_sentiment_and_exposure_are_read_only_evidence(adapter, wire):
    found = adapter.search_markets("FTSE", as_of=CLOCK)
    assert [m["epic"] for m in found.payload["data"]["markets"]] == [FTSE_BET, FTSE_CFD]
    assert found.effective_time == CLOCK - timedelta(milliseconds=1500)  # oldest quote in the result

    mood = adapter.sentiment("FTSE", as_of=CLOCK)
    assert mood.payload["data"]["sentiment"]["longPositionPercentage"] == 61
    assert mood.payload["data"]["sentiment"]["shortPositionPercentage"] == 39

    exposure = adapter.exposure(as_of=CLOCK)
    aggregate = exposure.payload["data"]["aggregate"]
    # Independent arithmetic from the fixtures: size * contractSize * mark (BUY marks at bid, SELL at offer).
    ftse = Decimal("2.0") * Decimal("8245.5")
    cable = Decimal("1.5") * Decimal("12685.1")
    assert Decimal(aggregate["grossExposureGbp"]) == (ftse + cable).quantize(Decimal("0.01")) == Decimal("35518.65")
    assert Decimal(aggregate["netExposureGbp"]) == (ftse - cable).quantize(Decimal("0.01"))
    assert _tool_calls(wire) == ["search_markets", "get_sentiment", "get_positions"]


def test_arguments_failing_the_advertised_schema_are_rejected_before_the_call(adapter, wire):
    for tool, arguments in (
        ("get_market", {}),
        ("get_market", {"epic": ""}),
        ("get_market", {"epic": FTSE_BET, "expand": True}),
        ("search_markets", {"searchTerm": "FTSE", "limit": 500}),
        ("get_sentiment", {"marketId": 42}),
    ):
        with pytest.raises(ValidationFailure) as excinfo:
            adapter.call(tool, arguments)
        assert excinfo.value.details["tool"] == tool
    assert _tool_calls(wire) == []


def test_unsupported_market_and_missing_sentiment_are_explicit_errors(adapter):
    with pytest.raises(MissingMarketData) as excinfo:
        adapter.market_research("IX.D.DAX.DAILY.IP", as_of=CLOCK)
    assert excinfo.value.details["server_error_code"] == "MARKET_NOT_FOUND"
    with pytest.raises(MissingMarketData):
        adapter.sentiment("SHEL-NO-SENTIMENT", as_of=CLOCK)
    with pytest.raises(MissingMarketData):
        adapter.search_markets("no-such-market", as_of=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.market_research(FTSE_BET, as_of=datetime(2026, 11, 27, 9, 30))


# -- write tools --------------------------------------------------------------


@pytest.mark.parametrize("tool", EXCLUDED)
def test_excluded_write_tool_is_denied_without_starting_a_server(adapter, monkeypatch, tool):
    started = []
    monkeypatch.setattr(McpStdioClient, "start", lambda self: started.append(self))
    with pytest.raises(ToolDenied) as excinfo:
        adapter.call(tool, dict(PROPOSAL_ARGS))
    assert excinfo.value.details["tool"] == tool
    assert started == []


@pytest.mark.parametrize("tool", EXCLUDED)
def test_excluded_write_tool_is_denied_inside_a_live_session_before_reaching_the_server(adapter, wire, tool):
    with adapter.session() as session:
        before = session.call("get_positions", {})["aggregate"]["positionCount"]
        with pytest.raises(ToolDenied):
            session.call(tool, dict(PROPOSAL_ARGS))
        assert {"tool": tool, "outcome": "DENIED"} in session.client.calls
        assert session.call("get_positions", {})["aggregate"]["positionCount"] == before == 2
    assert _tool_calls(wire) == ["get_positions", "get_positions"]


def test_the_proposal_tool_cannot_be_smuggled_in_as_a_reviewed_pure_tool(settings):
    class Unsafe(IGMCPClient):
        read_only_tools = IGMCPClient.read_only_tools | {"create_demo_proposal"}
        excluded_tools: ClassVar[dict] = {}

    # Without an explicit reviewed_pure_tools entry the shared client refuses the allowlist outright.
    with pytest.raises(ToolDenied):
        Unsafe(settings).list_tools()


# -- bounded sizing -----------------------------------------------------------


def test_spread_bet_sizing_matches_independent_arithmetic_and_creates_no_proposal(adapter, wire):
    result = adapter.size_proposal(FTSE_BET, "BUY", "2", "40", as_of=CLOCK, limit_distance_points="80")
    fixture = _market_fixture(adapter, FTSE_BET)
    entry = Decimal(fixture["offer"])  # BUY enters at the offer
    size, stop, limit = Decimal(2), Decimal(40), Decimal(80)
    risk_per_point = size * Decimal(fixture["valueOfOnePip"])
    notional = size * Decimal(fixture["contractSize"]) * entry
    sizing = result["sizing"]
    assert Decimal(sizing["referenceEntryPrice"]) == entry == Decimal("8246.5")
    assert Decimal(sizing["stopLevel"]) == entry - stop
    assert Decimal(sizing["limitLevel"]) == entry + limit
    assert Decimal(sizing["riskPerPointGbp"]) == risk_per_point == Decimal("2.00")
    assert Decimal(sizing["maxLossGbp"]) == stop * risk_per_point == Decimal("80.00")
    assert Decimal(sizing["notionalExposureGbp"]) == notional == Decimal("16493.00")
    assert Decimal(sizing["requiredMarginGbp"]) == notional * Decimal(fixture["marginFactor"]) == Decimal("824.65")
    assert Decimal(sizing["rewardToRiskRatio"]) == limit / stop
    assert sizing["roundingMode"] == "HALF_EVEN"

    assert result["policy_passed"] is True and result["failed_rules"] == []
    assert {c["ruleId"] for c in result["policy_checks"]} >= {"SIZE_BOUNDS", "MAX_RISK_PER_TRADE", "MARGIN_AVAILABLE"}
    assert result["kind"] == "paper_sizing_calculation"
    assert result["executable"] is False and result["requires_human_approval"] is True
    assert result["proposal_record_created"] is False and result["order_created"] is False
    assert result["quote_effective_time"] == "2026-11-27T09:29:58.800Z"
    body = {key: value for key, value in result.items() if key != "result_sha256"}
    assert result["result_sha256"] == canonical_hash(body)
    # Only read-only tools were called; the proposal tool never reached the server.
    assert _tool_calls(wire) == ["get_market", "get_positions"]


def test_cfd_sizing_uses_the_contract_point_value(adapter):
    result = adapter.size_proposal(FTSE_CFD, "SELL", "0.5", "20", as_of=CLOCK)
    fixture = _market_fixture(adapter, FTSE_CFD)
    entry = Decimal(fixture["bid"])  # SELL enters at the bid
    assert Decimal(result["sizing"]["riskPerPointGbp"]) == Decimal("0.5") * Decimal(fixture["valueOfOnePip"])
    assert Decimal(result["sizing"]["riskPerPointGbp"]) == Decimal("5.00")
    assert Decimal(result["sizing"]["maxLossGbp"]) == Decimal("100.00")
    assert Decimal(result["sizing"]["stopLevel"]) == entry + Decimal(20)
    assert Decimal(result["sizing"]["notionalExposureGbp"]) == Decimal("0.5") * Decimal(10) * entry
    assert result["sizing"]["limitLevel"] is None and result["sizing"]["rewardToRiskRatio"] is None
    assert result["policy_passed"] is True


@pytest.mark.parametrize(
    "epic, size, stop, failed_rule",
    [
        (FTSE_BET, "30", "40", "SIZE_BOUNDS"),  # above the policy maxPositionSize of 25
        (FTSE_BET, "2", "3", "STOP_DISTANCE_BOUNDS"),  # tighter than the 6 point minimum stop
        (FTSE_BET, "2.05", "40", "SIZE_STEP_INCREMENT"),  # not a multiple of 0.1
        (FTSE_BET, "20", "40", "MAX_RISK_PER_TRADE"),  # 20 * 40 = GBP 800 > GBP 500 cap
        ("KA.D.AZN.DAILY.IP", "1", "60", "MARKET_TRADEABLE"),  # closed market fixture
        ("CS.D.USCGC.TODAY.IP", "1", "10", "QUOTE_FRESHNESS"),  # deliberately stale quote fixture
    ],
)
def test_sizing_outside_the_sibling_bounds_is_reported_as_blocked(adapter, epic, size, stop, failed_rule):
    result = adapter.size_proposal(epic, "BUY", size, stop, as_of=CLOCK)
    assert result["policy_passed"] is False
    assert failed_rule in result["failed_rules"]
    assert result["executable"] is False and result["proposal_record_created"] is False


def test_invalid_sizing_requests_are_rejected_before_any_tool_call(adapter, wire):
    with pytest.raises(ValidationFailure):
        adapter.size_proposal(FTSE_BET, "HOLD", "2", "40", as_of=CLOCK)  # not in the advertised enum
    with pytest.raises(ValidationFailure):
        adapter.size_proposal(FTSE_BET, "BUY", "-2", "40", as_of=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.size_proposal(FTSE_BET, "BUY", "2", "0", as_of=CLOCK)
    with pytest.raises(ValidationFailure):
        adapter.size_proposal(FTSE_BET, "BUY", 2.5, "40", as_of=CLOCK)  # floats never enter decimal fields
    with pytest.raises(ValidationFailure):
        adapter.size_proposal(FTSE_BET, "BUY", "two", "40", as_of=CLOCK)
    assert _tool_calls(wire) == []
    with pytest.raises(MissingMarketData):
        adapter.size_proposal("IX.D.DAX.DAILY.IP", "BUY", "2", "40", as_of=CLOCK)


# -- malformed output and timeouts --------------------------------------------


@pytest.mark.parametrize(
    "result, message",
    [
        ({"content": [{"type": "text", "text": "upstream said no"}]}, "not valid JSON"),
        ({"content": [{"type": "text", "text": '"just a string"'}]}, "non-object"),
        ({"isError": True, "content": [{"type": "text", "text": '{"ok": false, "error": "kaput"}'}]}, "kaput"),
        ({"content": [{"type": "text", "text": '{"ok": true, "market": {}}'}]}, "offline fixture adapter"),
    ],
)
def test_malformed_or_error_tool_results_raise_integration_failure(adapter, monkeypatch, result, message):
    monkeypatch.setattr(McpStdioClient, "call_tool", lambda self, name, arguments=None: result)
    with pytest.raises(IntegrationFailure, match=message):
        adapter.market_research(FTSE_BET, as_of=CLOCK)


@pytest.mark.parametrize(
    "script, message",
    [
        ("process.stdout.write('{not json}\\n'); setTimeout(() => {}, 10000);", "malformed JSON"),
        ("process.exit(1);", "closed its output stream"),
    ],
)
def test_a_broken_server_process_is_an_integration_failure(adapter, monkeypatch, script, message):
    node = resolve_toolchain_binary("node")
    monkeypatch.setattr(adapter, "command", lambda workdir: ([node, "-e", script], {}))
    with pytest.raises(IntegrationFailure, match=message):
        adapter.market_research(FTSE_BET, as_of=CLOCK)


def test_request_deadline_raises_integration_timeout(settings):
    with pytest.raises(IntegrationTimeout):
        IGMCPClient(settings, request_timeout_seconds=0.001).market_research(FTSE_BET, as_of=CLOCK)


# -- determinism, isolation and the required proof ----------------------------


def test_evidence_and_sizing_are_deterministic_across_fresh_server_processes(adapter):
    first = adapter.market_research(FTSE_BET, as_of=CLOCK)
    second = adapter.market_research(FTSE_BET, as_of=CLOCK)
    assert first.canonical_hash() == second.canonical_hash()
    one = adapter.size_proposal(FTSE_BET, "BUY", "2", "40", as_of=CLOCK)
    two = adapter.size_proposal(FTSE_BET, "BUY", Decimal(2), Decimal(40), as_of=CLOCK)
    assert one["result_sha256"] == two["result_sha256"]
    assert canonical_hash(one) == canonical_hash(two)


def test_nothing_is_written_into_the_sibling(adapter):
    before = _sibling_state(adapter.project_path)
    adapter.exposure(as_of=CLOCK)
    adapter.size_proposal(FTSE_BET, "BUY", "2", "40", as_of=CLOCK)
    assert _sibling_state(adapter.project_path) == before


def test_self_check_proves_read_only_research_and_bounded_sizing(adapter):
    evidence = adapter.self_check()
    assert evidence.project_number == 9 and evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == canonical_hash(evidence.summary)
    summary = evidence.summary
    assert summary["advertised_tools"] == ADVERTISED
    assert summary["allowed_tools"] == ALLOWED
    assert summary["excluded_tools"] == EXCLUDED
    assert summary["write_denial"]["denied"] == EXCLUDED
    assert summary["write_denial"]["requests_sent_to_server_for_denied_tools"] == 0
    proof = summary["proof"]
    assert proof["market"]["bid"] == "8245.5" and proof["market"]["offer"] == "8246.5"
    assert proof["sentiment"] == {"marketId": "FTSE", "longPositionPercentage": 61, "shortPositionPercentage": 39}
    assert proof["sizing"]["maxLossGbp"] == "80.00" and proof["sizing"]["requiredMarginGbp"] == "824.65"
    assert proof["sizing_policy_passed"] is True
    assert proof["sizing_executable"] is False and proof["sizing_proposal_record_created"] is False
    assert any("calculateDeterministicSizing" in item for item in evidence.invoked)
    assert adapter.self_check().output_sha256 == evidence.output_sha256
