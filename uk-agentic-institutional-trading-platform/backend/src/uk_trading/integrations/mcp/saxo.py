"""Project 10 -- ``saxo-mcp-server``: simulated capability-aware multi-asset research.

The sibling is a TypeScript MCP server for Saxo SIM research. The adapter
starts its built stdio entry point (``dist/src/index.js``) in
``offline-fixture`` mode, where ``FixtureSaxoAdapter`` serves synthetic
fixtures; the sibling's SIM HTTP adapter and OAuth client make no requests.

Tool review (``src/mcp/server.ts``, ``src/services/saxoService.ts``):

* allowlisted, read-only (all carry ``readOnlyHint: true``):
  ``search_instruments``, ``get_account``, ``get_positions``, ``get_quote``,
  ``get_capabilities``;
* excluded: ``propose_order`` (stores an expiring order proposal),
  ``submit_approved_order`` (submits a SIM demo order), ``reconcile_proposal``
  (changes proposal state after querying the broker ledger), and the proposal
  inspection tools ``get_proposal`` / ``list_proposals`` (they read the
  proposal store this adapter can never populate, and ``list_proposals``
  refreshes expiry states).

"Capability-aware" means the server enforces its per-account policy on every
call: a quote for an asset type the account may not use is refused
(``ASSET_TYPE_NOT_PERMITTED`` -> ``CapabilityUnsupported``), a UIC paired with
the wrong asset type is refused (``UIC_ASSET_TYPE_MISMATCH`` ->
``ValidationFailure``) and a missing or unentitled SIM feed is reported as
``UNAVAILABLE`` (-> ``MissingMarketData``), never as a fabricated price.

Fixture coverage (``fixtures/*.json``, generated ``2026-11-28T10:00:00Z``):
LSE stocks AZN (UIC 211), HSBA (1489), SHEL (3021, quote not entitled); LSE
ETFs ISF (15810) and VUSA (19442, stale quote); FX spot GBPUSD (31) and EURGBP
(21); UK gilt UKT425_32 (44102, no SIM feed); UK 100 index CFD (4911); two GBP
SIM accounts with six positions. VOD, ULVR and BARC are not in the fixtures.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, Optional, Sequence

from uk_trading.domain.errors import (
    CapabilityUnsupported,
    IntegrationFailure,
    MissingMarketData,
    PlatformError,
    ValidationFailure,
)
from uk_trading.domain.models import AdapterEvidence, ResearchEvidence
from uk_trading.integrations.mcp.base import McpResearchAdapter, McpSession, parse_utc, require_clock


class SaxoMCPClient(McpResearchAdapter):
    project_number = 10
    project_dir = "saxo-mcp-server"
    capability = "SaxoMCPClient"
    responsibility = "Multi-asset research and account tools"
    required_proof = "simulated capability-aware tool call"
    operations = ["list_tools", "call", "capabilities", "quote", "instrument_search", "positions"]
    limitations = [
        "offline-fixture mode only: synthetic Saxo SIM fixtures, no Saxo connectivity or OAuth exchange",
        "fixtures cover AZN, HSBA, SHEL (unentitled), ISF, VUSA (stale), GBPUSD, EURGBP, a UK gilt (no feed) "
        "and a UK 100 index CFD",
        "LSE stock and ETF prices are quoted in GBP (pounds), not GBX; convert before comparing with GBX quotes",
        "quote fixtures carry relative ages, not absolute timestamps: effective time is the supplied clock "
        "minus the fixture quote age; LSE quotes are indicative and flagged as delayed by 15 minutes",
        "the sibling values bond positions as amount x price (no per-100 nominal convention)",
        "sibling-native identifiers are required: instrument.venue_ids['SAXO'] as '<uic>:<AssetType>' (e.g. 211:Stock)",
    ]

    server_name = "saxo-mcp-server"
    config_source = ("configs", "default.offline.json")
    config_env_var = "SAXO_MCP_CONFIG"
    fixture_files = (
        "fixtures/accounts.json",
        "fixtures/instruments.json",
        "fixtures/positions.json",
        "fixtures/quotes.json",
    )
    read_only_tools: ClassVar[frozenset[str]] = frozenset(
        {"search_instruments", "get_account", "get_positions", "get_quote", "get_capabilities"}
    )
    excluded_tools: ClassVar[dict[str, str]] = {
        "propose_order": "stores an expiring SIM order proposal",
        "submit_approved_order": "submits a SIM demo order for an approved proposal",
        "reconcile_proposal": "changes proposal state after querying the SIM order ledger",
        "get_proposal": "proposal-workflow tool; the adapter can never create a proposal to inspect",
        "list_proposals": "proposal-workflow tool; also refreshes proposal expiry states",
    }
    volatile_keys: ClassVar[frozenset[str]] = frozenset(
        {
            "correlationId",
            "timestampUtc",
            "quoteTimestampUtc",
            "checkedAtUtc",
            "expiresAtUtc",
            "secondsRemaining",
        }
    )
    error_code_map: ClassVar[dict[str, type[PlatformError]]] = {
        "INVALID_UIC": ValidationFailure,
        "UIC_ASSET_TYPE_MISMATCH": ValidationFailure,
        "ACCOUNT_NOT_FOUND": ValidationFailure,
        "UIC_NOT_FOUND": MissingMarketData,
        "ACCOUNT_NOT_PERMITTED": CapabilityUnsupported,
        "ACCOUNT_DISABLED": CapabilityUnsupported,
        "OPERATION_NOT_PERMITTED": CapabilityUnsupported,
        "ASSET_TYPE_NOT_PERMITTED": CapabilityUnsupported,
    }

    # -- launch ------------------------------------------------------------

    def offline_config(self, raw: dict[str, Any], workdir: Path) -> dict[str, Any]:
        raw["mode"] = "offline-fixture"
        raw["environment"] = "SIM"
        raw["fixturesDir"] = str(self.fixture_path("fixtures"))
        return raw

    # -- helpers -----------------------------------------------------------

    def _call(self, session: McpSession, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        raw = session.call(tool, arguments)
        meta = raw.get("meta")
        if not isinstance(meta, dict) or meta.get("environment") != "SIM":
            raise IntegrationFailure(f"saxo-mcp-server:{tool} did not answer from its SIM environment")
        return raw

    def _fixture_time(self, name: str, key: str) -> datetime:
        return parse_utc(self.fixture_json("fixtures", name).get(key), field=f"fixtures/{name}:{key}")

    # -- typed research ------------------------------------------------------

    def capabilities(self, *, as_of: datetime, session: Optional[McpSession] = None) -> ResearchEvidence:
        """SIM endpoint support, blocked-live guarantee and per-account policies (``get_capabilities``)."""
        clock = require_clock(as_of)
        with self._use(session) as live:
            raw = self._call(live, "get_capabilities", {})
        sim = raw.get("simCapabilities")
        policies = raw.get("accountPolicies")
        if not isinstance(sim, dict) or not isinstance(policies, dict):
            raise IntegrationFailure("saxo-mcp-server:get_capabilities returned no capability objects")
        if sim.get("adapter") != "offline-fixture" or sim.get("liveEndpointsBlocked") is not True:
            raise IntegrationFailure("saxo-mcp-server is not running on its offline fixture adapter")
        claims = [
            f"Saxo SIM adapter {sim.get('adapter')}: live endpoints blocked={sim.get('liveEndpointsBlocked')}, "
            f"quotes {(sim.get('endpoints') or {}).get('quotes')}",
        ]
        for key in sorted(policies):
            policy = policies[key] or {}
            claims.append(
                f"account {key}: asset types {', '.join(policy.get('allowedAssetTypes') or [])}; "
                f"order types {', '.join(policy.get('allowedOrderTypes') or [])}; "
                f"max order notional {policy.get('maxOrderNotionalGbp')} GBP"
            )
        fixture_time = self._fixture_time("accounts.json", "asOfUtc")
        return self.tool_evidence(
            "get_capabilities",
            {},
            raw,
            as_of=clock,
            effective_time=fixture_time,
            availability_time=fixture_time,
            claims=claims,
            limitations=[
                "capabilities describe the sibling's SIM policy config, not a real Saxo account entitlement",
                "the synthetic offline auth state is reported by the sibling; no token exists or is exchanged",
            ],
        )

    def quote(
        self,
        uic: int,
        asset_type: str,
        *,
        as_of: datetime,
        account_key: Optional[str] = None,
        session: Optional[McpSession] = None,
    ) -> ResearchEvidence:
        """Capability-checked SIM quote for an exact ``(uic, asset_type)`` pair (``get_quote``).

        With ``account_key`` the server also enforces that account's asset-type
        policy. An ``UNAVAILABLE`` feed raises ``MissingMarketData``.
        """
        clock = require_clock(as_of)
        arguments: dict[str, Any] = {"uic": uic, "assetType": asset_type}
        if account_key is not None:
            arguments["accountKey"] = account_key
        with self._use(session) as live:
            raw = self._call(live, "get_quote", arguments)
        quote = raw.get("quote")
        if not isinstance(quote, dict):
            raise IntegrationFailure("saxo-mcp-server:get_quote returned no quote object")
        if quote.get("status") != "AVAILABLE":
            raise MissingMarketData(
                f"Saxo SIM quote for {quote.get('symbol') or uic} ({asset_type}) is unavailable: "
                f"{quote.get('unavailableReason')}",
                details={"uic": uic, "assetType": asset_type, "unavailableReason": quote.get("unavailableReason")},
            )
        age = quote.get("quoteAgeSeconds")
        if isinstance(age, bool) or not isinstance(age, int):
            raise IntegrationFailure("saxo-mcp-server:get_quote returned no quote age")
        effective = clock - timedelta(seconds=age)
        notes: list[str] = []
        if quote.get("isStale"):
            notes.append(
                f"the sibling flags this quote as stale ({age}s old, limit {quote.get('maxQuoteAgeSeconds')}s): "
                "research only"
            )
        claims = [
            f"{quote.get('symbol')} (UIC {quote.get('uic')}, {quote.get('assetType')}): bid {quote.get('bid')} / "
            f"ask {quote.get('ask')} {quote.get('currency')}, mid {quote.get('mid')}, "
            f"price type {quote.get('priceTypeBid')}, delayed {quote.get('delayedByMinutes')} min, "
            f"market {quote.get('marketState')}, {age}s old, stale={quote.get('isStale')}",
        ]
        if account_key is not None:
            claims.append(f"account {account_key} is permitted to request {asset_type} quotes under the SIM policy")
        return self.tool_evidence(
            "get_quote",
            arguments,
            raw,
            as_of=clock,
            effective_time=effective,
            availability_time=effective,
            claims=claims,
            limitations=notes,
        )

    def instrument_search(
        self,
        query: Optional[str] = None,
        *,
        as_of: datetime,
        asset_types: Optional[Sequence[str]] = None,
        exchange_id: Optional[str] = None,
        account_key: Optional[str] = None,
        session: Optional[McpSession] = None,
    ) -> ResearchEvidence:
        """Canonical ``(uic, assetType)`` identities with tick/lot specs (``search_instruments``)."""
        clock = require_clock(as_of)
        arguments: dict[str, Any] = {"limit": 100}
        if query is not None:
            arguments["query"] = query
        if asset_types is not None:
            arguments["assetTypes"] = list(asset_types)
        if exchange_id is not None:
            arguments["exchangeId"] = exchange_id
        if account_key is not None:
            arguments["accountKey"] = account_key
        with self._use(session) as live:
            raw = self._call(live, "search_instruments", arguments)
        instruments = raw.get("instruments")
        if not isinstance(instruments, list):
            raise IntegrationFailure("saxo-mcp-server:search_instruments returned no instrument list")
        if not instruments:
            raise MissingMarketData("Saxo SIM fixtures contain no instrument matching the search", details=arguments)
        claims = [
            f"{item.get('symbol')} = UIC {item.get('uic')} / {item.get('assetType')} on {item.get('exchangeId')} "
            f"({item.get('currency')}), tick {item.get('tickSize')}, lot {item.get('lotSize')}, "
            f"quote entitlement {item.get('quoteEntitlement')}"
            for item in instruments
        ]
        fixture_time = self._fixture_time("instruments.json", "generatedAtUtc")
        return self.tool_evidence(
            "search_instruments",
            arguments,
            raw,
            as_of=clock,
            effective_time=fixture_time,
            availability_time=fixture_time,
            claims=claims,
        )

    def positions(
        self, *, as_of: datetime, account_key: Optional[str] = None, session: Optional[McpSession] = None
    ) -> ResearchEvidence:
        """Open SIM positions with GBP cost basis and honest unpriced counts (``get_positions``)."""
        clock = require_clock(as_of)
        arguments: dict[str, Any] = {}
        if account_key is not None:
            arguments["accountKey"] = account_key
        with self._use(session) as live:
            raw = self._call(live, "get_positions", arguments)
        rows = raw.get("positions")
        if not isinstance(rows, list):
            raise IntegrationFailure("saxo-mcp-server:get_positions returned no position list")
        claims = [
            f"{row.get('symbol')} ({row.get('assetType')}, {row.get('accountKey')}): amount {row.get('amount')}, "
            f"cost basis {row.get('costBasisGbp')} GBP, quote {row.get('quoteStatus')}, "
            f"market value {row.get('marketValueGbp')} GBP"
            for row in rows
        ]
        claims.append(
            f"{raw.get('positionCount')} position(s): {raw.get('valuedPositionCount')} valued, "
            f"{raw.get('unvaluedPositionCount')} unvalued (no SIM quote; never priced at zero)"
        )
        fixture_time = self._fixture_time("positions.json", "asOfUtc")
        return self.tool_evidence(
            "get_positions",
            arguments,
            raw,
            as_of=clock,
            effective_time=fixture_time,
            availability_time=fixture_time,
            claims=claims,
            limitations=[
                "position marks use the relative-age quote fixtures; unvalued positions have null market values"
            ],
        )

    # -- contract ------------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        clock = self.settings.scenario_clock
        multi, equity_only = "SIM-UK-MULTI-001", "SIM-UK-EQUITY-002"
        with self.session() as session:
            tools = session.describe_tools()
            caps = self.capabilities(as_of=clock, session=session)
            policies = caps.payload["data"]["accountPolicies"]
            fx_allowed = {key: "FxSpot" in policies[key]["allowedAssetTypes"] for key in (multi, equity_only)}
            azn = self.quote(211, "Stock", as_of=clock, account_key=multi, session=session)
            fx = self.quote(31, "FxSpot", as_of=clock, account_key=multi, session=session)
            refusals = {
                "fx_quote_on_equity_only_account": self._refusal(
                    session, clock, 31, "FxSpot", equity_only, CapabilityUnsupported
                ),
                "uic_with_wrong_asset_type": self._refusal(session, clock, 211, "FxSpot", None, ValidationFailure),
                "unentitled_quote_never_fabricated": self._refusal(
                    session, clock, 3021, "Stock", multi, MissingMarketData
                ),
            }
            deny = self.deny_proof(session)
        azn_quote = azn.payload["data"]["quote"]
        fx_quote = fx.payload["data"]["quote"]
        proof = {
            "adapter": caps.payload["data"]["simCapabilities"]["adapter"],
            "live_endpoints_blocked": caps.payload["data"]["simCapabilities"]["liveEndpointsBlocked"],
            "fx_spot_permitted_by_account_policy": fx_allowed,
            "azn_quote": {key: azn_quote.get(key) for key in ("symbol", "bid", "ask", "mid", "currency", "status")},
            "gbpusd_quote": {key: fx_quote.get(key) for key in ("symbol", "bid", "ask", "mid", "currency", "status")},
            "capability_refusals": refusals,
            "evidence": self.evidence_summary((caps, azn, fx)),
        }
        return self.self_check_evidence(
            tools=tools,
            proof=proof,
            deny=deny,
            invoked_tools=["get_capabilities", "get_quote"],
        )

    def _refusal(
        self,
        session: McpSession,
        clock: datetime,
        uic: int,
        asset_type: str,
        account_key: Optional[str],
        expected: type[PlatformError],
    ) -> dict[str, Any]:
        try:
            self.quote(uic, asset_type, as_of=clock, account_key=account_key, session=session)
        except expected as exc:
            return {
                "error": exc.code,
                "server_error_code": exc.details.get("server_error_code") or exc.details.get("unavailableReason"),
            }
        raise IntegrationFailure(
            f"saxo-mcp-server did not refuse quote ({uic}, {asset_type}, {account_key}) as {expected.__name__}"
        )
