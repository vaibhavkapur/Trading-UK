"""Contract tests: project 10 ``saxo-mcp-server`` through ``SaxoMCPClient``.

The required proof is a simulated *capability-aware* tool call: the real stdio
server enforces its per-account SIM policy and the adapter maps each refusal
onto a typed flagship error.
"""

from __future__ import annotations

import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

import pytest

from tests.helpers import CLOCK
from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    IntegrationTimeout,
    MissingMarketData,
    ToolDenied,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash
from uk_trading.domain.models import IntegrationStatus, ResearchEvidence
from uk_trading.integrations.mcp.base import (
    LOOKAHEAD_LIMITATION,
    UNREVIEWED_TOOL_REASON,
    parse_utc,
)
from uk_trading.integrations.mcp.saxo import SaxoMCPClient
from uk_trading.integrations.mcp.stdio_client import McpStdioClient
from uk_trading.integrations.process import resolve_toolchain_binary

pytestmark = pytest.mark.sibling

ADVERTISED = [
    "get_account",
    "get_capabilities",
    "get_positions",
    "get_proposal",
    "get_quote",
    "list_proposals",
    "propose_order",
    "reconcile_proposal",
    "search_instruments",
    "submit_approved_order",
]
ALLOWED = ["get_account", "get_capabilities", "get_positions", "get_quote", "search_instruments"]
EXCLUDED = sorted(SaxoMCPClient.excluded_tools)
MULTI, EQUITY_ONLY = "SIM-UK-MULTI-001", "SIM-UK-EQUITY-002"
FIXTURE_TIME = parse_utc("2026-11-28T10:00:00Z", field="test")
ORDER_ARGS = {
    "accountKey": MULTI,
    "uic": 211,
    "assetType": "Stock",
    "buySell": "Buy",
    "orderType": "Limit",
    "amount": "25",
    "limitPrice": "116.50",
    "intent": "SIM_DEMO",
}


@pytest.fixture(scope="module")
def adapter(settings) -> SaxoMCPClient:
    return SaxoMCPClient(settings)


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


def _json(adapter: SaxoMCPClient, *parts: str):
    return json.loads(adapter.project_path.joinpath(*parts).read_text(encoding="utf-8"))


def _quote_fixture(adapter: SaxoMCPClient, uic: int):
    return next(q for q in _json(adapter, "fixtures", "quotes.json")["quotes"] if q["uic"] == uic)


def _top_level(project: Path):
    return sorted(p.name for p in project.iterdir())


# -- registry and discovery ---------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(10) is SaxoMCPClient
    descriptor = registry.get(10).describe()
    assert descriptor.transport == "mcp-stdio"
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED


def test_real_stdio_round_trip_lists_and_classifies_tools(adapter):
    tools = adapter.list_tools()
    assert tools["server"] == {"name": "saxo-mcp-server", "version": "0.1.0"}
    assert tools["advertised"] == ADVERTISED
    assert tools["allowed"] == ALLOWED
    assert tools["excluded"] == EXCLUDED
    assert EXCLUDED == ["get_proposal", "list_proposals", "propose_order", "reconcile_proposal", "submit_approved_order"]
    assert UNREVIEWED_TOOL_REASON not in tools["excluded_reasons"].values()


def test_only_tools_the_server_marks_read_only_are_allowlisted(adapter):
    with adapter.session() as session:
        hints = {t["name"]: (t.get("annotations") or {}).get("readOnlyHint") for t in session.client.advertised_tools}
    assert all(hints[name] is True for name in ALLOWED)
    assert {name for name, hint in hints.items() if hint is not True} == {
        "propose_order",
        "submit_approved_order",
        "reconcile_proposal",
    }


def test_a_tool_the_adapter_never_reviewed_is_excluded_by_default(settings):
    class Narrow(SaxoMCPClient):
        excluded_tools: ClassVar[dict] = {"propose_order": "stores an expiring SIM order proposal"}

    narrow = Narrow(settings)
    tools = narrow.list_tools()
    assert tools["excluded"] == EXCLUDED
    assert tools["excluded_reasons"]["submit_approved_order"] == UNREVIEWED_TOOL_REASON
    with pytest.raises(ToolDenied):
        narrow.call("submit_approved_order", {"proposalId": "p", "intent": "SIM_DEMO"})


# -- the capability-aware call ------------------------------------------------


def test_capabilities_evidence_reflects_the_sibling_policy_config(adapter):
    evidence = adapter.capabilities(as_of=CLOCK)
    assert isinstance(evidence, ResearchEvidence)
    data = evidence.payload["data"]
    assert data["simCapabilities"]["adapter"] == "offline-fixture"
    assert data["simCapabilities"]["liveEndpointsBlocked"] is True
    assert data["accountPolicies"] == _json(adapter, "configs", "default.offline.json")["accountPolicies"]
    assert data["proposalPolicy"]["allowExecutionWithoutApproval"] is False
    # Token expiry is wall-clock derived and never part of the evidence.
    assert {"expiresAtUtc", "secondsRemaining"} <= set(evidence.payload["volatile_fields_removed"])
    assert evidence.effective_time == FIXTURE_TIME
    assert LOOKAHEAD_LIMITATION in evidence.limitations  # fixtures are dated after the test clock
    assert evidence.checksum == canonical_hash(evidence.payload)


def test_permitted_quote_matches_the_fixture_and_the_supplied_clock(adapter, wire):
    evidence = adapter.quote(211, "Stock", as_of=CLOCK, account_key=MULTI)
    fixture = _quote_fixture(adapter, 211)
    quote = evidence.payload["data"]["quote"]
    assert (quote["bid"], quote["ask"], quote["mid"]) == (fixture["bid"], fixture["ask"], fixture["mid"])
    assert quote["symbol"] == "AZN:xlon" and quote["currency"] == "GBP" and quote["status"] == "AVAILABLE"
    assert Decimal(quote["spread"]) == Decimal(fixture["ask"]) - Decimal(fixture["bid"])
    assert Decimal(quote["mid"]) == (Decimal(fixture["bid"]) + Decimal(fixture["ask"])) / 2
    assert quote["quoteAgeSeconds"] == fixture["quoteAgeOffsetSeconds"] == 12
    assert evidence.effective_time == CLOCK - timedelta(seconds=12)
    assert evidence.retrieval_time == CLOCK
    assert evidence.payload["point_in_time"] == {"valid_for_supplied_clock": True, "age_seconds_at_supplied_clock": 12}
    assert "quoteTimestampUtc" not in quote
    assert evidence.source_ref.startswith("mcp-stdio://saxo-mcp-server/saxo-mcp-server/get_quote")
    assert f"account {MULTI} is permitted to request Stock quotes" in evidence.claims[1]
    assert evidence.checksum == canonical_hash(evidence.payload)
    assert wire[-1] == ("tools/call", {"name": "get_quote", "arguments": {"uic": 211, "assetType": "Stock", "accountKey": MULTI}})


def test_fx_and_index_cfd_quotes_are_available_on_the_multi_asset_account(adapter):
    cable = adapter.quote(31, "FxSpot", as_of=CLOCK, account_key=MULTI).payload["data"]["quote"]
    assert (cable["symbol"], cable["bid"], cable["ask"], cable["currency"]) == ("GBPUSD", "1.27410", "1.27430", "USD")
    eurgbp = adapter.quote(21, "FxSpot", as_of=CLOCK).payload["data"]["quote"]
    assert (eurgbp["symbol"], eurgbp["mid"]) == ("EURGBP", "0.84200")
    uk100 = adapter.quote(4911, "CfdOnIndex", as_of=CLOCK, account_key=MULTI).payload["data"]["quote"]
    assert (uk100["symbol"], uk100["mid"]) == ("UK100.I", "8285.0")


def test_account_policy_refuses_an_asset_type_it_does_not_permit(adapter):
    policies = _json(adapter, "configs", "default.offline.json")["accountPolicies"]
    assert "FxSpot" not in policies[EQUITY_ONLY]["allowedAssetTypes"]
    with pytest.raises(CapabilityUnsupported) as excinfo:
        adapter.quote(31, "FxSpot", as_of=CLOCK, account_key=EQUITY_ONLY)
    assert excinfo.value.details["server_error_code"] == "ASSET_TYPE_NOT_PERMITTED"
    assert excinfo.value.code == "CAPABILITY_UNSUPPORTED"
    # The same account may still read what its policy allows.
    hsba = adapter.quote(1489, "Stock", as_of=CLOCK, account_key=EQUITY_ONLY)
    assert hsba.payload["data"]["quote"]["symbol"] == "HSBA:xlon"


def test_identity_and_missing_feed_refusals_are_typed_errors(adapter):
    with pytest.raises(ValidationFailure) as mismatch:
        adapter.quote(211, "FxSpot", as_of=CLOCK)
    assert mismatch.value.details["server_error_code"] == "UIC_ASSET_TYPE_MISMATCH"
    with pytest.raises(MissingMarketData) as unknown:
        adapter.quote(999999, "Stock", as_of=CLOCK)
    assert unknown.value.details["server_error_code"] == "UIC_NOT_FOUND"
    with pytest.raises(MissingMarketData) as unentitled:
        adapter.quote(3021, "Stock", as_of=CLOCK, account_key=MULTI)
    assert unentitled.value.details["unavailableReason"] == "MISSING_ENTITLEMENT"
    with pytest.raises(MissingMarketData) as no_feed:
        adapter.quote(44102, "Bond", as_of=CLOCK, account_key=MULTI)
    assert no_feed.value.details["unavailableReason"] == "NO_SIM_FEED"
    with pytest.raises(CapabilityUnsupported) as unregistered:
        adapter.quote(211, "Stock", as_of=CLOCK, account_key="SIM-UNKNOWN-999")
    assert unregistered.value.details["server_error_code"] == "ACCOUNT_NOT_PERMITTED"


def test_a_stale_fixture_quote_is_returned_with_an_explicit_limitation(adapter):
    evidence = adapter.quote(19442, "Etf", as_of=CLOCK)
    assert evidence.payload["data"]["quote"]["isStale"] is True
    assert evidence.effective_time == CLOCK - timedelta(seconds=900)
    assert any("stale" in note and "research only" in note for note in evidence.limitations)


def test_arguments_failing_the_advertised_schema_are_rejected_before_the_call(adapter, wire):
    for arguments in (
        {"uic": "211", "assetType": "Stock"},
        {"uic": 0, "assetType": "Stock"},
        {"uic": 211, "assetType": "Equity"},
        {"uic": 211},
        {"uic": 211, "assetType": "Stock", "venue": "XLON"},
    ):
        with pytest.raises(ValidationFailure) as excinfo:
            adapter.call("get_quote", arguments)
        assert excinfo.value.details["tool"] == "get_quote"
    assert _tool_calls(wire) == []


def test_instrument_search_and_positions_evidence(adapter):
    found = adapter.instrument_search(as_of=CLOCK, asset_types=["Stock", "Etf"], exchange_id="LSE")
    symbols = [i["symbol"] for i in found.payload["data"]["instruments"]]
    assert symbols == ["AZN:xlon", "HSBA:xlon", "SHEL:xlon", "ISF:xlon", "VUSA:xlon"]
    assert found.effective_time == FIXTURE_TIME
    with pytest.raises(MissingMarketData):
        adapter.instrument_search("VOD", as_of=CLOCK)

    held = adapter.positions(as_of=CLOCK, account_key=MULTI).payload["data"]
    assert (held["positionCount"], held["valuedPositionCount"], held["unvaluedPositionCount"]) == (4, 3, 1)
    azn = next(p for p in held["positions"] if p["symbol"] == "AZN:xlon")
    assert Decimal(azn["marketValueGbp"]) == Decimal(azn["amount"]) * Decimal("116.50") == Decimal("13980.00")
    gilt = next(p for p in held["positions"] if p["assetType"] == "Bond")
    assert gilt["quoteStatus"] == "UNAVAILABLE" and gilt["marketValueGbp"] is None  # never priced at zero


# -- write tools --------------------------------------------------------------


@pytest.mark.parametrize("tool", EXCLUDED)
def test_excluded_write_tool_is_denied_without_starting_a_server(adapter, monkeypatch, tool):
    started = []
    monkeypatch.setattr(McpStdioClient, "start", lambda self: started.append(self))
    with pytest.raises(ToolDenied) as excinfo:
        adapter.call(tool, dict(ORDER_ARGS))
    assert excinfo.value.details["tool"] == tool
    assert started == []


@pytest.mark.parametrize("tool", EXCLUDED)
def test_excluded_write_tool_is_denied_inside_a_live_session_before_reaching_the_server(adapter, wire, tool):
    with adapter.session() as session:
        with pytest.raises(ToolDenied):
            session.call(tool, dict(ORDER_ARGS))
        assert session.client.calls == [{"tool": tool, "outcome": "DENIED"}]
        assert session.call("get_account", {"accountKey": MULTI})["accounts"][0]["accountKey"] == MULTI
    assert _tool_calls(wire) == ["get_account"]


# -- malformed output and timeouts --------------------------------------------


@pytest.mark.parametrize(
    "result, message",
    [
        ({"content": [{"type": "text", "text": "Service Unavailable"}]}, "not valid JSON"),
        ({"content": [{"type": "text", "text": "null"}]}, "non-object"),
        ({"content": [{"type": "text", "text": '{"quote": {"status": "AVAILABLE"}}'}]}, "SIM environment"),
        ({"isError": True, "content": [{"type": "text", "text": '{"code": "SOMETHING_NEW", "message": "x"}'}]}, "SOMETHING_NEW"),
    ],
)
def test_malformed_or_error_tool_results_raise_integration_failure(adapter, monkeypatch, result, message):
    monkeypatch.setattr(McpStdioClient, "call_tool", lambda self, name, arguments=None: result)
    with pytest.raises(IntegrationFailure, match=message):
        adapter.quote(211, "Stock", as_of=CLOCK)


@pytest.mark.parametrize(
    "script, message",
    [
        ("process.stdout.write('<<<garbage>>>\\n'); setTimeout(() => {}, 10000);", "malformed JSON"),
        ("process.exit(2);", "closed its output stream"),
    ],
)
def test_a_broken_server_process_is_an_integration_failure(adapter, monkeypatch, script, message):
    node = resolve_toolchain_binary("node")
    monkeypatch.setattr(adapter, "command", lambda workdir: ([node, "-e", script], {}))
    with pytest.raises(IntegrationFailure, match=message):
        adapter.capabilities(as_of=CLOCK)


def test_request_deadline_raises_integration_timeout(settings):
    with pytest.raises(IntegrationTimeout):
        SaxoMCPClient(settings, request_timeout_seconds=0.001).capabilities(as_of=CLOCK)


# -- determinism, isolation and the required proof ----------------------------


def test_evidence_is_deterministic_across_fresh_server_processes(adapter):
    assert (
        adapter.quote(31, "FxSpot", as_of=CLOCK, account_key=MULTI).canonical_hash()
        == adapter.quote(31, "FxSpot", as_of=CLOCK, account_key=MULTI).canonical_hash()
    )
    assert adapter.capabilities(as_of=CLOCK).canonical_hash() == adapter.capabilities(as_of=CLOCK).canonical_hash()
    later = adapter.quote(31, "FxSpot", as_of=CLOCK + timedelta(hours=1), account_key=MULTI)
    assert later.effective_time == CLOCK + timedelta(hours=1) - timedelta(seconds=3)


def test_nothing_is_written_into_the_sibling(adapter):
    before = _top_level(adapter.project_path)
    adapter.positions(as_of=CLOCK)
    adapter.call("get_account", {})
    assert _top_level(adapter.project_path) == before


def test_self_check_proves_a_capability_aware_tool_call(adapter):
    evidence = adapter.self_check()
    assert evidence.project_number == 10 and evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == canonical_hash(evidence.summary)
    summary = evidence.summary
    assert summary["advertised_tools"] == ADVERTISED
    assert summary["allowed_tools"] == ALLOWED
    assert summary["excluded_tools"] == EXCLUDED
    assert summary["write_denial"]["denied"] == EXCLUDED
    assert summary["write_denial"]["requests_sent_to_server_for_denied_tools"] == 0
    proof = summary["proof"]
    assert proof["adapter"] == "offline-fixture" and proof["live_endpoints_blocked"] is True
    assert proof["fx_spot_permitted_by_account_policy"] == {MULTI: True, EQUITY_ONLY: False}
    assert proof["azn_quote"]["mid"] == "116.50" and proof["gbpusd_quote"]["mid"] == "1.27420"
    assert proof["capability_refusals"] == {
        "fx_quote_on_equity_only_account": {
            "error": "CAPABILITY_UNSUPPORTED",
            "server_error_code": "ASSET_TYPE_NOT_PERMITTED",
        },
        "uic_with_wrong_asset_type": {"error": "VALIDATION_ERROR", "server_error_code": "UIC_ASSET_TYPE_MISMATCH"},
        "unentitled_quote_never_fabricated": {
            "error": "MISSING_MARKET_DATA",
            "server_error_code": "MISSING_ENTITLEMENT",
        },
    }
    assert adapter.self_check().output_sha256 == evidence.output_sha256
