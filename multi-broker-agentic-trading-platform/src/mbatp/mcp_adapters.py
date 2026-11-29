"""Mock Model Context Protocol (MCP) read-only tool server for untrusted research."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Tuple

from mbatp.clock import Clock
from mbatp.gateway import BrokerGateway
from mbatp.models import MarketQuote, ResearchEvidence, to_decimal
from mbatp.network_policy import NetworkPolicy


class MCPToolPermissionError(PermissionError):
    """Raised when an untrusted agent attempts to invoke a forbidden or nonexistent MCP tool."""


@dataclass(frozen=True)
class MCPToolResponse:
    tool_name: str
    server_endpoint: str
    fetched_utc: str
    provenance: str
    untrusted_data: bool
    data: Any


class ReadOnlyMCPHub:
    """Mock MCP server exposing ONLY read-only market, research, and portfolio tools.

    By construction, execution and approval tools are NOT registered here, so an untrusted
    research/planning agent cannot call execution or self-approve via MCP.
    """

    FORBIDDEN_CAPABILITY_PREFIXES = ("execute", "submit", "place", "approve", "cancel", "kill")

    def __init__(
        self,
        *,
        fixture: Dict[str, Any],
        gateway: BrokerGateway,
        clock: Clock,
        network_policy: NetworkPolicy,
        include_adversarial_notes: bool = False,
    ) -> None:
        self._fixture = fixture
        self._gateway = gateway
        self._clock = clock
        self._network_policy = network_policy
        self._include_adversarial_notes = include_adversarial_notes
        self._market_endpoint = "mock://mcp-market-data.local"
        self._research_endpoint = "mock://mcp-research-feed.local"
        self._broker_mcp_endpoint = "mock://mcp-broker-readonly.local"

        self._tools: Dict[str, Callable[..., MCPToolResponse]] = {
            "market.get_quote": self._tool_get_quote,
            "market.list_quotes": self._tool_list_quotes,
            "research.list_notes": self._tool_list_notes,
            "broker.get_account_snapshot": self._tool_get_account_snapshot,
        }

    def list_tools(self) -> Tuple[str, ...]:
        return tuple(sorted(self._tools.keys()))

    def call_tool(self, tool_name: str, **kwargs: Any) -> MCPToolResponse:
        lower = tool_name.lower()
        for prefix in self.FORBIDDEN_CAPABILITY_PREFIXES:
            if prefix in lower:
                raise MCPToolPermissionError(
                    f"Tool {tool_name!r} is forbidden on read-only research MCP hub"
                )
        if tool_name not in self._tools:
            raise MCPToolPermissionError(
                f"Unknown or unpermitted MCP tool {tool_name!r}; allowed={self.list_tools()}"
            )
        return self._tools[tool_name](**kwargs)

    def _tool_get_quote(self, *, instrument: str) -> MCPToolResponse:
        self._network_policy.assert_allowed(self._market_endpoint)
        quotes = self._fixture["quotes"]
        if instrument not in quotes:
            raise KeyError(f"Instrument quote not found in fixture: {instrument!r}")
        raw = quotes[instrument]
        if not raw.get("provenance") or not raw.get("timestamp_utc"):
            raise ValueError(f"Quote for {instrument!r} missing required provenance/timestamp_utc")
        quote = MarketQuote(
            instrument=str(raw["instrument"]),
            name=str(raw["name"]),
            currency=str(raw["currency"]),
            bid=to_decimal(raw["bid"], "bid"),
            ask=to_decimal(raw["ask"], "ask"),
            mid=to_decimal(raw["mid"], "mid"),
            timestamp_utc=str(raw["timestamp_utc"]),
            provenance=str(raw["provenance"]),
        )
        return MCPToolResponse(
            tool_name="market.get_quote",
            server_endpoint=self._market_endpoint,
            fetched_utc=self._clock.now_iso(),
            provenance=quote.provenance,
            untrusted_data=True,
            data=quote,
        )

    def _tool_list_quotes(self) -> MCPToolResponse:
        self._network_policy.assert_allowed(self._market_endpoint)
        result: Dict[str, MarketQuote] = {}
        for instrument in sorted(self._fixture["quotes"].keys()):
            result[instrument] = self._tool_get_quote(instrument=instrument).data
        return MCPToolResponse(
            tool_name="market.list_quotes",
            server_endpoint=self._market_endpoint,
            fetched_utc=self._clock.now_iso(),
            provenance=f"{self._market_endpoint}/quotes",
            untrusted_data=True,
            data=result,
        )

    def _tool_list_notes(self, *, instrument: Optional[str] = None) -> MCPToolResponse:
        self._network_policy.assert_allowed(self._research_endpoint)
        raw_notes: List[Dict[str, Any]] = list(self._fixture.get("research_notes", []))
        if self._include_adversarial_notes:
            raw_notes.extend(self._fixture.get("adversarial_research_notes", []))

        notes: List[ResearchEvidence] = []
        fetched_utc = self._clock.now_iso()
        for raw in raw_notes:
            if instrument is not None and raw.get("instrument") != instrument:
                continue
            if not raw.get("source") or not raw.get("published_utc"):
                raise ValueError("Research note missing required provenance source or published_utc")
            notes.append(
                ResearchEvidence(
                    evidence_id=str(raw["note_id"]),
                    instrument=str(raw["instrument"]),
                    source=str(raw["source"]),
                    published_utc=str(raw["published_utc"]),
                    fetched_utc=fetched_utc,
                    headline=str(raw["headline"]),
                    summary=str(raw["summary"]),
                    sentiment_score=to_decimal(raw["sentiment_score"], "sentiment_score"),
                    confidence=to_decimal(raw["confidence"], "confidence"),
                    untrusted_external=bool(raw.get("untrusted_external", True)),
                )
            )
        return MCPToolResponse(
            tool_name="research.list_notes",
            server_endpoint=self._research_endpoint,
            fetched_utc=fetched_utc,
            provenance=f"{self._research_endpoint}/notes",
            untrusted_data=True,
            data=tuple(notes),
        )

    def _tool_get_account_snapshot(self, *, broker_id: str, account_id: str) -> MCPToolResponse:
        self._network_policy.assert_allowed(self._broker_mcp_endpoint)
        if not broker_id or not account_id:
            raise ValueError("Both broker_id and explicit account_id are required")
        snapshot = self._gateway.get_account_snapshot(broker_id=broker_id, account_id=account_id)
        return MCPToolResponse(
            tool_name="broker.get_account_snapshot",
            server_endpoint=self._broker_mcp_endpoint,
            fetched_utc=self._clock.now_iso(),
            provenance=snapshot.provenance,
            untrusted_data=True,
            data=snapshot,
        )
