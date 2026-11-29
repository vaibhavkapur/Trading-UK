"""JSON-RPC 2.0 / Model Context Protocol message structures and schema validation helpers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Tuple

MCP_PROTOCOL_VERSION = "2025-03-26"


@dataclass(frozen=True)
class JSONRPCRequest:
    id: str
    method: str
    params: Dict[str, Any]
    jsonrpc: str = "2.0"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "jsonrpc": self.jsonrpc,
            "id": self.id,
            "method": self.method,
            "params": self.params,
        }


@dataclass(frozen=True)
class JSONRPCResponse:
    id: str
    result: Optional[Dict[str, Any]] = None
    error: Optional[Dict[str, Any]] = None
    jsonrpc: str = "2.0"

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> "JSONRPCResponse":
        if raw.get("jsonrpc") != "2.0":
            raise ValueError(f"Unsupported jsonrpc version: {raw.get('jsonrpc')!r}")
        if "id" not in raw:
            raise ValueError("JSON-RPC response missing 'id'.")
        return cls(
            id=str(raw["id"]),
            result=raw.get("result"),
            error=raw.get("error"),
        )


@dataclass(frozen=True)
class MCPToolDescriptor:
    name: str
    description: str
    schema_version: str
    read_only: bool
    input_schema: Mapping[str, Any]
    output_required_fields: Tuple[str, ...]

    @classmethod
    def from_wire(cls, raw: Mapping[str, Any]) -> "MCPToolDescriptor":
        annotations = raw.get("annotations", {}) or {}
        input_schema = raw.get("inputSchema", {}) or {}
        output_schema = raw.get("outputSchema", {}) or {}
        return cls(
            name=str(raw["name"]),
            description=str(raw.get("description", "")),
            schema_version=str(raw.get("schemaVersion", annotations.get("schemaVersion", "unknown"))),
            read_only=bool(annotations.get("readOnlyHint", False)),
            input_schema=input_schema,
            output_required_fields=tuple(output_schema.get("required", ())),
        )
