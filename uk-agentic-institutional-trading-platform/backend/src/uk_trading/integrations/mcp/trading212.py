"""Project 8 -- ``trading-212-mcp-server``: schema-validated read-only tool calls.

The sibling is a TypeScript MCP server wrapping the Trading 212 beta API. The
adapter starts its built stdio entry point (``dist/src/index.js``) in
``offline_fixture`` mode, where a ``FixtureTransport`` serves synthetic JSON
fixtures; the sibling's HTTP transport is never constructed.

Tool review (``src/mcp/server.ts``, ``src/domain/service.ts``):

* allowlisted, read-only: ``list_instruments``, ``get_account``,
  ``get_positions``, ``list_orders``, ``get_rate_limits``;
* excluded: ``propose_order`` (stores an order proposal and is the first step
  of the sibling's order workflow) and ``approve_demo_order`` (submits a demo
  order). Neither is callable through this adapter.

Fixture coverage (``fixtures/*.json``, dataset ``synthetic-uk-t212-demo-v1``,
generated ``2026-11-28T10:00:00Z``): LSE ETFs VUAG, VWRL, ISF, IGLT and LSE
stocks AZN and SHEL; one ``DEMO_INVEST`` GBP account with three ETF positions.
HSBA, VOD, ULVR and BARC are not in the fixtures.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, Optional

from uk_trading.domain.errors import (
    IntegrationFailure,
    MissingMarketData,
    PlatformError,
    StaleData,
    ValidationFailure,
)
from uk_trading.domain.models import AdapterEvidence, ResearchEvidence
from uk_trading.integrations.mcp.base import McpResearchAdapter, McpSession, parse_utc, require_clock


class Trading212MCPClient(McpResearchAdapter):
    project_number = 8
    project_dir = "trading-212-mcp-server"
    capability = "Trading212MCPClient"
    responsibility = "UK stock/ETF account and market tools"
    required_proof = "schema-validated mock/read-only tool calls"
    operations = ["list_tools", "call", "instrument_research", "account_summary", "positions"]
    limitations = [
        "offline_fixture mode only: synthetic fixtures (dataset synthetic-uk-t212-demo-v1), no Trading 212 connectivity",
        "fixtures cover LSE ETFs VUAG/VWRL/ISF/IGLT and LSE stocks AZN/SHEL only",
        "instrument prices are static fixture reference prices quoted in the instrument currencyCode (GBX or GBP), "
        "not live or executable quotes",
        "the server stamps results with its wall clock; evidence times come from the fixture generatedAtUtc instead",
        "the sibling enforces per-endpoint quotas per process (e.g. one instruments call per 50s); "
        "each adapter call uses a fresh server process",
        "sibling-native tickers (e.g. AZNl_EQ) are required: instrument.venue_ids['T212']",
    ]

    server_name = "trading-212-mcp-server"
    config_source = ("configs", "default.config.json")
    config_env_var = "T212_MCP_CONFIG"
    fixture_files = (
        "fixtures/account.json",
        "fixtures/instruments.json",
        "fixtures/orders.json",
        "fixtures/positions.json",
    )
    read_only_tools: ClassVar[frozenset[str]] = frozenset(
        {"list_instruments", "get_account", "get_positions", "list_orders", "get_rate_limits"}
    )
    excluded_tools: ClassVar[dict[str, str]] = {
        "propose_order": "creates and stores a demo order proposal (order workflow step 1)",
        "approve_demo_order": "submits a demo order when given an approval token",
    }
    volatile_keys: ClassVar[frozenset[str]] = frozenset(
        {
            "correlationId",
            "timestampUtc",
            "snapshotTimestampUtc",
            "rateLimit",
            "resetAtEpochSeconds",
            "resetAtUtc",
            "remaining",
            "used",
        }
    )
    error_code_map: ClassVar[dict[str, type[PlatformError]]] = {
        "VALIDATION_ERROR": ValidationFailure,
        "STALE_DATA": StaleData,
    }

    # -- launch ------------------------------------------------------------

    def offline_config(self, raw: dict[str, Any], workdir: Path) -> dict[str, Any]:
        raw["mode"] = "offline_fixture"
        transport = dict(raw.get("transport") or {})
        transport["allowExternalDemo"] = False
        transport["fixturesDir"] = str(self.fixture_path("fixtures"))
        raw["transport"] = transport
        # No audit file: the default would be written into the sibling's artifacts/.
        raw["audit"] = {}
        return raw

    def extra_env(self, workdir: Path) -> dict[str, str]:
        return {
            "T212_MCP_MODE": "offline_fixture",
            # Unused by read-only tools; pinned to the temp dir so nothing can land in the sibling.
            "T212_PROPOSAL_STORE_PATH": str(workdir / "proposals.json"),
        }

    # -- helpers -----------------------------------------------------------

    def _fixture_time(self, name: str) -> datetime:
        data = self.fixture_json("fixtures", name)
        value = data.get("generatedAtUtc") or (data.get("metadata") or {}).get("generatedAtUtc")
        return parse_utc(value, field=f"fixtures/{name}:generatedAtUtc")

    @staticmethod
    def _data(raw: dict[str, Any], tool: str) -> dict[str, Any]:
        data = raw.get("data")
        if raw.get("ok") is not True or not isinstance(data, dict):
            raise IntegrationFailure(f"trading-212-mcp-server:{tool} returned an unexpected envelope")
        return data

    # -- typed research ------------------------------------------------------

    def instrument_research(
        self,
        query: str,
        *,
        as_of: datetime,
        instrument_type: Optional[str] = None,
        currency_code: Optional[str] = None,
        session: Optional[McpSession] = None,
    ) -> ResearchEvidence:
        """Instrument metadata and fixture reference prices matching ``query`` (``list_instruments``)."""
        clock = require_clock(as_of)
        arguments: dict[str, Any] = {"query": query, "limit": 100}
        if instrument_type is not None:
            arguments["type"] = instrument_type
        if currency_code is not None:
            arguments["currencyCode"] = currency_code
        with self._use(session) as live:
            raw = live.call("list_instruments", arguments)
        data = self._data(raw, "list_instruments")
        items = data.get("items")
        if not isinstance(items, list):
            raise IntegrationFailure("trading-212-mcp-server:list_instruments returned no item list")
        if not items:
            raise MissingMarketData(
                f"Trading 212 fixtures contain no instrument matching {query!r}",
                details={"query": query, "type": instrument_type, "currencyCode": currency_code},
            )
        claims = [
            f"{item['ticker']} ({item['shortName']}, {item['type']}, ISIN {item['isin']}): fixture reference price "
            f"{item['referencePrice']} {item['currencyCode']}, min trade quantity {item['minTradeQuantity']}"
            for item in items
        ]
        notes: list[str] = []
        if data.get("hasMore"):
            notes.append("result page is truncated (hasMore=true); only the first 100 matches are included")
        fixture_time = self._fixture_time("instruments.json")
        return self.tool_evidence(
            "list_instruments",
            arguments,
            raw,
            as_of=clock,
            effective_time=fixture_time,
            availability_time=fixture_time,
            claims=claims,
            limitations=notes,
        )

    def account_summary(self, *, as_of: datetime, session: Optional[McpSession] = None) -> ResearchEvidence:
        """Account metadata and exact GBP cash breakdown (``get_account``)."""
        clock = require_clock(as_of)
        with self._use(session) as live:
            raw = live.call("get_account", {})
        data = self._data(raw, "get_account")
        account, cash = data.get("account"), data.get("cash")
        if not isinstance(account, dict) or not isinstance(cash, dict):
            raise IntegrationFailure("trading-212-mcp-server:get_account returned no account/cash objects")
        currency = account.get("currencyCode")
        claims = [
            f"Trading 212 fixture account {account.get('id')} is {account.get('accountType')} in {currency}",
            f"cash: free {cash.get('free')} {currency}, total {cash.get('total')} {currency}, "
            f"invested {cash.get('invested')} {currency}, blocked {cash.get('blocked')} {currency}",
        ]
        fixture_time = self._fixture_time("account.json")
        return self.tool_evidence(
            "get_account",
            {},
            raw,
            as_of=clock,
            effective_time=fixture_time,
            availability_time=fixture_time,
            claims=claims,
            limitations=[
                "executionEligible describes the sibling's own demo workflow only; this adapter cannot place orders"
            ],
        )

    def positions(
        self, *, as_of: datetime, ticker: Optional[str] = None, session: Optional[McpSession] = None
    ) -> ResearchEvidence:
        """Open fixture positions with the sibling's exact GBX->GBP valuation (``get_positions``)."""
        clock = require_clock(as_of)
        arguments: dict[str, Any] = {"limit": 100}
        if ticker is not None:
            arguments["ticker"] = ticker
        with self._use(session) as live:
            raw = live.call("get_positions", arguments)
        data = self._data(raw, "get_positions")
        items = data.get("items")
        if not isinstance(items, list):
            raise IntegrationFailure("trading-212-mcp-server:get_positions returned no item list")
        claims = [
            f"{item['ticker']}: quantity {item['quantity']} at {item['currentPrice']} {item['currencyCode']} = "
            f"market value {item['marketValueGbp']} GBP, unrealised P&L {item['unrealizedPnlGbp']} GBP"
            for item in items
        ]
        claims.append(
            f"{data.get('totalPositions')} position(s): total market value {data.get('totalMarketValueGbp')} GBP, "
            f"total unrealised P&L {data.get('totalUnrealizedPnlGbp')} GBP"
        )
        notes: list[str] = []
        if ticker is not None and not items:
            notes.append(f"no fixture position is held in {ticker}; this is an absent position, not missing data")
        fixture_time = self._fixture_time("positions.json")
        return self.tool_evidence(
            "get_positions",
            arguments,
            raw,
            as_of=clock,
            effective_time=fixture_time,
            availability_time=fixture_time,
            claims=claims,
            limitations=notes,
        )

    # -- contract ------------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        clock = self.settings.scenario_clock
        with self.session() as session:
            tools = session.describe_tools()
            instruments = self.instrument_research("AZN", as_of=clock, session=session)
            account = self.account_summary(as_of=clock, session=session)
            holdings = self.positions(as_of=clock, session=session)
            deny = self.deny_proof(session)
        azn = instruments.payload["data"]["data"]["items"][0]
        totals = holdings.payload["data"]["data"]
        proof = {
            "instrument": self._pick(azn, ("ticker", "shortName", "type", "isin", "currencyCode", "referencePrice")),
            "account": account.payload["data"]["data"]["account"],
            "cash_free_gbp": account.payload["data"]["data"]["cash"]["free"],
            "positions": [item["ticker"] for item in totals["items"]],
            "total_market_value_gbp": totals["totalMarketValueGbp"],
            "total_unrealized_pnl_gbp": totals["totalUnrealizedPnlGbp"],
            "evidence": self.evidence_summary((instruments, account, holdings)),
        }
        return self.self_check_evidence(
            tools=tools,
            proof=proof,
            deny=deny,
            invoked_tools=["list_instruments", "get_account", "get_positions"],
        )

    @staticmethod
    def _pick(item: dict[str, Any], keys: tuple[str, ...]) -> dict[str, Any]:
        return {key: item.get(key) for key in keys}
