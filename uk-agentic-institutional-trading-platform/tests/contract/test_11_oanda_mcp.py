"""Contract tests: project 11 ``oanda-mcp-server`` through ``OandaMCPClient``.

The required proof is fixture-backed FX analysis: prices, GBP exposure and a
hypothetical-trade risk calculation served by the real stdio server from its
synthetic fixtures, with independently recomputed known answers.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path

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
from uk_trading.integrations.mcp.oanda import OandaMCPClient
from uk_trading.integrations.mcp.stdio_client import (
    McpStdioClient,
    looks_like_write_tool,
)
from uk_trading.integrations.process import resolve_toolchain_binary

pytestmark = pytest.mark.sibling

ADVERTISED = [
    "calculate_risk",
    "create_practice_proposal",
    "get_exposure",
    "get_prices",
    "get_transactions",
    "list_instruments",
    "reconcile_account",
    "submit_practice_proposal",
]
ALLOWED = ["calculate_risk", "get_exposure", "get_prices", "get_transactions", "list_instruments"]
EXCLUDED = sorted(OandaMCPClient.excluded_tools)
QUOTE_TIME = parse_utc("2026-11-26T10:29:58Z", field="test")
SNAPSHOT_TIME = parse_utc("2026-11-26T10:30:00Z", field="test")
PENNY = Decimal("0.01")
PROPOSAL_ARGS = {"intent": "PRACTICE_DEMO", "instrument": "GBP_USD", "side": "BUY", "units": "2500"}


@pytest.fixture(scope="module")
def adapter(settings) -> OandaMCPClient:
    return OandaMCPClient(settings)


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


def _fixture(adapter: OandaMCPClient, name: str):
    return json.loads((adapter.project_path / "fixtures" / name).read_text(encoding="utf-8"))


def _price(adapter: OandaMCPClient, instrument: str):
    return next(p for p in _fixture(adapter, "prices.json")["prices"] if p["instrument"] == instrument)


def _top_level(project: Path):
    return sorted(p.name for p in project.iterdir())


# -- registry and discovery ---------------------------------------------------


def test_registry_resolves_adapter(registry):
    assert registry.adapter_class(11) is OandaMCPClient
    descriptor = registry.get(11).describe()
    assert descriptor.transport == "mcp-stdio"
    assert descriptor.status == IntegrationStatus.FIXTURE_VERIFIED


def test_real_stdio_round_trip_lists_and_classifies_tools(adapter):
    tools = adapter.list_tools()
    assert tools["server"] == {"name": "oanda-mcp-server", "version": "1.0.0"}
    assert tools["advertised"] == ADVERTISED
    assert tools["allowed"] == ALLOWED
    assert tools["excluded"] == EXCLUDED == ["create_practice_proposal", "reconcile_account", "submit_practice_proposal"]
    assert set(tools["excluded_reasons"]) == set(EXCLUDED)
    assert tools["reviewed_pure_tools"] == []
    assert not any(looks_like_write_tool(name) for name in tools["allowed"])


# -- fixture-backed FX analysis: known answers --------------------------------


def test_fx_prices_match_the_fixture_and_independent_mid_and_spread(adapter):
    evidence = adapter.fx_prices(["GBP_USD", "EUR_GBP"], as_of=CLOCK)
    assert isinstance(evidence, ResearchEvidence)
    prices = evidence.payload["data"]["data"]["prices"]
    assert [p["instrument"] for p in prices] == ["GBP_USD", "EUR_GBP"]
    for row in prices:
        fixture = _price(adapter, row["instrument"])
        bid, ask = Decimal(fixture["bid"]), Decimal(fixture["ask"])
        assert (Decimal(row["bid"]), Decimal(row["ask"])) == (bid, ask)
        assert Decimal(row["mid"]) == (bid + ask) / 2
        assert Decimal(row["spreadPips"]) == (ask - bid) / Decimal("0.0001")
        assert row["time"] == fixture["time"] and row["source"] == "fixture"
        # Wall-clock derived fields are removed, not reported as facts.
        assert not {"ageMs", "stale", "marketStatus"} & set(row)
    assert prices[0]["mid"] == "1.274100" and prices[1]["mid"] == "0.834900"
    assert evidence.effective_time == QUOTE_TIME == evidence.availability_time
    assert evidence.retrieval_time == CLOCK
    # Staleness is restated against the supplied clock: 23h 0m 2s old at the scenario clock.
    assert evidence.payload["point_in_time"] == {"valid_for_supplied_clock": True, "age_seconds_at_supplied_clock": 82802}
    assert {"ageMs", "stale", "marketStatus", "correlationId", "timestampUtc"} <= set(
        evidence.payload["volatile_fields_removed"]
    )
    assert evidence.checksum == canonical_hash(evidence.payload)
    assert evidence.source_ref.startswith("mcp-stdio://oanda-mcp-server/oanda-mcp-server/get_prices")
    assert "GBP_USD: bid 1.27400 / ask 1.27420" in evidence.claims[0]


def test_fx_exposure_reconciles_with_independent_arithmetic(adapter):
    evidence = adapter.fx_exposure(as_of=CLOCK)
    data = evidence.payload["data"]["data"]
    recon = data["reconciliation"]
    account = _fixture(adapter, "account.json")
    positions = {p["instrument"]: p for p in data["positions"]}

    # EUR_GBP is quoted in the account currency, so its P&L and margin need no conversion:
    # short 8000 opened at 0.83900, marked at the ask.
    eur_gbp = next(p for p in account["positions"] if p["instrument"] == "EUR_GBP")
    ask = Decimal(_price(adapter, "EUR_GBP")["ask"])
    pnl = (ask - Decimal(eur_gbp["averagePrice"])) * Decimal(eur_gbp["units"])
    assert Decimal(positions["EUR_GBP"]["unrealizedPlAccountCcy"]) == pnl == Decimal("32.00")
    # GBP_USD notional is its GBP base amount; margin is notional x the fixture margin rate.
    assert Decimal(positions["GBP_USD"]["notionalAccountCcy"]) == Decimal("10000.00")
    assert Decimal(positions["GBP_USD"]["marginRequiredAccountCcy"]) == Decimal(10000) * Decimal("0.0333")

    total_pnl = sum(Decimal(p["unrealizedPlAccountCcy"]) for p in data["positions"])
    assert Decimal(recon["totalUnrealizedPlAccountCcy"]) == total_pnl == Decimal("72.19")
    assert Decimal(recon["navAccountCcy"]) == Decimal(account["balance"]) + total_pnl == Decimal("25072.19")
    assert Decimal(recon["marginUsedAccountCcy"]) == sum(
        Decimal(p["marginRequiredAccountCcy"]) for p in data["positions"]
    )
    assert recon["reconciled"] is True and data["accountCurrency"] == "GBP"
    net = {row["currency"]: row["netAccountCcyEquivalent"] for row in data["currencyExposures"]}
    assert net == {"GBP": "16679.20", "EUR": "-2504.70", "JPY": "-3139.41", "USD": "-11034.85"}
    assert evidence.effective_time == QUOTE_TIME and evidence.availability_time == SNAPSHOT_TIME


def test_fx_risk_matches_independent_pip_margin_and_stop_arithmetic(adapter):
    evidence = adapter.fx_risk("GBP_USD", "BUY", "2500", as_of=CLOCK, stop_loss_price="1.26920")
    risk = evidence.payload["data"]["data"]["risk"]
    fixture = _price(adapter, "GBP_USD")
    bid, ask = Decimal(fixture["bid"]), Decimal(fixture["ask"])
    units, stop = Decimal(2500), Decimal("1.26920")
    pip = Decimal("0.0001")
    stop_pips = (ask - stop) / pip  # a BUY enters at the ask
    risk_usd = stop_pips * units * pip
    usd_to_gbp = 1 / ((bid + ask) / 2)
    assert Decimal(risk["entryPrice"]) == ask
    assert Decimal(risk["stopDistancePips"]) == stop_pips == Decimal(50)
    assert Decimal(risk["pipValueQuoteCcy"]) == units * pip
    assert Decimal(risk["notionalAccountCcy"]) == units  # GBP base amount
    assert Decimal(risk["marginRequiredAccountCcy"]) == (units * Decimal("0.0333")).quantize(PENNY, ROUND_CEILING)
    assert Decimal(risk["riskAmountAccountCcy"]) == (risk_usd * usd_to_gbp).quantize(PENNY, ROUND_CEILING)
    assert risk["riskAmountAccountCcy"] == "9.82" and risk["marginRequiredAccountCcy"] == "83.25"
    assert evidence.kind == "interpretation"
    assert any("no proposal, approval or order is created" in note for note in evidence.limitations)
    assert evidence.checksum == canonical_hash(evidence.payload)


def test_instruments_evidence_lists_gbp_pairs(adapter):
    evidence = adapter.instruments(as_of=CLOCK, currency="GBP")
    names = [row["name"] for row in evidence.payload["data"]["data"]["instruments"]]
    assert names == ["GBP_USD", "EUR_GBP", "GBP_JPY"]
    assert "marketStatus" not in evidence.payload["data"]["data"]


def test_a_clock_before_the_fixture_quotes_is_flagged_as_lookahead(adapter):
    early = adapter.fx_prices(["GBP_USD"], as_of=parse_utc("2026-11-25T09:00:00Z", field="test"))
    assert early.payload["point_in_time"]["valid_for_supplied_clock"] is False
    assert LOOKAHEAD_LIMITATION in early.limitations


# -- unsupported / invalid input ----------------------------------------------


def test_arguments_failing_the_advertised_schema_are_rejected_before_the_call(adapter, wire):
    for tool, arguments in (
        ("get_prices", {"instruments": []}),
        ("get_prices", {"instruments": ["gbp_usd"]}),
        ("get_prices", {"instruments": ["GBP/USD"]}),
        ("get_prices", {}),
        ("calculate_risk", {"instrument": "GBP_USD", "side": "LONG", "units": "100"}),
        ("calculate_risk", {"instrument": "GBP_USD", "side": "BUY", "units": 100}),
        ("calculate_risk", {"instrument": "GBP_USD", "side": "BUY", "units": "1e3"}),
        ("get_transactions", {"limit": 0}),
    ):
        with pytest.raises(ValidationFailure) as excinfo:
            adapter.call(tool, arguments)
        assert excinfo.value.details["tool"] == tool
    with pytest.raises(ValidationFailure):
        adapter.fx_risk("GBP_USD", "BUY", 2500, as_of=CLOCK)
    assert _tool_calls(wire) == []


def test_unsupported_instrument_and_bad_units_are_typed_errors(adapter):
    with pytest.raises(MissingMarketData) as missing:
        adapter.fx_prices(["GBP_SEK"], as_of=CLOCK)
    assert missing.value.details["server_error_code"] == "INSTRUMENT_NOT_FOUND"
    with pytest.raises(ValidationFailure) as sign:
        adapter.fx_risk("EUR_GBP", "SELL", "1000", as_of=CLOCK)  # SELL needs negative units
    assert sign.value.details["server_error_code"] == "INVALID_UNIT_SIGN"
    with pytest.raises(ValidationFailure) as precision:
        adapter.fx_risk("GBP_USD", "BUY", "10.5", as_of=CLOCK)
    assert precision.value.details["server_error_code"] == "INVALID_UNIT_PRECISION"
    with pytest.raises(ValidationFailure):
        adapter.fx_prices(["GBP_USD"], as_of=datetime(2026, 11, 27, 9, 30))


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
        with pytest.raises(ToolDenied):
            session.call(tool, dict(PROPOSAL_ARGS))
        assert session.client.calls == [{"tool": tool, "outcome": "DENIED"}]
        ledger = session.call("get_transactions", {})["data"]
        assert ledger["lastTransactionID"] == "1005" and len(ledger["transactions"]) == 5  # no order was booked
    assert _tool_calls(wire) == ["get_transactions"]


# -- malformed output and timeouts --------------------------------------------


@pytest.mark.parametrize(
    "result, message",
    [
        ({"content": [{"type": "text", "text": "502 Bad Gateway"}]}, "not valid JSON"),
        ({"content": [{"type": "text", "text": "[]"}]}, "non-object"),
        ({"content": [{"type": "text", "text": '{"tool": "get_exposure", "data": {}}'}]}, "unexpected envelope"),
        (
            {"content": [{"type": "text", "text": '{"tool": "get_prices", "data": {"prices": [{"source": "practice-http"}]}}'}]},
            "fixture transport",
        ),
        ({"isError": True, "content": [{"type": "text", "text": '{"error": {"code": "TRANSPORT_ERROR", "message": "x"}}'}]}, "TRANSPORT_ERROR"),
    ],
)
def test_malformed_or_error_tool_results_raise_integration_failure(adapter, monkeypatch, result, message):
    monkeypatch.setattr(McpStdioClient, "call_tool", lambda self, name, arguments=None: result)
    with pytest.raises(IntegrationFailure, match=message):
        adapter.fx_prices(["GBP_USD"], as_of=CLOCK)


@pytest.mark.parametrize(
    "script, message",
    [
        ("process.stdout.write('oops\\n'); setTimeout(() => {}, 10000);", "malformed JSON"),
        ("process.exit(4);", "closed its output stream"),
    ],
)
def test_a_broken_server_process_is_an_integration_failure(adapter, monkeypatch, script, message):
    node = resolve_toolchain_binary("node")
    monkeypatch.setattr(adapter, "command", lambda workdir: ([node, "-e", script], {}))
    with pytest.raises(IntegrationFailure, match=message):
        adapter.fx_exposure(as_of=CLOCK)


def test_request_deadline_raises_integration_timeout(settings):
    with pytest.raises(IntegrationTimeout):
        OandaMCPClient(settings, request_timeout_seconds=0.001).fx_exposure(as_of=CLOCK)


# -- determinism, isolation and the required proof ----------------------------


def test_evidence_is_deterministic_across_fresh_server_processes(adapter):
    for build in (
        lambda: adapter.fx_prices(["GBP_USD", "EUR_GBP"], as_of=CLOCK),
        lambda: adapter.fx_exposure(as_of=CLOCK),
        lambda: adapter.fx_risk("EUR_GBP", "SELL", "-1000", as_of=CLOCK, stop_loss_price="0.84000"),
    ):
        first, second = build(), build()
        assert first.canonical_hash() == second.canonical_hash()
        assert first.evidence_id == second.evidence_id


def test_nothing_is_written_into_the_sibling(adapter):
    before = _top_level(adapter.project_path)
    adapter.fx_exposure(as_of=CLOCK)
    adapter.call("get_transactions", {"limit": 2})
    assert _top_level(adapter.project_path) == before


def test_self_check_proves_fixture_backed_fx_analysis(adapter):
    evidence = adapter.self_check()
    assert evidence.project_number == 11 and evidence.status == IntegrationStatus.FIXTURE_VERIFIED
    assert evidence.output_sha256 == canonical_hash(evidence.summary)
    summary = evidence.summary
    assert summary["advertised_tools"] == ADVERTISED
    assert summary["allowed_tools"] == ALLOWED
    assert summary["excluded_tools"] == EXCLUDED
    assert summary["write_denial"]["denied"] == EXCLUDED
    assert summary["write_denial"]["requests_sent_to_server_for_denied_tools"] == 0
    proof = summary["proof"]
    assert [p["instrument"] for p in proof["prices"]] == ["GBP_USD", "EUR_GBP"]
    assert proof["exposure"]["navAccountCcy"] == "25072.19" and proof["exposure"]["reconciled"] is True
    assert proof["net_currency_exposure_gbp"]["USD"] == "-11034.85"
    assert proof["risk"]["riskAmountAccountCcy"] == "9.82"
    assert all(item["effective_time"] == "2026-11-26T10:29:58.000Z" for item in proof["evidence"])
    assert adapter.self_check().output_sha256 == evidence.output_sha256
