"""Project 9 -- ``ig-mcp-server``: read-only derivative research and bounded sizing.

The sibling is a TypeScript MCP server for IG spread-bet/CFD research. The
adapter starts its built stdio entry point (``dist/src/index.js``) in
``offline`` mode, where ``OfflineIgBrokerAdapter`` serves synthetic fixtures;
the sibling's demo REST adapter is never constructed.

Tool review (``src/mcp/server.ts``, ``src/services/proposalService.ts``,
``src/adapters/offlineAdapter.ts``):

* allowlisted, read-only: ``search_markets``, ``get_market``,
  ``get_positions``, ``get_sentiment``;
* excluded: ``create_demo_proposal`` -- reviewed and **not** pure: besides
  sizing it stores a proposal in the server's proposal map
  (``AWAITING_TRUSTED_APPROVAL``) and writes a ``PROPOSAL_CREATED`` audit
  event, so it is not eligible for ``reviewed_pure_tools``;
  ``execute_demo_proposal`` (submits a demo deal); ``get_deal_confirmation``
  (reconciles a deal reference and commits the pending position on
  ``ACCEPTED``).

Bounded sizing without a proposal record: the server exposes no pure sizing
tool, so :meth:`IGMCPClient.size_proposal` reads the market and the positions
through the read-only MCP tools and then runs the sibling's own *pure* domain
functions -- ``calculateDeterministicSizing`` (``dist/src/domain/sizing.js``)
and ``evaluateProposalPolicy`` (``dist/src/domain/policy.js``), with the risk
policy from the sibling's ``configs/default.offline.json`` -- in a bounded
``node`` subprocess (fixed argv, JSON on stdin/stdout). Both functions were
reviewed: they only do exact-decimal arithmetic on their arguments; they hold
no state, perform no I/O and create no proposal, approval or order. No sizing
or policy arithmetic is re-implemented in Python.

Fixture coverage (``fixtures/*.json``, dataset ``synthetic-uk-ig-v1``): FTSE
100 daily spread bet ``IX.D.FTSE.DAILY.IP`` and CFD ``IX.D.FTSE.CFD.IP``,
GBP/USD spread bet, EUR/GBP mini CFD, AstraZeneca spread bet (market CLOSED),
Shell spread bet (no sentiment), spot gold (deliberately stale quote); one GBP
demo account with two open positions. Market fixtures carry *relative* quote
ages, not absolute timestamps.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, ClassVar, Optional, Union

from uk_trading.config import OFFLINE_SIMULATION
from uk_trading.domain.errors import (
    IntegrationFailure,
    MissingMarketData,
    PlatformError,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, utc_iso
from uk_trading.domain.models import AdapterEvidence, ResearchEvidence
from uk_trading.domain.money import to_decimal
from uk_trading.integrations.mcp.base import (
    McpResearchAdapter,
    McpSession,
    require_clock,
    scrub_volatile,
    validate_tool_arguments,
)
from uk_trading.integrations.process import resolve_toolchain_binary, run_bounded

# Fixed ES-module program for the bounded sizing subprocess. It only imports the
# sibling's built pure domain modules; every input arrives as JSON on stdin.
_SIZING_PROGRAM = """
import path from 'node:path';
import { pathToFileURL } from 'node:url';
const root = process.cwd();
const load = (rel) => import(pathToFileURL(path.resolve(root, rel)).href);
const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const input = JSON.parse(Buffer.concat(chunks).toString('utf8'));
const { calculateDeterministicSizing } = await load('dist/src/domain/sizing.js');
const { evaluateProposalPolicy } = await load('dist/src/domain/policy.js');
const { loadConfigFile } = await load('dist/src/config/loader.js');
const config = loadConfigFile(path.resolve(root, 'configs/default.offline.json'));
const request = input.request;
const sizing = calculateDeterministicSizing({
  market: input.market,
  direction: request.direction,
  size: request.size,
  stopDistancePoints: request.stopDistancePoints,
  limitDistancePoints: request.limitDistancePoints,
});
const evaluation = evaluateProposalPolicy({
  config, request, market: input.market, positions: input.positions, sizing,
});
process.stdout.write(JSON.stringify({
  configVersion: config.configVersion,
  mode: config.mode,
  riskPolicy: config.riskPolicy,
  sizing,
  policyPassed: evaluation.passed,
  policyChecks: evaluation.checks,
}));
"""

DecimalLike = Union[str, int, Decimal]


class IGMCPClient(McpResearchAdapter):
    project_number = 9
    project_dir = "ig-mcp-server"
    capability = "IGMCPClient"
    responsibility = "Derivative research and sizing"
    required_proof = "read-only research and bounded proposal (sizing) calculation"
    operations = [
        "list_tools",
        "call",
        "search_markets",
        "market_research",
        "sentiment",
        "exposure",
        "size_proposal",
    ]
    limitations = [
        "offline mode only: synthetic fixtures (dataset synthetic-uk-ig-v1), no IG connectivity",
        "fixtures cover FTSE 100 spread bet/CFD, GBP/USD and EUR/GBP, AZN (closed), SHEL and a stale gold quote",
        "market fixtures carry relative quote ages, not absolute timestamps: effective time is the supplied "
        "clock minus the fixture quote age; sentiment and positions have no fixture timestamp at all",
        "prices are IG points (FX pairs are scaled by scalingFactor); stake sizes are GBP per point "
        "(spread bet) or contracts (CFD); exposure and margin are GBP-only",
        "size_proposal is a calculation only: no proposal, approval or order record is created anywhere",
        "sibling-native EPICs are required: instrument.venue_ids['IG'] (e.g. IX.D.FTSE.DAILY.IP)",
    ]

    server_name = "ig-mcp-server"
    config_source = ("configs", "default.offline.json")
    config_env_var = "IG_MCP_CONFIG"
    fixture_files = ("fixtures/markets.json", "fixtures/positions.json", "fixtures/sentiment.json")
    read_only_tools: ClassVar[frozenset[str]] = frozenset(
        {"search_markets", "get_market", "get_positions", "get_sentiment"}
    )
    excluded_tools: ClassVar[dict[str, str]] = {
        "create_demo_proposal": "stores a proposal awaiting approval and writes an audit event (not a pure sizing tool)",
        "execute_demo_proposal": "submits a demo deal for an approved proposal",
        "get_deal_confirmation": "reconciles a deal reference and commits the pending position when ACCEPTED",
    }
    volatile_keys: ClassVar[frozenset[str]] = frozenset(
        {
            "correlationId",
            "timestampUtc",
            "updateTimeUtc",
            "evaluatedAtUtc",
            "quoteTimestampUtc",
            "retrievedAtUtc",
            "asOfUtc",
        }
    )
    error_code_map: ClassVar[dict[str, type[PlatformError]]] = {"MARKET_NOT_FOUND": MissingMarketData}

    #: Tool whose advertised input schema bounds a sizing request. It is never called.
    _PROPOSAL_SCHEMA_TOOL = "create_demo_proposal"

    # -- launch ------------------------------------------------------------

    def offline_config(self, raw: dict[str, Any], workdir: Path) -> dict[str, Any]:
        raw["mode"] = "offline"
        raw.pop("demoRest", None)
        raw["fixturesDir"] = str(self.fixture_path("fixtures"))
        raw["auditLogPath"] = str(workdir / "audit.jsonl")
        return raw

    # -- helpers -----------------------------------------------------------

    def _call(self, session: McpSession, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        raw = session.call(tool, arguments)
        meta = raw.get("meta")
        if (
            not isinstance(meta, dict)
            or meta.get("environment") != "OFFLINE_DEMO"
            or meta.get("adapter") != "offline-fixture-adapter"
        ):
            raise IntegrationFailure(
                f"ig-mcp-server:{tool} did not answer from its offline fixture adapter",
                details={"tool": tool},
            )
        return raw

    @staticmethod
    def _quote_age(market: dict[str, Any]) -> Optional[timedelta]:
        age = (market.get("freshness") or {}).get("quoteAgeMs")
        if isinstance(age, bool) or not isinstance(age, int):
            return None
        return timedelta(milliseconds=age)

    @staticmethod
    def _market_claim(market: dict[str, Any]) -> str:
        freshness = market.get("freshness") or {}
        return (
            f"{market.get('epic')} {market.get('instrumentName')} ({market.get('productType')}, "
            f"{market.get('currencyCode')}): bid {market.get('bid')} / offer {market.get('offer')} points, "
            f"status {market.get('marketStatus')}, quote {freshness.get('state')} "
            f"({freshness.get('quoteAgeMs')} ms old)"
        )

    # -- typed research ------------------------------------------------------

    def search_markets(
        self, search_term: str, *, as_of: datetime, limit: int = 20, session: Optional[McpSession] = None
    ) -> ResearchEvidence:
        """Markets matching a keyword/EPIC with quote freshness (``search_markets``)."""
        clock = require_clock(as_of)
        arguments = {"searchTerm": search_term, "limit": limit}
        with self._use(session) as live:
            raw = self._call(live, "search_markets", arguments)
        markets = raw.get("markets")
        if not isinstance(markets, list):
            raise IntegrationFailure("ig-mcp-server:search_markets returned no market list")
        if not markets:
            raise MissingMarketData(f"IG fixtures contain no market matching {search_term!r}")
        ages = [self._quote_age(m) for m in markets]
        known = [age for age in ages if age is not None]
        effective = clock - max(known) if known else clock
        return self.tool_evidence(
            "search_markets",
            arguments,
            raw,
            as_of=clock,
            effective_time=effective,
            availability_time=effective,
            claims=[self._market_claim(m) for m in markets],
            limitations=["effective time is that of the oldest quote in the result"],
        )

    def market_research(
        self, epic: str, *, as_of: datetime, session: Optional[McpSession] = None
    ) -> ResearchEvidence:
        """EPIC details, dealing rules, quote and freshness (``get_market``)."""
        clock = require_clock(as_of)
        arguments = {"epic": epic}
        with self._use(session) as live:
            raw = self._call(live, "get_market", arguments)
        market = raw.get("market")
        if not isinstance(market, dict):
            raise IntegrationFailure("ig-mcp-server:get_market returned no market object")
        rules = market.get("dealingRules") or {}
        age = self._quote_age(market)
        notes: list[str] = []
        if age is None:
            notes.append("the quote has no usable age; effective time defaults to the supplied clock")
        if market.get("marketStatus") != "TRADEABLE":
            notes.append(f"market status is {market.get('marketStatus')}: research only")
        effective = clock - age if age is not None else clock
        claims = [
            self._market_claim(market),
            f"dealing rules: min size {rules.get('minDealSize')}, size step {rules.get('sizeStepIncrement')}, "
            f"min stop distance {rules.get('minNormalStopOrLimitDistance')} points, "
            f"max stop distance {rules.get('maxStopOrLimitDistance')} points",
            f"value of one point {market.get('valueOfOnePip')} {market.get('currencyCode')}, "
            f"contract size {market.get('contractSize')}, margin factor {market.get('marginFactor')}",
        ]
        return self.tool_evidence(
            "get_market",
            arguments,
            raw,
            as_of=clock,
            effective_time=effective,
            availability_time=effective,
            claims=claims,
            limitations=notes,
        )

    def sentiment(self, market_id: str, *, as_of: datetime, session: Optional[McpSession] = None) -> ResearchEvidence:
        """IG client sentiment (% long / % short) for a marketId (``get_sentiment``)."""
        clock = require_clock(as_of)
        arguments = {"marketId": market_id}
        with self._use(session) as live:
            raw = self._call(live, "get_sentiment", arguments)
        sentiment = raw.get("sentiment")
        if not isinstance(sentiment, dict):
            raise IntegrationFailure("ig-mcp-server:get_sentiment returned no sentiment object")
        if sentiment.get("available") is not True:
            raise MissingMarketData(
                f"IG client sentiment is unavailable for marketId {market_id!r}",
                details={"marketId": market_id, "reason": sentiment.get("reason")},
            )
        claims = [
            f"IG client sentiment for {sentiment.get('marketId')}: {sentiment.get('longPositionPercentage')}% long / "
            f"{sentiment.get('shortPositionPercentage')}% short (synthetic fixture)"
        ]
        return self.tool_evidence(
            "get_sentiment",
            arguments,
            raw,
            as_of=clock,
            effective_time=clock,
            availability_time=clock,
            claims=claims,
            limitations=["the sentiment fixture has no timestamp; effective time is the supplied clock"],
        )

    def exposure(self, *, as_of: datetime, session: Optional[McpSession] = None) -> ResearchEvidence:
        """Open demo positions with the sibling's exact GBP exposure/margin aggregate (``get_positions``)."""
        clock = require_clock(as_of)
        with self._use(session) as live:
            raw = self._call(live, "get_positions", {})
        aggregate, account = raw.get("aggregate"), raw.get("account")
        if not isinstance(aggregate, dict) or not isinstance(account, dict):
            raise IntegrationFailure("ig-mcp-server:get_positions returned no account/aggregate objects")
        claims = [
            f"IG fixture account {account.get('accountId')} ({account.get('currency')}): balance "
            f"{account.get('balance')}, available {account.get('available')}",
            f"{aggregate.get('positionCount')} open position(s): gross exposure {aggregate.get('grossExposureGbp')} GBP, "
            f"net exposure {aggregate.get('netExposureGbp')} GBP, margin used {aggregate.get('totalMarginUsedGbp')} GBP "
            f"({aggregate.get('marginUtilizationPct')}%), defined stop risk {aggregate.get('totalDefinedStopRiskGbp')} GBP",
        ]
        return self.tool_evidence(
            "get_positions",
            {},
            raw,
            as_of=clock,
            effective_time=clock,
            availability_time=clock,
            claims=claims,
            limitations=["positions are marked to the fixture quotes; effective time is the supplied clock"],
        )

    # -- bounded sizing ------------------------------------------------------

    def size_proposal(
        self,
        epic: str,
        direction: str,
        size: DecimalLike,
        stop_distance_points: DecimalLike,
        *,
        as_of: datetime,
        limit_distance_points: Optional[DecimalLike] = None,
        guaranteed_stop: bool = False,
        session: Optional[McpSession] = None,
    ) -> dict[str, Any]:
        """Deterministic CFD/spread-bet sizing and policy bounds for a hypothetical trade.

        Returns a non-executing dictionary. Nothing is stored on the server:
        the proposal tool is excluded and only read-only tools are called.
        ``policy_passed`` is ``False`` (with ``failed_rules``) when the request
        breaches the sibling's size/stop/risk/exposure/margin bounds.
        """
        clock = require_clock(as_of)
        size_dec = to_decimal(size, field="size")
        stop_dec = to_decimal(stop_distance_points, field="stop_distance_points")
        if size_dec <= 0 or stop_dec <= 0:
            raise ValidationFailure("size and stop_distance_points must be positive decimals")
        request: dict[str, Any] = {
            "intent": "PAPER",
            "epic": epic,
            "direction": direction,
            "size": format(size_dec, "f"),
            "stopDistancePoints": format(stop_dec, "f"),
            "guaranteedStop": bool(guaranteed_stop),
            "rationale": "flagship bounded sizing calculation (no proposal record)",
        }
        if limit_distance_points is not None:
            limit_dec = to_decimal(limit_distance_points, field="limit_distance_points")
            if limit_dec <= 0:
                raise ValidationFailure("limit_distance_points must be a positive decimal")
            request["limitDistancePoints"] = format(limit_dec, "f")

        with self._use(session) as live:
            # Bound the request with the advertised schema of the (never called) proposal tool.
            validate_tool_arguments(
                self._PROPOSAL_SCHEMA_TOOL, live.client.tool_schema(self._PROPOSAL_SCHEMA_TOOL), request
            )
            market_raw = self._call(live, "get_market", {"epic": epic})
            positions_raw = self._call(live, "get_positions", {})
        market = market_raw.get("market")
        if not isinstance(market, dict):
            raise IntegrationFailure("ig-mcp-server:get_market returned no market object")
        positions = {key: positions_raw.get(key) for key in ("account", "positions", "aggregate", "asOfUtc")}

        run = run_bounded(
            [resolve_toolchain_binary("node"), "--input-type=module", "--eval", _SIZING_PROGRAM],
            cwd=self.project_path,
            allowed_root=self.project_path,
            timeout_seconds=min(self.settings.subprocess_timeout_seconds, 30.0),
            max_output_bytes=1024 * 1024,
            stdin_text=json.dumps({"request": request, "market": market, "positions": positions}),
        )
        computed = run.json()
        if not isinstance(computed, dict) or computed.get("mode") != "offline":
            raise IntegrationFailure("ig-mcp-server sizing module returned an unexpected result")
        checks = computed.get("policyChecks")
        sizing = computed.get("sizing")
        if not isinstance(checks, list) or not isinstance(computed.get("policyPassed"), bool):
            raise IntegrationFailure("ig-mcp-server policy module returned an unexpected result")
        if not isinstance(sizing, dict):
            raise MissingMarketData(
                f"IG sizing is not computable for {epic}: no usable two-way quote",
                details={"epic": epic, "marketStatus": market.get("marketStatus")},
            )

        age = self._quote_age(market)
        stable_market, removed = scrub_volatile(market, self.volatile_keys)
        result: dict[str, Any] = {
            "kind": "paper_sizing_calculation",
            "mode": OFFLINE_SIMULATION,
            "project": self.project_dir,
            "request": {
                "epic": epic,
                "direction": direction,
                "size": request["size"],
                "stop_distance_points": request["stopDistancePoints"],
                "limit_distance_points": request.get("limitDistancePoints"),
                "guaranteed_stop": request["guaranteedStop"],
            },
            "sizing": sizing,
            "policy_passed": computed["policyPassed"],
            "failed_rules": [c.get("ruleId") for c in checks if isinstance(c, dict) and not c.get("passed")],
            "policy_checks": checks,
            "risk_policy": computed.get("riskPolicy"),
            "config_version": computed.get("configVersion"),
            "executable": False,
            "requires_human_approval": True,
            "proposal_record_created": False,
            "approval_record_created": False,
            "order_created": False,
            "as_of": utc_iso(clock),
            "quote_effective_time": utc_iso(clock - age) if age is not None else None,
            "inputs": {
                "market": stable_market,
                "account": positions_raw.get("account"),
                "positions_aggregate": positions_raw.get("aggregate"),
                "volatile_fields_removed": removed,
            },
            "source_refs": [
                self.source_ref("get_market", {"epic": epic}),
                self.source_ref("get_positions", {}),
            ],
            "invoked": [
                "node dist/src/domain/sizing.js#calculateDeterministicSizing",
                "node dist/src/domain/policy.js#evaluateProposalPolicy",
                "node dist/src/config/loader.js#loadConfigFile(configs/default.offline.json)",
            ],
            "fixture": self.fixture_manifest(),
            "limitations": list(self.limitations),
        }
        result["result_sha256"] = canonical_hash(result)
        return result

    # -- contract ------------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        clock = self.settings.scenario_clock
        epic = "IX.D.FTSE.DAILY.IP"
        with self.session() as session:
            tools = session.describe_tools()
            market = self.market_research(epic, as_of=clock, session=session)
            mood = self.sentiment("FTSE", as_of=clock, session=session)
            sizing = self.size_proposal(epic, "BUY", "2", "40", as_of=clock, limit_distance_points="80", session=session)
            deny = self.deny_proof(session)
        quote = market.payload["data"]["market"]
        proof = {
            "market": {key: quote.get(key) for key in ("epic", "productType", "marketStatus", "bid", "offer")},
            "quote_freshness": quote["freshness"]["state"],
            "sentiment": {
                key: mood.payload["data"]["sentiment"].get(key)
                for key in ("marketId", "longPositionPercentage", "shortPositionPercentage")
            },
            "sizing": {
                key: sizing["sizing"].get(key)
                for key in (
                    "referenceEntryPrice",
                    "stopLevel",
                    "limitLevel",
                    "riskPerPointGbp",
                    "maxLossGbp",
                    "notionalExposureGbp",
                    "requiredMarginGbp",
                    "rewardToRiskRatio",
                )
            },
            "sizing_policy_passed": sizing["policy_passed"],
            "sizing_failed_rules": sizing["failed_rules"],
            "sizing_executable": sizing["executable"],
            "sizing_proposal_record_created": sizing["proposal_record_created"],
            "sizing_result_sha256": sizing["result_sha256"],
            "evidence": self.evidence_summary((market, mood)),
        }
        evidence = self.self_check_evidence(
            tools=tools,
            proof=proof,
            deny=deny,
            invoked_tools=["get_market", "get_sentiment", "get_positions"],
        )
        return evidence.model_copy(update={"invoked": list(evidence.invoked) + list(sizing["invoked"])})
