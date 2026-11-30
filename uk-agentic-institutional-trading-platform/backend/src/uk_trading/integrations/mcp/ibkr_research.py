"""Project 7 -- ``interactive-brokers-mcp-integration``: fixture-backed IBKR research tools.

The sibling is a *client-side* Python workflow (package ``ibkr_mcp_client``)
for Interactive Brokers' official MCP server. This adapter imports the
installed sibling package and only ever builds its documented offline path:

* ``load_config(configs/default_offline.json)`` (``mode = offline_mock``);
* ``FakeIBKRMCPTransport`` -- an in-process synthetic test double that the
  sibling itself labels ``synthetic-offline-mcp-test-double``; the sibling's
  ``OfficialIBKRMCPTransport`` (HTTPS) is never constructed;
* ``UserMediatedAuthorizer.create_offline_demo_session`` -- a synthetic local
  read-only session; no credential or environment token is read.

**No live IBKR MCP session is involved or assumed.** Every result says so
(``live_mcp_session: False``, ``server_mode: offline_mock``) and repeats it in
its limitations. The rebalance proposal is the sibling's local
``PAPER_PROPOSAL_ONLY`` preview returned as a non-executing dictionary; this
adapter exposes no way to request any other intent mode.

The sibling evaluates everything at its fixture clock
(``clock_override_utc = 2026-11-28T14:30:00Z``) because its freshness policy
compares that clock with the fixture timestamps. The flagship clock is used
only as the evidence ``retrieval_time``.

Fixture coverage (``fixtures/*.json``): paper account ``DU9990001`` (GBP base)
holding AZN.L, SHEL.L, HSBA.L, VWRL.L, MSFT and ASML.AS; market snapshots for
those plus ISF.L (timestamps ``2026-11-28T14:29:05Z``-``14:29:15Z``); research
notes for the six holdings (``14:20:00Z``-``14:24:00Z``). VOD, ULVR and BARC
have no fixture data. LSE prices are in GBP (pounds), not GBX.
"""

from __future__ import annotations

import dataclasses
import json
import os
from contextlib import contextmanager
from datetime import datetime
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Sequence

import ibkr_mcp_client
from ibkr_mcp_client.adapters.portfolio_research import ReadOnlyPortfolioResearchAdapter
from ibkr_mcp_client.audit import AuditRecorder
from ibkr_mcp_client.config import AppConfig, ConfigurationError, load_config
from ibkr_mcp_client.mcp.client import MCPClient, MCPClientError, ToolNotAllowedError
from ibkr_mcp_client.mcp.transport import FakeIBKRMCPTransport
from ibkr_mcp_client.models import (
    MarketSnapshotBundle,
    OrderIntentMode,
    PortfolioAnalyticsReport,
    parse_utc_timestamp,
)
from ibkr_mcp_client.security.auth import AuthorizationError, AuthSession, UserMediatedAuthorizer
from ibkr_mcp_client.workflows.analytics import analyze_portfolio
from ibkr_mcp_client.workflows.rebalance import (
    PolicyViolationError,
    ReconciliationRequiredError,
    generate_paper_rebalance_proposal,
)
from ibkr_mcp_client.workflows.research import run_research_workflow

from uk_trading.config import OFFLINE_SIMULATION
from uk_trading.domain.errors import (
    IntegrationFailure,
    MissingMarketData,
    PolicyDenied,
    ToolDenied,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, file_sha256
from uk_trading.domain.models import AdapterEvidence, ResearchEvidence
from uk_trading.integrations.base import IntegrationAdapter
from uk_trading.integrations.mcp.base import (
    build_research_evidence,
    parse_utc,
    require_clock,
    validate_tool_arguments,
)

_CORRELATION_ID = "corr-ukt-offline-fixture"
_OFFLINE_MODE = "offline_mock"
_CONFIG = ("configs", "default_offline.json")
_NO_LIVE_SESSION = (
    "no live IBKR MCP session is involved: results come from the sibling's in-process synthetic test double "
    "(FakeIBKRMCPTransport, server_mode=offline_mock) over synthetic fixtures"
)


@dataclasses.dataclass
class _Runtime:
    config: AppConfig
    eval_utc: str
    audit: AuditRecorder
    session: AuthSession
    transport: FakeIBKRMCPTransport
    client: MCPClient
    adapter: ReadOnlyPortfolioResearchAdapter


def _plain(value: Any) -> Any:
    """Sibling dataclasses -> JSON-safe structures (exact decimals as strings)."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return format(value, "f")
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: _plain(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, Mapping):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    raise IntegrationFailure(f"sibling returned an unsupported value type: {type(value).__name__}")


class IBKRResearchTools(IntegrationAdapter):
    project_number = 7
    project_dir = "interactive-brokers-mcp-integration"
    capability = "IBKRResearchTools"
    responsibility = "IBKR-oriented research and portfolio tools"
    required_proof = "fixture-backed evidence and a paper (non-executing) proposal; not an assumed live MCP session"
    operations = ["list_tools", "call", "portfolio_analytics", "security_research", "paper_rebalance_proposal"]
    limitations = [
        _NO_LIVE_SESSION,
        "the sibling can only run from its own fixture files: account DU9990001 (GBP base) with AZN.L, SHEL.L, "
        "HSBA.L, VWRL.L, MSFT, ASML.AS; market snapshots also cover ISF.L; no VOD, ULVR or BARC data",
        "analytics and the paper proposal are evaluated at the sibling fixture clock (clock_override_utc), "
        "which is returned as fixture_clock; they are not re-priced to flagship quotes",
        "LSE prices in the fixtures are GBP (pounds) per share, not GBX",
        "the rebalance proposal is a local PAPER_PROPOSAL_ONLY preview pending human review; it is never "
        "transmitted anywhere and is not a flagship order proposal",
        "sibling-native symbols are required: instrument.venue_ids['IBKR'] (e.g. AZN.L)",
    ]

    # -- sibling runtime ----------------------------------------------------

    def _runtime(self) -> _Runtime:
        package_dir = Path(ibkr_mcp_client.__file__).resolve().parent
        expected = self.project_path / "src" / "ibkr_mcp_client"
        if not expected.is_dir() or not os.path.samefile(package_dir, expected):
            raise IntegrationFailure(
                "the installed ibkr_mcp_client package is not the configured sibling checkout; run `make setup`",
                details={"installed": str(package_dir)},
            )
        try:
            config = load_config(self.fixture_path(*_CONFIG))
        except (ConfigurationError, KeyError, ValueError) as exc:
            raise IntegrationFailure(f"sibling offline config could not be loaded: {exc}") from exc
        if config.mode != _OFFLINE_MODE or config.fixtures is None or not config.clock_override_utc:
            raise IntegrationFailure(
                "sibling default config is not the offline fixture configuration; refusing to continue",
                details={"mode": config.mode},
            )
        if config.transport.endpoint_url is not None:
            raise IntegrationFailure("sibling offline config unexpectedly names a network endpoint")
        eval_dt = parse_utc_timestamp(config.clock_override_utc)
        audit = AuditRecorder(config_version=config.config_version, correlation_id=_CORRELATION_ID)
        authorizer = UserMediatedAuthorizer(config.auth, clock=lambda: eval_dt)
        session = authorizer.create_offline_demo_session(principal="flagship-offline-fixture", now_utc=eval_dt)
        transport = FakeIBKRMCPTransport.from_fixture_config(config.fixtures)
        client = MCPClient(config, transport, authorizer, audit, clock=lambda: eval_dt)
        if transport.server_mode != _OFFLINE_MODE:
            raise IntegrationFailure("sibling transport is not the offline test double")
        return _Runtime(
            config=config,
            eval_utc=config.clock_override_utc,
            audit=audit,
            session=session,
            transport=transport,
            client=client,
            adapter=ReadOnlyPortfolioResearchAdapter(client, audit),
        )

    @contextmanager
    def _sibling(self, operation: str) -> Iterator[None]:
        """Translate sibling exceptions onto flagship errors (never swallowed)."""
        try:
            yield
        except ToolNotAllowedError as exc:
            raise ToolDenied(str(exc), details={"operation": operation}) from exc
        except PolicyViolationError as exc:
            raise PolicyDenied(str(exc), details={"operation": operation}) from exc
        except (
            MCPClientError,
            AuthorizationError,
            ReconciliationRequiredError,
            ConfigurationError,
            KeyError,
            ValueError,
        ) as exc:
            raise IntegrationFailure(
                f"sibling {operation} failed: {type(exc).__name__}: {exc}", details={"operation": operation}
            ) from exc

    def _fixture_manifest(self, config: AppConfig) -> dict[str, Any]:
        if config.fixtures is None:
            raise IntegrationFailure("sibling config has no fixture section")
        paths = [
            self.fixture_path(*_CONFIG),
            config.fixtures.portfolio_path,
            config.fixtures.market_snapshots_path,
            config.fixtures.research_path,
        ]
        files = {}
        for path in paths:
            resolved = Path(path).resolve()
            files[f"{resolved.parent.name}/{resolved.name}"] = file_sha256(resolved)
        return {"files": files, "sha256": canonical_hash(files)}

    def _base_result(self, rt: _Runtime, kind: str) -> dict[str, Any]:
        return {
            "kind": kind,
            "mode": OFFLINE_SIMULATION,
            "project": self.project_dir,
            "server_mode": rt.transport.server_mode,
            "live_mcp_session": False,
            "sibling_config_version": rt.config.config_version,
            "fixture_clock": rt.eval_utc,
            "fixture": self._fixture_manifest(rt.config),
        }

    def _account_from_fixture(self, config: AppConfig) -> str:
        if config.fixtures is None:
            raise IntegrationFailure("sibling config has no fixture section")
        try:
            data = json.loads(Path(config.fixtures.portfolio_path).read_text(encoding="utf-8"))
            return str(data["account_id"])
        except (OSError, ValueError, KeyError) as exc:
            raise IntegrationFailure(f"sibling portfolio fixture is unreadable: {exc}") from exc

    def _resolve_account(self, rt: _Runtime, account_id: Optional[str]) -> str:
        known = self._account_from_fixture(rt.config)
        if account_id is None:
            return known
        if account_id != known:
            raise ValidationFailure(
                f"account {account_id!r} is not in the sibling fixtures (only {known!r} exists)",
                details={"known_accounts": [known]},
            )
        return account_id

    def _analyse(self, rt: _Runtime, account_id: str) -> tuple[PortfolioAnalyticsReport, MarketSnapshotBundle]:
        """The sibling's documented demo flow: account -> positions -> snapshots -> analytics."""
        with self._sibling("portfolio analytics"):
            account = rt.adapter.fetch_account_summary(account_id, rt.session)
            positions, citation, positions_as_of = rt.adapter.fetch_positions(account_id, rt.session)
            symbols = sorted({p.symbol for p in positions} | set(rt.config.risk_policy.allowed_rebalance_symbols))
            market = rt.adapter.fetch_market_snapshots(symbols, rt.config.base_currency, rt.session)
            report = analyze_portfolio(
                account=account,
                positions=positions,
                positions_citation=citation,
                positions_as_of_utc=positions_as_of,
                market=market,
                policy=rt.config.risk_policy,
                evaluated_at_utc=rt.eval_utc,
            )
        return report, market

    @staticmethod
    def _tool_calls(rt: _Runtime) -> list[str]:
        return [str(params.get("name")) for method, params in rt.transport.call_history if method == "tools/call"]

    def _assert_read_only_history(self, rt: _Runtime) -> list[str]:
        calls = self._tool_calls(rt)
        stray = sorted(set(calls) - set(rt.config.allowlisted_tools))
        if stray:
            raise IntegrationFailure("sibling transport received a non-allowlisted tool call", details={"tools": stray})
        return calls

    # -- generic tool surface ---------------------------------------------

    def list_tools(self) -> dict[str, Any]:
        """Tools the sibling's offline test double advertises and the sibling's verified allowlist."""
        rt = self._runtime()
        with self._sibling("tool discovery"):
            init = rt.client.initialize(rt.session)
            verified = rt.client.discover_and_verify_tools(rt.session)
        listing = [e for e in rt.audit.events if e.event_type == "mcp.tools_list" and e.outcome == "ok"]
        ignored = sorted(listing[-1].details.get("ignored_unallowlisted_tools", [])) if listing else []
        allowed = sorted(tool.name for tool in verified)
        result = self._base_result(rt, "tool_listing")
        result.update(
            {
                "server_info": _plain(init.get("serverInfo", {})),
                "advertised": sorted(allowed + ignored),
                "allowed": allowed,
                "excluded": ignored,
                "tools": [
                    {"name": t.name, "schema_version": t.schema_version, "read_only": t.read_only} for t in verified
                ],
            }
        )
        return result

    def call(self, tool: str, arguments: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        """Call one of the sibling's allowlisted read-only tools against the offline test double.

        Anything else (for example ``ibkr_place_live_order``) is denied by the
        sibling allowlist before its transport is reached.
        """
        if arguments is not None and not isinstance(arguments, Mapping):
            raise ValidationFailure("tool arguments must be a mapping")
        args = dict(arguments or {})
        rt = self._runtime()
        if tool not in rt.config.allowlisted_tools:
            with self._sibling(f"tool call {tool}"):
                rt.client.call_tool(tool, args, rt.session)
            raise ToolDenied(f"tool {tool!r} is not on the sibling read-only allowlist")
        with self._sibling("tool discovery"):
            verified = {t.name: t for t in rt.client.discover_and_verify_tools(rt.session)}
        validate_tool_arguments(tool, dict(verified[tool].input_schema), args)
        with self._sibling(f"tool call {tool}"):
            outcome = rt.client.call_tool(tool, args, rt.session, subject=f"flagship:{tool}")
        result = self._base_result(rt, "tool_result")
        result.update(
            {
                "tool": tool,
                "arguments": _plain(args),
                "payload": _plain(outcome.payload),
                "citation": outcome.citation.to_dict(),
                "tool_calls": self._assert_read_only_history(rt),
            }
        )
        return result

    # -- typed operations ----------------------------------------------------

    def portfolio_analytics(self, account_id: Optional[str] = None) -> dict[str, Any]:
        """Exact-decimal NAV, weights, HHI and concentration breaches for the fixture account."""
        rt = self._runtime()
        account = self._resolve_account(rt, account_id)
        report, _market = self._analyse(rt, account)
        result = self._base_result(rt, "portfolio_analytics")
        result.update(_plain(report))
        result["tool_calls"] = self._assert_read_only_history(rt)
        result["limitations"] = list(self.limitations)
        result["result_sha256"] = canonical_hash(result)
        return result

    def security_research(self, symbols: Sequence[str], *, as_of: datetime) -> list[ResearchEvidence]:
        """One ``ResearchEvidence`` per requested symbol from the sibling research workflow.

        ``retrieval_time`` is the supplied clock; effective/availability times
        are the fixture note and feed timestamps. A symbol without a fixture
        note raises ``MissingMarketData``.
        """
        clock = require_clock(as_of)
        if isinstance(symbols, str) or not symbols or not all(isinstance(s, str) and s for s in symbols):
            raise ValidationFailure("symbols must be a non-empty sequence of sibling-native symbols (e.g. 'AZN.L')")
        requested = list(dict.fromkeys(symbols))
        rt = self._runtime()
        fixture = self._fixture_manifest(rt.config)
        evidence: list[ResearchEvidence] = []
        for symbol in requested:
            with self._sibling(f"security research {symbol}"):
                report = run_research_workflow(rt.adapter, [symbol], rt.session)
            if report.quarantined_items:
                raise IntegrationFailure(
                    f"sibling quarantined the research note for {symbol} (suspected injected instructions)",
                    details={"symbol": symbol, "rules": sorted(report.quarantined_items[0].matched_rules)},
                )
            if not report.accepted_items:
                raise MissingMarketData(
                    f"the sibling research fixture has no note for {symbol!r}", details={"symbol": symbol}
                )
            item = report.accepted_items[0]
            citation = item.citation
            payload = {
                "mode": OFFLINE_SIMULATION,
                "project": self.project_dir,
                "server_mode": citation.server_mode,
                "live_mcp_session": False,
                "tool": citation.tool_name,
                "schema_version": citation.schema_version,
                "symbol": item.symbol,
                "item": {
                    "sector": item.sector,
                    "region": item.region,
                    "pe_ratio": format(item.pe_ratio, "f"),
                    "dividend_yield_pct": format(item.dividend_yield_pct, "f"),
                    "expense_ratio_pct": format(item.expense_ratio_pct, "f"),
                    "summary": item.summary,
                    "source": item.source,
                    "as_of_utc": item.as_of_utc,
                },
                "sibling_citation": {
                    "source_as_of_utc": citation.source_as_of_utc,
                    "fetched_at_utc": citation.fetched_at_utc,
                    "payload_sha256": citation.payload_sha256,
                    "config_version": citation.config_version,
                },
                "fixture_clock": rt.eval_utc,
                "fixture": fixture,
            }
            claims = [
                f"{item.symbol} ({item.sector}, {item.region}): P/E {format(item.pe_ratio, 'f')}, dividend yield "
                f"{format(item.dividend_yield_pct, 'f')}%, expense ratio {format(item.expense_ratio_pct, 'f')}% "
                f"(source {item.source}, as of {item.as_of_utc})",
                f"untrusted fixture summary text: {item.summary}",
            ]
            evidence.append(
                build_research_evidence(
                    project_number=self.project_number,
                    source_ref=(
                        f"python-import://{self.project_dir}/ibkr_mcp_client.workflows.research.run_research_workflow"
                        f"/{citation.tool_name}?server_mode={citation.server_mode}&symbol={item.symbol}"
                    ),
                    payload=payload,
                    as_of=clock,
                    effective_time=parse_utc(item.as_of_utc, field="research item as_of_utc"),
                    availability_time=parse_utc(citation.source_as_of_utc, field="research feed as_of_utc"),
                    claims=claims,
                    limitations=self.limitations,
                )
            )
        self._assert_read_only_history(rt)
        return evidence

    def paper_rebalance_proposal(self, account_id: Optional[str] = None) -> dict[str, Any]:
        """The sibling's local paper-only rebalance preview as a non-executing dictionary."""
        rt = self._runtime()
        account = self._resolve_account(rt, account_id)
        report, market = self._analyse(rt, account)
        with self._sibling("paper rebalance proposal"):
            research = run_research_workflow(rt.adapter, [h.symbol for h in report.holdings], rt.session)
            proposal = generate_paper_rebalance_proposal(
                report=report,
                market=market,
                config=rt.config,
                audit=rt.audit,
                extra_citations=(research.citation,),
            )
        if proposal.intent_mode != OrderIntentMode.PAPER_PROPOSAL_ONLY or proposal.model_approved:
            raise IntegrationFailure("sibling returned a proposal that is not paper-only pending human review")
        result = self._base_result(rt, "paper_rebalance_proposal")
        result.update(_plain(proposal))
        result.update(
            {
                "executable": False,
                "transmitted_to_broker": False,
                "requires_human_review": True,
                "pre_trade": {
                    "nav_base": format(report.nav_base, "f"),
                    "hhi_nav": format(report.hhi_nav, "f"),
                    "breaches": _plain(report.breaches),
                },
                "tool_calls": self._assert_read_only_history(rt),
                "limitations": list(self.limitations),
            }
        )
        result["result_sha256"] = canonical_hash(result)
        return result

    # -- contract ------------------------------------------------------------

    def self_check(self) -> AdapterEvidence:
        clock = self.settings.scenario_clock
        tools = self.list_tools()
        analytics = self.portfolio_analytics()
        research = self.security_research(["AZN.L", "HSBA.L", "SHEL.L"], as_of=clock)
        proposal = self.paper_rebalance_proposal()
        write_tool = "ibkr_place_live_order"
        try:
            self.call(write_tool, {"symbol": "AZN.L", "qty": "100"})
        except ToolDenied:
            denied = True
        else:  # pragma: no cover - would be a safety defect
            raise IntegrationFailure("sibling allowlist did not deny a live order tool")
        summary = {
            "mode": OFFLINE_SIMULATION,
            "live_mcp_session": False,
            "server_mode": tools["server_mode"],
            "server_info": tools["server_info"],
            "advertised_tools": tools["advertised"],
            "allowed_tools": tools["allowed"],
            "excluded_tools": tools["excluded"],
            "fixture_clock": analytics["fixture_clock"],
            "fixture": analytics["fixture"],
            "analytics": {
                "account_id": analytics["account_id"],
                "base_currency": analytics["base_currency"],
                "nav_base": analytics["nav_base"],
                "hhi_nav": analytics["hhi_nav"],
                "top1_weight": analytics["top1_weight"],
                "breaches": [f"{b['rule_id']}:{b['subject']}" for b in analytics["breaches"]],
                "state_snapshot_hash": analytics["state_snapshot_hash"],
            },
            "research": [
                {
                    "symbol": record.payload["symbol"],
                    "evidence_id": record.evidence_id,
                    "checksum": record.checksum,
                    "pe_ratio": record.payload["item"]["pe_ratio"],
                    "effective_time": record.payload["item"]["as_of_utc"],
                    "point_in_time_valid": record.payload["point_in_time"]["valid_for_supplied_clock"],
                }
                for record in research
            ],
            "paper_proposal": {
                "proposal_id": proposal["proposal_id"],
                "intent_mode": proposal["intent_mode"],
                "approval_status": proposal["approval_status"],
                "model_approved": proposal["model_approved"],
                "executable": proposal["executable"],
                "transmitted_to_broker": proposal["transmitted_to_broker"],
                "policy_passed": proposal["policy_passed"],
                "legs": [f"{leg['side']} {leg['quantity']} {leg['symbol']}" for leg in proposal["legs"]],
                "post_trade_hhi_nav": proposal["post_trade_hhi_nav"],
                "post_trade_breaches": len(proposal["post_trade_breaches"]),
                "result_sha256": proposal["result_sha256"],
            },
            "write_tool_denied": {"tool": write_tool, "denied": denied},
        }
        return self.evidence(
            invoked=[
                "ibkr_mcp_client.config.load_config(configs/default_offline.json)",
                "ibkr_mcp_client.mcp.transport.FakeIBKRMCPTransport.from_fixture_config",
                "ibkr_mcp_client.security.auth.UserMediatedAuthorizer.create_offline_demo_session",
                "ibkr_mcp_client.mcp.client.MCPClient.discover_and_verify_tools",
                "ibkr_mcp_client.mcp.client.MCPClient.call_tool",
                "ibkr_mcp_client.adapters.portfolio_research.ReadOnlyPortfolioResearchAdapter",
                "ibkr_mcp_client.workflows.analytics.analyze_portfolio",
                "ibkr_mcp_client.workflows.research.run_research_workflow",
                "ibkr_mcp_client.workflows.rebalance.generate_paper_rebalance_proposal",
            ],
            summary=summary,
        )
