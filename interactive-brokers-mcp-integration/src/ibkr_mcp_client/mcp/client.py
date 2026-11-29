"""Allowlist-enforcing MCP client with schema-drift protection, provenance, and prompt-injection checks."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from ibkr_mcp_client.audit import AuditRecorder, redact_secrets
from ibkr_mcp_client.config import AppConfig, ToolAllowlistRule
from ibkr_mcp_client.mcp.protocol import JSONRPCRequest, MCPToolDescriptor, MCP_PROTOCOL_VERSION
from ibkr_mcp_client.mcp.transport import MCPTransport
from ibkr_mcp_client.models import (
    ProvenanceCitation,
    canonical_sha256,
    format_utc_timestamp,
    parse_utc_timestamp,
)
from ibkr_mcp_client.security.auth import AuthSession, UserMediatedAuthorizer
from ibkr_mcp_client.security.sanitizer import ToolOutputSanitizer


class MCPClientError(RuntimeError):
    """Base error for MCP client contract, safety, or protocol failures."""


class ToolNotAllowedError(MCPClientError):
    """Raised when an unknown or non-allowlisted tool is requested."""


class SchemaValidationError(MCPClientError):
    """Raised when server tool schemas drift or tool responses violate expected contracts."""


class MaliciousToolOutputError(MCPClientError):
    """Raised when a strict tool call returns injected control instructions."""


@dataclass(frozen=True)
class ValidatedToolResult:
    tool_name: str
    payload: Dict[str, Any]
    citation: ProvenanceCitation


class MCPClient:
    """Client-side MCP wrapper enforcing explicit allowlists, schema contracts, auth, and provenance."""

    def __init__(
        self,
        config: AppConfig,
        transport: MCPTransport,
        authorizer: UserMediatedAuthorizer,
        audit: AuditRecorder,
        sanitizer: Optional[ToolOutputSanitizer] = None,
        clock: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self._config = config
        self._transport = transport
        self._authorizer = authorizer
        self._audit = audit
        self._sanitizer = sanitizer or ToolOutputSanitizer()
        if clock is not None:
            self._clock = clock
        elif config.clock_override_utc:
            fixed_dt = parse_utc_timestamp(config.clock_override_utc)
            self._clock = lambda: fixed_dt
        else:
            self._clock = lambda: datetime.now(timezone.utc)
        self._request_seq = 0
        self._verified_tools: Dict[str, MCPToolDescriptor] = {}
        self._initialized = False

    def _next_id(self) -> str:
        self._request_seq += 1
        return f"{self._audit.correlation_id}-req-{self._request_seq:04d}"

    def _now_utc(self) -> datetime:
        return self._clock().astimezone(timezone.utc)

    def initialize(self, session: Optional[AuthSession]) -> Dict[str, Any]:
        """Validate read-only authorisation and run MCP initialize handshake."""
        self._authorizer.validate(session, now_utc=self._now_utc())
        req = JSONRPCRequest(
            id=self._next_id(),
            method="initialize",
            params={
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "clientInfo": {
                    "name": "interactive-brokers-mcp-integration-client",
                    "version": "0.1.0",
                },
                "capabilities": {},
            },
        )
        resp = self._transport.send(req, session)
        if resp.error is not None or resp.result is None:
            msg = redact_secrets(str(resp.error))
            self._audit.record("mcp.initialize", "failed", {"error": msg})
            raise MCPClientError(f"MCP initialize failed: {msg}")
        self._initialized = True
        self._audit.record(
            "mcp.initialize",
            "ok",
            {
                "server_mode": self._transport.server_mode,
                "server_info": resp.result.get("serverInfo", {}),
            },
            timestamp_utc=format_utc_timestamp(self._now_utc()),
        )
        return resp.result

    def discover_and_verify_tools(self, session: Optional[AuthSession]) -> Tuple[MCPToolDescriptor, ...]:
        """List server tools, filter strictly to the configured allowlist, and reject schema drift."""
        self._authorizer.validate(session, now_utc=self._now_utc())
        if not self._initialized:
            self.initialize(session)

        req = JSONRPCRequest(id=self._next_id(), method="tools/list", params={})
        resp = self._transport.send(req, session)
        if resp.error is not None or resp.result is None:
            msg = redact_secrets(str(resp.error))
            self._audit.record("mcp.tools_list", "failed", {"error": msg})
            raise MCPClientError(f"MCP tools/list failed: {msg}")

        raw_tools = resp.result.get("tools")
        if not isinstance(raw_tools, list):
            raise SchemaValidationError("MCP tools/list response missing 'tools' list.")

        advertised_by_name: Dict[str, MCPToolDescriptor] = {}
        rejected_unlisted: List[str] = []

        for raw in raw_tools:
            descriptor = MCPToolDescriptor.from_wire(raw)
            # Screen tool descriptions for prompt injection (tool-poisoning attack defense).
            desc_check = self._sanitizer.inspect_text(descriptor.description)
            if not desc_check.safe:
                self._audit.record(
                    "security.tool_description_poisoning",
                    "blocked",
                    {
                        "tool_name": descriptor.name,
                        "matched_rules": list(desc_check.matched_rules),
                    },
                    timestamp_utc=format_utc_timestamp(self._now_utc()),
                )
                raise SchemaValidationError(
                    f"Tool '{descriptor.name}' rejected: suspicious instructions in tool description ({desc_check.matched_rules})."
                )

            if descriptor.name not in self._config.allowlisted_tools:
                rejected_unlisted.append(descriptor.name)
                continue

            rule = self._config.allowlisted_tools[descriptor.name]
            self._verify_tool_contract(descriptor, rule)
            advertised_by_name[descriptor.name] = descriptor

        missing = sorted(set(self._config.allowlisted_tools).difference(advertised_by_name))
        if missing:
            self._audit.record(
                "mcp.tools_list",
                "failed",
                {"missing_allowlisted_tools": missing},
                timestamp_utc=format_utc_timestamp(self._now_utc()),
            )
            raise SchemaValidationError(
                f"Server did not advertise required allowlisted tools: {missing}."
            )

        self._verified_tools = advertised_by_name
        self._audit.record(
            "mcp.tools_list",
            "ok",
            {
                "verified_tools": sorted(advertised_by_name.keys()),
                "ignored_unallowlisted_tools": sorted(rejected_unlisted),
            },
            timestamp_utc=format_utc_timestamp(self._now_utc()),
        )
        return tuple(advertised_by_name[name] for name in sorted(advertised_by_name))

    def _verify_tool_contract(self, descriptor: MCPToolDescriptor, rule: ToolAllowlistRule) -> None:
        if not descriptor.read_only:
            raise SchemaValidationError(
                f"Tool '{descriptor.name}' is not marked readOnlyHint=true; refusing write-capable tool."
            )
        if descriptor.schema_version != rule.schema_version:
            raise SchemaValidationError(
                f"Schema version drift for '{descriptor.name}': expected {rule.schema_version}, got {descriptor.schema_version}."
            )

        schema_required = set(descriptor.input_schema.get("required", ()))
        if schema_required != set(rule.required_arguments):
            raise SchemaValidationError(
                f"Input schema required arguments drifted for '{descriptor.name}': "
                f"expected {sorted(rule.required_arguments)}, got {sorted(schema_required)}."
            )

        schema_props = set((descriptor.input_schema.get("properties") or {}).keys())
        if not schema_props.issubset(set(rule.allowed_arguments)):
            extra = sorted(schema_props.difference(rule.allowed_arguments))
            raise SchemaValidationError(
                f"Input schema introduced unexpected parameters for '{descriptor.name}': {extra}."
            )

        if descriptor.output_required_fields:
            missing_out = set(rule.required_response_fields).difference(descriptor.output_required_fields)
            if missing_out:
                raise SchemaValidationError(
                    f"Output schema for '{descriptor.name}' dropped required fields: {sorted(missing_out)}."
                )

    def call_tool(
        self,
        tool_name: str,
        arguments: Mapping[str, Any],
        session: Optional[AuthSession],
        subject: str = "",
        strict_text_screen: bool = True,
    ) -> ValidatedToolResult:
        """Invoke an allowlisted read-only tool with argument, schema, auth, and provenance validation."""
        now_utc = self._now_utc()
        self._authorizer.validate(session, now_utc=now_utc)

        if tool_name not in self._config.allowlisted_tools:
            self._audit.record(
                "mcp.tools_call",
                "denied_not_allowlisted",
                {"tool_name": tool_name},
                timestamp_utc=format_utc_timestamp(now_utc),
            )
            raise ToolNotAllowedError(
                f"Tool '{tool_name}' is not in the explicit read-only allowlist and cannot be called."
            )

        if tool_name not in self._verified_tools:
            self.discover_and_verify_tools(session)

        rule = self._config.allowlisted_tools[tool_name]
        arg_keys = set(arguments.keys())
        missing_args = sorted(set(rule.required_arguments).difference(arg_keys))
        if missing_args:
            raise SchemaValidationError(
                f"Tool '{tool_name}' missing required arguments: {missing_args}."
            )
        extra_args = sorted(arg_keys.difference(rule.allowed_arguments))
        if extra_args:
            raise SchemaValidationError(
                f"Tool '{tool_name}' received disallowed arguments: {extra_args}."
            )

        req_id = self._next_id()
        req = JSONRPCRequest(
            id=req_id,
            method="tools/call",
            params={"name": tool_name, "arguments": dict(arguments)},
        )
        resp = self._transport.send(req, session)
        if resp.error is not None or resp.result is None:
            msg = redact_secrets(str(resp.error))
            self._audit.record(
                "mcp.tools_call",
                "failed",
                {"tool_name": tool_name, "error": msg},
                timestamp_utc=format_utc_timestamp(now_utc),
            )
            raise MCPClientError(f"Tool '{tool_name}' failed: {msg}")

        if resp.result.get("isError"):
            raise MCPClientError(f"Tool '{tool_name}' returned isError=true.")

        payload = self._extract_structured_payload(tool_name, resp.result)
        missing_fields = [f for f in rule.required_response_fields if f not in payload]
        if missing_fields:
            self._audit.record(
                "mcp.tools_call",
                "schema_violation",
                {"tool_name": tool_name, "missing_fields": missing_fields},
                timestamp_utc=format_utc_timestamp(now_utc),
            )
            raise SchemaValidationError(
                f"Tool '{tool_name}' response missing required fields: {missing_fields}."
            )

        source_as_of = str(payload["as_of_utc"])
        parse_utc_timestamp(source_as_of)

        if strict_text_screen:
            findings = self._sanitizer.inspect_payload(payload)
            if findings:
                paths = [p for p, _ in findings]
                rules = sorted({r for _, res in findings for r in res.matched_rules})
                self._audit.record(
                    "security.prompt_injection_blocked",
                    "blocked",
                    {"tool_name": tool_name, "paths": paths, "matched_rules": rules},
                    timestamp_utc=format_utc_timestamp(now_utc),
                )
                raise MaliciousToolOutputError(
                    f"Tool '{tool_name}' output rejected due to injected instructions at {paths} ({rules})."
                )

        digest = canonical_sha256(payload)
        citation = ProvenanceCitation(
            citation_id=f"cite-{req_id}",
            correlation_id=self._audit.correlation_id,
            config_version=self._config.config_version,
            tool_name=tool_name,
            schema_version=rule.schema_version,
            server_mode=self._transport.server_mode,
            fetched_at_utc=format_utc_timestamp(now_utc),
            source_as_of_utc=source_as_of,
            payload_sha256=digest,
            subject=subject or tool_name,
        )
        self._audit.record(
            "mcp.tools_call",
            "ok",
            {
                "tool_name": tool_name,
                "citation_id": citation.citation_id,
                "source_as_of_utc": source_as_of,
                "payload_sha256": digest,
            },
            timestamp_utc=format_utc_timestamp(now_utc),
        )
        return ValidatedToolResult(tool_name=tool_name, payload=payload, citation=citation)

    @staticmethod
    def _extract_structured_payload(tool_name: str, result: Mapping[str, Any]) -> Dict[str, Any]:
        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            return dict(structured)
        content = result.get("content")
        if isinstance(content, list) and content:
            first = content[0]
            if isinstance(first, dict) and first.get("type") == "text" and isinstance(first.get("text"), str):
                try:
                    parsed = json.loads(first["text"])
                    if isinstance(parsed, dict):
                        return parsed
                except json.JSONDecodeError as exc:
                    raise SchemaValidationError(
                        f"Tool '{tool_name}' text payload is not valid JSON object."
                    ) from exc
        raise SchemaValidationError(
            f"Tool '{tool_name}' returned neither structuredContent nor JSON text object."
        )
