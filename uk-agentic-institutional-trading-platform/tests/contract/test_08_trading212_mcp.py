"""Contract tests: project 8 ``trading-212-mcp-server`` through ``Trading212MCPClient``.

Every test talks to the real built sibling server over stdio (offline fixture
mode) unless it deliberately substitutes a broken process to exercise the
failure paths.
"""

from __future__ import annotations

import json
from datetime import datetime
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
from uk_trading.integrations.mcp.base import LOOKAHEAD_LIMITATION, parse_utc
from uk_trading.integrations.mcp.stdio_client import McpStdioClient
from uk_trading.integrations.mcp.trading212 import Trading212MCPClient
from uk_trading.integrations.process import resolve_toolchain_binary

pytestmark = pytest.mark.sibling

ADVERTISED = [
    "approve_demo_order",
    "get_account",
    "get_positions",
    "get_rate_limits",
    "list_instruments",
    "list_orders",
    "propose_order",
]
ALLOWED = ["get_account", "get_positions", "get_rate_limits", "list_instruments", "list_orders"]
EXCLUDED = sorted(Trading212MCPClient.excluded_tools)
FIXTURE_TIME = parse_utc("2026-11-28T10:00:00Z", field="test")
AFTER_FIXTURE = parse_utc("2026-11-30T09:30:00Z", field="test")


@pytest.fixture(scope="module")
def adapter(settings) -> Trading212MCPClient:
    return Trading212MCPClient(settings)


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
    artifacts = project / "artifacts"
    files = sorted(
        (str(p.relative_to(project)), p.stat().st_size, p.stat().st_mtime_ns)
        for p in artifacts.rglob("*")
        if p.is_file()
    )
    return sorted(p.name for p in project.iterdir()), files


def _fixture(adapter: Trading212MCPClient, name: str):
    return json.loads((adapter.project_path / "fixtures" / name).read_text(encoding="utf-8"))


# -- registry and discovery ---------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(8) is Trading212MCPClient
    descriptor = registry.get(8).describe()
    assert descriptor.transport == "mcp-stdio"
    assert descriptor.language == "typescript"
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED
    assert registry.by_capability("Trading212MCPClient") is registry.get(8)


def test_real_stdio_round_trip_lists_and_classifies_tools(adapter, wire):
    tools = adapter.list_tools()
    assert tools["server"] == {"name": "trading-212-mcp-server", "version": "0.1.0"}
    assert tools["advertised"] == ADVERTISED
    assert tools["allowed"] == ALLOWED
    assert tools["excluded"] == EXCLUDED == ["approve_demo_order", "propose_order"]
    assert set(tools["excluded_reasons"]) == set(EXCLUDED)
    assert set(tools["write_marker_tools"]) == set(EXCLUDED)
    assert tools["reviewed_pure_tools"] == []
    assert [method for method, _ in wire] == ["initialize", "tools/list"]


def test_write_tools_can_never_be_allowlisted(settings):
    class Unsafe(Trading212MCPClient):
        read_only_tools = Trading212MCPClient.read_only_tools | {"propose_order"}
        excluded_tools: ClassVar[dict] = {"approve_demo_order": "submits a demo order"}

    with pytest.raises(ToolDenied):
        Unsafe(settings).list_tools()

    class Contradictory(Trading212MCPClient):
        read_only_tools = Trading212MCPClient.read_only_tools | {"approve_demo_order"}

    with pytest.raises(ToolDenied):
        Contradictory(settings)


# -- read-only calls and schema validation ------------------------------------


def test_read_only_call_returns_parsed_fixture_payload(adapter, wire):
    raw = adapter.call("get_account", {})
    assert raw["ok"] is True
    assert raw["data"]["account"] == {"id": 90012345, "currencyCode": "GBP", "accountType": "DEMO_INVEST"}
    assert raw["data"]["cash"] == _fixture(adapter, "account.json")["cash"]
    assert _tool_calls(wire) == ["get_account"]


@pytest.mark.parametrize(
    "tool, arguments, fragment",
    [
        ("list_instruments", {"limit": 0}, "limit"),
        ("list_instruments", {"limit": "ten"}, "limit"),
        ("list_instruments", {"query": "AZN", "side": "BUY"}, ""),
        ("list_orders", {"scope": "everything"}, "scope"),
        ("get_positions", {"ticker": "x" * 41}, "ticker"),
    ],
)
def test_arguments_failing_the_advertised_schema_are_rejected_before_the_call(
    adapter, wire, tool, arguments, fragment
):
    with pytest.raises(ValidationFailure) as excinfo:
        adapter.call(tool, arguments)
    errors = excinfo.value.details["errors"]
    assert excinfo.value.details["tool"] == tool and errors
    assert any(fragment in error["path"] for error in errors)
    assert _tool_calls(wire) == []


def test_arguments_must_be_a_mapping(adapter):
    with adapter.session() as session, pytest.raises(ValidationFailure):
        session.call("get_account", ["not", "a", "mapping"])


# -- write tools --------------------------------------------------------------


@pytest.mark.parametrize("tool", EXCLUDED)
def test_excluded_write_tool_is_denied_without_starting_a_server(adapter, monkeypatch, tool):
    started = []
    monkeypatch.setattr(McpStdioClient, "start", lambda self: started.append(self))
    with pytest.raises(ToolDenied) as excinfo:
        adapter.call(tool, {"ticker": "AZNl_EQ", "side": "BUY", "orderType": "MARKET", "quantity": "1"})
    assert excinfo.value.details["tool"] == tool
    assert started == []


@pytest.mark.parametrize("tool", EXCLUDED)
def test_excluded_write_tool_is_denied_inside_a_live_session_before_reaching_the_server(adapter, wire, tool):
    with adapter.session() as session:
        with pytest.raises(ToolDenied):
            session.call(tool, {"ticker": "AZNl_EQ", "side": "BUY", "orderType": "MARKET", "quantity": "1"})
        assert session.client.calls == [{"tool": tool, "outcome": "DENIED"}]
        # The server is still healthy and no proposal was created on it.
        assert session.call("get_account", {})["ok"] is True
    assert _tool_calls(wire) == ["get_account"]


# -- typed research: known answers --------------------------------------------


def test_instrument_research_matches_the_sibling_fixture(adapter):
    evidence = adapter.instrument_research("AZN", as_of=CLOCK)
    assert isinstance(evidence, ResearchEvidence)
    expected = next(i for i in _fixture(adapter, "instruments.json")["instruments"] if i["ticker"] == "AZNl_EQ")
    items = evidence.payload["data"]["data"]["items"]
    assert items == [expected]
    assert items[0]["referencePrice"] == "11450.00" and items[0]["currencyCode"] == "GBX"
    assert evidence.source_ref.startswith("mcp-stdio://trading-212-mcp-server/trading-212-mcp-server/list_instruments")
    assert evidence.effective_time == FIXTURE_TIME == evidence.availability_time
    assert evidence.retrieval_time == CLOCK
    assert evidence.checksum == canonical_hash(evidence.payload)
    assert evidence.kind == "observed"
    assert "AZNl_EQ (AZN, STOCK, ISIN GB0009895292)" in evidence.claims[0]
    # Wall-clock and quota fields never reach the evidence payload.
    assert {"correlationId", "timestampUtc", "snapshotTimestampUtc", "rateLimit"} <= set(
        evidence.payload["volatile_fields_removed"]
    )
    assert "rateLimit" not in evidence.payload["data"]
    assert evidence.payload["fixture"] == adapter.fixture_manifest()


def test_fixture_dated_after_the_clock_is_flagged_not_hidden(adapter):
    early = adapter.instrument_research("ISF", as_of=CLOCK)
    assert FIXTURE_TIME > CLOCK
    assert early.payload["point_in_time"]["valid_for_supplied_clock"] is False
    assert LOOKAHEAD_LIMITATION in early.limitations
    late = adapter.instrument_research("ISF", as_of=AFTER_FIXTURE)
    assert late.payload["point_in_time"] == {
        "valid_for_supplied_clock": True,
        "age_seconds_at_supplied_clock": int((AFTER_FIXTURE - FIXTURE_TIME).total_seconds()),
    }
    assert LOOKAHEAD_LIMITATION not in late.limitations
    assert late.payload["data"] == early.payload["data"]


def test_positions_valuation_reconciles_with_independent_gbx_to_gbp_arithmetic(adapter):
    evidence = adapter.positions(as_of=CLOCK)
    data = evidence.payload["data"]["data"]
    total = Decimal(0)
    for row in _fixture(adapter, "positions.json")["positions"]:
        value = Decimal(row["quantity"]) * Decimal(row["currentPrice"])
        if row["currencyCode"] == "GBX":
            value /= Decimal(100)
        reported = next(i for i in data["items"] if i["ticker"] == row["ticker"])
        assert Decimal(reported["marketValueGbp"]) == value.quantize(Decimal("0.01"))
        total += value
    assert Decimal(data["totalMarketValueGbp"]) == total == Decimal("13408.40")
    assert data["totalPositions"] == 3
    single = adapter.positions(as_of=CLOCK, ticker="ISFl_EQ").payload["data"]["data"]
    assert [i["ticker"] for i in single["items"]] == ["ISFl_EQ"]
    assert single["totalMarketValueGbp"] == "3250.00"


def test_account_summary_reports_fixture_cash(adapter):
    evidence = adapter.account_summary(as_of=CLOCK)
    assert evidence.payload["data"]["data"]["cash"]["free"] == "12450.50"
    assert evidence.payload["data"]["data"]["account"]["accountType"] == "DEMO_INVEST"
    assert evidence.effective_time == FIXTURE_TIME


# -- unsupported / invalid input ----------------------------------------------


def test_instrument_absent_from_the_fixtures_is_an_explicit_error(adapter):
    with pytest.raises(MissingMarketData):
        adapter.instrument_research("VOD", as_of=CLOCK)


def test_a_naive_clock_is_rejected(adapter, wire):
    with pytest.raises(ValidationFailure):
        adapter.instrument_research("AZN", as_of=datetime(2026, 11, 27, 9, 30))
    assert wire == []


def test_server_reported_tool_error_is_raised_not_swallowed(adapter):
    # The sibling enforces "1 instruments request per 50s" per process.
    with adapter.session() as session:
        assert session.call("list_instruments", {"query": "AZN"})["ok"] is True
        with pytest.raises(IntegrationFailure) as excinfo:
            session.call("list_instruments", {"query": "SHEL"})
        assert excinfo.value.details["server_error_code"] == "RATE_LIMITED"
        assert session.client.calls[-1] == {"tool": "list_instruments", "outcome": "ERROR"}


# -- malformed output and timeouts --------------------------------------------


@pytest.mark.parametrize(
    "result, message",
    [
        ({"content": [{"type": "text", "text": "<html>gateway error</html>"}]}, "not valid JSON"),
        ({"content": [{"type": "text", "text": "[1, 2, 3]"}]}, "non-object"),
        ({"content": []}, "not valid JSON"),
        ({"isError": True, "content": [{"type": "text", "text": "boom"}]}, "returned an error"),
        ({"content": [{"type": "text", "text": '{"ok": false, "error": {"code": "X", "message": "m"}}'}]}, "X"),
    ],
)
def test_malformed_or_error_tool_results_raise_integration_failure(adapter, monkeypatch, result, message):
    monkeypatch.setattr(McpStdioClient, "call_tool", lambda self, name, arguments=None: result)
    with pytest.raises(IntegrationFailure, match=message):
        adapter.call("get_account", {})


@pytest.mark.parametrize(
    "script, message",
    [
        ("process.stdout.write('this is not json\\n'); setTimeout(() => {}, 10000);", "malformed JSON"),
        ("process.exit(3);", "closed its output stream"),
    ],
)
def test_a_broken_server_process_is_an_integration_failure(adapter, monkeypatch, script, message):
    node = resolve_toolchain_binary("node")
    monkeypatch.setattr(adapter, "command", lambda workdir: ([node, "-e", script], {}))
    with pytest.raises(IntegrationFailure, match=message):
        adapter.list_tools()


def test_request_deadline_raises_integration_timeout(settings):
    with pytest.raises(IntegrationTimeout):
        Trading212MCPClient(settings, request_timeout_seconds=0.001).list_tools()
    with pytest.raises(ValidationFailure):
        Trading212MCPClient(settings, request_timeout_seconds=0)


def test_missing_build_output_points_at_make_setup(settings, monkeypatch):
    monkeypatch.setattr(Trading212MCPClient, "entry_point", ("dist", "src", "missing-entry.js"))
    with pytest.raises(IntegrationFailure, match="make setup"):
        Trading212MCPClient(settings).list_tools()


# -- determinism, isolation and the required proof ----------------------------


def test_evidence_is_deterministic_across_fresh_server_processes(adapter):
    first = adapter.instrument_research("ISF", as_of=CLOCK)
    second = adapter.instrument_research("ISF", as_of=CLOCK)
    assert first.canonical_hash() == second.canonical_hash()
    assert first.evidence_id == second.evidence_id
    raw_one, raw_two = adapter.call("get_rate_limits", {}), adapter.call("get_rate_limits", {})
    assert raw_one["correlationId"] != raw_two["correlationId"]  # the raw server output is not deterministic


def test_server_process_is_stopped_and_nothing_is_written_into_the_sibling(adapter):
    before = _sibling_state(adapter.project_path)
    with adapter.session() as session:
        process = session.client._proc
        session.call("get_positions", {})
        session.call("list_orders", {"scope": "all"})
    assert process is not None and process.poll() is not None
    assert _sibling_state(adapter.project_path) == before


def test_self_check_proves_schema_validated_read_only_calls(adapter):
    evidence = adapter.self_check()
    assert evidence.project_number == 8 and evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.transport == "mcp-stdio"
    assert evidence.output_sha256 == canonical_hash(evidence.summary)
    summary = evidence.summary
    assert summary["advertised_tools"] == ADVERTISED
    assert summary["allowed_tools"] == ALLOWED
    assert summary["excluded_tools"] == EXCLUDED
    assert summary["unreviewed_tools_excluded_by_default"] == []
    assert summary["write_denial"]["denied"] == EXCLUDED
    assert summary["write_denial"]["requests_sent_to_server_for_denied_tools"] == 0
    assert summary["proof"]["instrument"]["ticker"] == "AZNl_EQ"
    assert summary["proof"]["total_market_value_gbp"] == "13408.40"
    assert summary["proof"]["cash_free_gbp"] == "12450.50"
    assert evidence.invoked[:2] == [adapter.describe_command(), "tools/list"]
    assert adapter.self_check().output_sha256 == evidence.output_sha256
