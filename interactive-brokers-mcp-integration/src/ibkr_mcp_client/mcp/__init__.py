"""MCP JSON-RPC protocol types, transports, and allowlist-enforcing client."""

from __future__ import annotations

from ibkr_mcp_client.mcp.client import (
    MCPClient,
    MCPClientError,
    SchemaValidationError,
    ToolNotAllowedError,
    ValidatedToolResult,
)
from ibkr_mcp_client.mcp.protocol import (
    JSONRPCRequest,
    JSONRPCResponse,
    MCPToolDescriptor,
)
from ibkr_mcp_client.mcp.transport import (
    FakeIBKRMCPTransport,
    MCPTransport,
    OfficialIBKRMCPTransport,
    TransportSecurityError,
)

__all__ = [
    "JSONRPCRequest",
    "JSONRPCResponse",
    "MCPToolDescriptor",
    "MCPTransport",
    "FakeIBKRMCPTransport",
    "OfficialIBKRMCPTransport",
    "TransportSecurityError",
    "MCPClient",
    "MCPClientError",
    "ToolNotAllowedError",
    "SchemaValidationError",
    "ValidatedToolResult",
]
