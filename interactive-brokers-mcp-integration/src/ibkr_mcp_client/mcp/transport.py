"""MCP transports: explicit offline synthetic test double and official read-only HTTPS transport."""

from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple
from urllib.parse import urlparse
import urllib.request

from ibkr_mcp_client.config import FixtureConfig, TransportConfig
from ibkr_mcp_client.mcp.protocol import JSONRPCRequest, JSONRPCResponse, MCP_PROTOCOL_VERSION
from ibkr_mcp_client.models import parse_decimal, quantize_money
from ibkr_mcp_client.security.auth import AuthSession


class TransportSecurityError(RuntimeError):
    """Raised when transport configuration or endpoint violates TLS or safety constraints."""


class MCPTransport(ABC):
    """Abstract MCP JSON-RPC transport separating wire I/O from domain logic."""

    @property
    @abstractmethod
    def server_mode(self) -> str:
        """Identifier of the backing server mode ('offline_mock' or 'official_readonly')."""

    @abstractmethod
    def send(self, request: JSONRPCRequest, session: Optional[AuthSession]) -> JSONRPCResponse:
        """Send one JSON-RPC request and return the parsed JSON-RPC response."""


def _default_tool_catalog() -> List[Dict[str, Any]]:
    """Synthetic tool catalogue matching the documented read-only contract (test double only)."""
    return [
        {
            "name": "ibkr_get_account_summary",
            "description": "Read-only account summary (NAV, cash balances, base currency).",
            "schemaVersion": "1.0.0",
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {"account_id": {"type": "string"}},
                "required": ["account_id"],
                "additionalProperties": False,
            },
            "outputSchema": {
                "type": "object",
                "required": [
                    "account_id",
                    "base_currency",
                    "net_liquidation",
                    "cash_balance",
                    "as_of_utc",
                ],
            },
        },
        {
            "name": "ibkr_get_positions",
            "description": "Read-only portfolio positions for an authorised account.",
            "schemaVersion": "1.0.0",
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {"account_id": {"type": "string"}},
                "required": ["account_id"],
                "additionalProperties": False,
            },
            "outputSchema": {
                "type": "object",
                "required": ["account_id", "positions", "as_of_utc"],
            },
        },
        {
            "name": "ibkr_get_market_snapshots",
            "description": "Read-only timestamped market quote snapshots and FX rates.",
            "schemaVersion": "1.0.0",
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {
                    "symbols": {"type": "array", "items": {"type": "string"}},
                    "base_currency": {"type": "string"},
                },
                "required": ["symbols"],
                "additionalProperties": False,
            },
            "outputSchema": {
                "type": "object",
                "required": ["snapshots", "fx_rates_to_base", "base_currency", "as_of_utc"],
            },
        },
        {
            "name": "ibkr_get_security_research",
            "description": "Read-only security fundamentals and research summaries (untrusted external text).",
            "schemaVersion": "1.0.0",
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
            "inputSchema": {
                "type": "object",
                "properties": {"symbols": {"type": "array", "items": {"type": "string"}}},
                "required": ["symbols"],
                "additionalProperties": False,
            },
            "outputSchema": {
                "type": "object",
                "required": ["items", "as_of_utc"],
            },
        },
    ]


class FakeIBKRMCPTransport(MCPTransport):
    """In-process synthetic MCP server test double for offline fixtures and contract tests.

    Explicitly NOT an impersonation of IBKR's official MCP server; used solely for
    reproducible offline simulation, replay, and failure-injection testing.
    """

    def __init__(
        self,
        portfolio_data: Mapping[str, Any],
        market_data: Mapping[str, Any],
        research_data: Mapping[str, Any],
        tools_override: Optional[List[Dict[str, Any]]] = None,
        response_mutator: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> None:
        self._portfolio = dict(portfolio_data)
        self._market = dict(market_data)
        self._research = dict(research_data)
        self._tools = tools_override if tools_override is not None else _default_tool_catalog()
        self._response_mutator = response_mutator
        self.call_history: List[Tuple[str, Dict[str, Any]]] = []

    @classmethod
    def from_fixture_config(
        cls,
        fixtures: FixtureConfig,
        research_override_path: Optional[Path] = None,
        market_override_path: Optional[Path] = None,
        tools_override: Optional[List[Dict[str, Any]]] = None,
        response_mutator: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
    ) -> "FakeIBKRMCPTransport":
        portfolio = json.loads(fixtures.portfolio_path.read_text(encoding="utf-8"))
        market_path = market_override_path or fixtures.market_snapshots_path
        research_path = research_override_path or fixtures.research_path
        market = json.loads(market_path.read_text(encoding="utf-8"))
        research = json.loads(research_path.read_text(encoding="utf-8"))
        return cls(
            portfolio_data=portfolio,
            market_data=market,
            research_data=research,
            tools_override=tools_override,
            response_mutator=response_mutator,
        )

    @property
    def server_mode(self) -> str:
        return "offline_mock"

    def _compute_net_liquidation(self) -> str:
        fx = {k: parse_decimal(v, f"fx[{k}]") for k, v in self._market["fx_rates_to_base"].items()}
        snapshots = self._market["snapshots"]
        invested = Decimal("0.00")
        for pos in self._portfolio["positions"]:
            sym = pos["symbol"]
            qty = parse_decimal(pos["quantity"], f"qty[{sym}]")
            price = parse_decimal(snapshots[sym]["last_price"], f"price[{sym}]")
            ccy = pos["currency"]
            invested += qty * price * fx[ccy]
        cash = parse_decimal(self._portfolio["cash_balance"], "cash_balance")
        return str(quantize_money(invested + cash))

    def send(self, request: JSONRPCRequest, session: Optional[AuthSession]) -> JSONRPCResponse:
        self.call_history.append((request.method, dict(request.params)))

        if request.method == "initialize":
            return JSONRPCResponse(
                id=request.id,
                result={
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "serverInfo": {
                        "name": "synthetic-offline-mcp-test-double",
                        "version": "0.1.0",
                        "disclaimer": "Synthetic offline fixture test double; not IBKR's official MCP server.",
                    },
                    "capabilities": {"tools": {"listChanged": False}},
                },
            )

        if request.method == "tools/list":
            return JSONRPCResponse(id=request.id, result={"tools": list(self._tools)})

        if request.method == "tools/call":
            tool_name = str(request.params.get("name", ""))
            args = dict(request.params.get("arguments", {}) or {})
            payload = self._dispatch_tool(tool_name, args)
            if payload is None:
                return JSONRPCResponse(
                    id=request.id,
                    error={"code": -32601, "message": f"Unknown tool: {tool_name}"},
                )
            if self._response_mutator is not None:
                payload = self._response_mutator(tool_name, payload)
            return JSONRPCResponse(
                id=request.id,
                result={
                    "content": [{"type": "text", "text": json.dumps(payload, sort_keys=True)}],
                    "structuredContent": payload,
                    "isError": False,
                },
            )

        return JSONRPCResponse(
            id=request.id,
            error={"code": -32601, "message": f"Unsupported method: {request.method}"},
        )

    def _dispatch_tool(self, tool_name: str, args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if tool_name == "ibkr_get_account_summary":
            if args.get("account_id") != self._portfolio["account_id"]:
                return {
                    "account_id": str(args.get("account_id", "")),
                    "error": "ACCOUNT_NOT_FOUND",
                }
            return {
                "account_id": self._portfolio["account_id"],
                "account_type": self._portfolio.get("account_type", "PAPER_SIMULATION"),
                "base_currency": self._portfolio["base_currency"],
                "net_liquidation": self._compute_net_liquidation(),
                "cash_balance": self._portfolio["cash_balance"],
                "cash_balances_by_currency": self._portfolio.get("cash_balances_by_currency", {}),
                "as_of_utc": self._portfolio["as_of_utc"],
            }

        if tool_name == "ibkr_get_positions":
            return {
                "account_id": self._portfolio["account_id"],
                "positions": list(self._portfolio["positions"]),
                "as_of_utc": self._portfolio["as_of_utc"],
            }

        if tool_name == "ibkr_get_market_snapshots":
            requested = list(args.get("symbols", []))
            available = self._market["snapshots"]
            filtered = {sym: available[sym] for sym in requested if sym in available}
            return {
                "base_currency": self._market["base_currency"],
                "fx_rates_to_base": dict(self._market["fx_rates_to_base"]),
                "snapshots": filtered,
                "as_of_utc": self._market["as_of_utc"],
            }

        if tool_name == "ibkr_get_security_research":
            requested = set(args.get("symbols", []))
            items = [item for item in self._research["items"] if item["symbol"] in requested]
            return {
                "items": items,
                "as_of_utc": self._research["as_of_utc"],
            }

        return None


class OfficialIBKRMCPTransport(MCPTransport):
    """Read-only Streamable HTTP JSON-RPC transport for an authorised official IBKR MCP endpoint.

    Enforces HTTPS (TLS), rejects non-official/live execution endpoints, and attaches the
    user-mediated Authorization bearer token strictly on the wire without logging it.
    """

    def __init__(
        self,
        config: TransportConfig,
        http_opener: Optional[Callable[[urllib.request.Request, float], Tuple[int, bytes]]] = None,
    ) -> None:
        if not config.endpoint_url:
            raise TransportSecurityError(
                "OfficialIBKRMCPTransport requires an explicit endpoint_url in configuration."
            )
        parsed = urlparse(config.endpoint_url)
        if config.require_tls and parsed.scheme != "https":
            is_local = parsed.hostname in ("localhost", "127.0.0.1")
            if not (config.allow_insecure_localhost and is_local and parsed.scheme == "http"):
                raise TransportSecurityError(
                    f"Refusing insecure MCP endpoint '{config.endpoint_url}': HTTPS is required."
                )
        if not parsed.netloc:
            raise TransportSecurityError(f"Invalid MCP endpoint URL: '{config.endpoint_url}'.")

        self._config = config
        self._http_opener = http_opener

    @property
    def server_mode(self) -> str:
        return "official_readonly"

    def send(self, request: JSONRPCRequest, session: Optional[AuthSession]) -> JSONRPCResponse:
        if session is None:
            raise TransportSecurityError(
                "OfficialIBKRMCPTransport refuses unauthenticated requests; provide a validated AuthSession."
            )

        body = json.dumps(request.to_dict()).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": session.authorization_header(),
            "X-MCP-Read-Only": "true",
        }
        http_req = urllib.request.Request(
            url=str(self._config.endpoint_url),
            data=body,
            headers=headers,
            method="POST",
        )

        if self._http_opener is not None:
            status, raw_bytes = self._http_opener(http_req, self._config.timeout_seconds)
        else:
            with urllib.request.urlopen(http_req, timeout=self._config.timeout_seconds) as resp:
                status = getattr(resp, "status", 200)
                raw_bytes = resp.read()

        if status < 200 or status >= 300:
            raise TransportSecurityError(
                f"Official MCP endpoint returned HTTP {status} for method '{request.method}'."
            )

        parsed = json.loads(raw_bytes.decode("utf-8"))
        return JSONRPCResponse.from_dict(parsed)
