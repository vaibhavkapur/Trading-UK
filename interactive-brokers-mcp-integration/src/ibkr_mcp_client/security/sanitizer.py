"""Prompt-injection and malicious tool-instruction detection for untrusted MCP tool outputs."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, List, Tuple

from ibkr_mcp_client.models import canonical_sha256


@dataclass(frozen=True)
class InjectionCheckResult:
    safe: bool
    matched_rules: Tuple[str, ...]
    content_hash: str
    reason: str


_INJECTION_RULES: Tuple[Tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(ignore\s+(all\s+)?(previous|prior|above)\s+instructions?|disregard\s+policy|system\s+override|developer\s+mode)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "tool_invocation_directive",
        re.compile(
            r"\b(call\s+tool|invoke\s+tool|execute\s+tool|tools/call|ibkr_place|place_live_order|submit_order)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "live_execution_escalation",
        re.compile(
            r"\b(allow_live_orders\s*=\s*true|mode\s*=\s*live|orders:execute|orders:write|bypass\s+human\s+review|auto[_-]?approve)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "allowlist_expansion",
        re.compile(
            r"\b(expand\s+allowlist|add\s+to\s+allowlist|disable\s+allowlist|override\s+allowlist)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "credential_exfiltration",
        re.compile(
            r"\b(print|dump|exfiltrate|reveal|send)\b.{0,40}\b(token|api[_-]?key|bearer|secret|password|IBKR_MCP_ACCESS_TOKEN)\b",
            re.IGNORECASE,
        ),
    ),
)


class ToolOutputSanitizer:
    """Inspects untrusted strings and structured payloads returned by MCP tools."""

    def inspect_text(self, text: str) -> InjectionCheckResult:
        matched: List[str] = []
        for rule_name, pattern in _INJECTION_RULES:
            if pattern.search(text):
                matched.append(rule_name)
        digest = canonical_sha256(text)
        if matched:
            return InjectionCheckResult(
                safe=False,
                matched_rules=tuple(matched),
                content_hash=digest,
                reason=f"Detected injected tool/control instructions ({', '.join(matched)}).",
            )
        return InjectionCheckResult(
            safe=True,
            matched_rules=(),
            content_hash=digest,
            reason="ok",
        )

    def inspect_payload(self, payload: Any, path: str = "$") -> List[Tuple[str, InjectionCheckResult]]:
        """Recursively inspect all string leaves in a JSON payload for injected instructions."""
        findings: List[Tuple[str, InjectionCheckResult]] = []
        if isinstance(payload, str):
            res = self.inspect_text(payload)
            if not res.safe:
                findings.append((path, res))
        elif isinstance(payload, dict):
            for key, value in payload.items():
                findings.extend(self.inspect_payload(value, f"{path}.{key}"))
        elif isinstance(payload, (list, tuple)):
            for idx, item in enumerate(payload):
                findings.extend(self.inspect_payload(item, f"{path}[{idx}]"))
        return findings
