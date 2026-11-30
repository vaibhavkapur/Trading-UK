"""Read-only tool registry with per-role allowlists, budgets and deadlines.

Design constraints (plan section 8):

* every tool is read-only; a tool whose name looks state-changing cannot even
  be registered, and there is no registration path for write tools;
* arguments are validated against a bounded pydantic model before the call;
* each role has an explicit allowlist, a maximum number of calls and a
  deadline; results are size-capped and treated as untrusted data;
* a tool result can never grant permissions -- the registry only ever returns
  data, and callers validate it against typed output models.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, FrozenSet, List, Optional, Type

from pydantic import BaseModel, ConfigDict, ValidationError

from uk_trading.domain.errors import (
    IntegrationTimeout,
    PlatformError,
    ToolDenied,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, canonical_json
from uk_trading.integrations.mcp.stdio_client import looks_like_write_tool
from uk_trading.services.security import TOOL_READ, Principal

MAX_RESULT_BYTES = 512 * 1024


class ToolArgs(BaseModel):
    """Base for bounded tool arguments: unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class NoArgs(ToolArgs):
    pass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    args_model: Type[ToolArgs]
    handler: Callable[[Any, Any], Any]
    source: str
    read_only: bool = True


@dataclass
class ToolBudget:
    max_calls: int = 12
    deadline_seconds: float = 120.0
    started_at: float = field(default_factory=time.monotonic)
    calls: int = 0

    def charge(self) -> None:
        if self.calls >= self.max_calls:
            raise ToolDenied("tool call budget exhausted",
                             details={"reason_code": "BUDGET_EXHAUSTED", "max_calls": self.max_calls})
        if time.monotonic() - self.started_at > self.deadline_seconds:
            raise IntegrationTimeout("agent deadline exceeded",
                                     details={"reason_code": "DEADLINE_EXCEEDED",
                                              "deadline_seconds": self.deadline_seconds})
        self.calls += 1


@dataclass
class ToolContext:
    principal: Principal
    account_id: str
    portfolio_id: str
    role: str
    budget: ToolBudget
    correlation_id: str
    calls: List[Dict[str, Any]] = field(default_factory=list)
    timings_ms: List[float] = field(default_factory=list)


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: Dict[str, ToolSpec] = {}
        self._allow: Dict[str, FrozenSet[str]] = {}

    def register(self, spec: ToolSpec) -> None:
        if not spec.read_only:
            raise ToolDenied(f"tool {spec.name!r} is not read-only and cannot be exposed to agents",
                             details={"tool": spec.name})
        if looks_like_write_tool(spec.name):
            raise ToolDenied(f"tool name {spec.name!r} looks state-changing and cannot be exposed to agents",
                             details={"tool": spec.name})
        if spec.name in self._tools:
            raise ValidationFailure(f"tool {spec.name!r} is already registered")
        self._tools[spec.name] = spec

    def allow(self, role: str, tool_names: List[str]) -> None:
        unknown = sorted(set(tool_names) - set(self._tools))
        if unknown:
            raise ValidationFailure(f"cannot allow unknown tools for {role}: {unknown}")
        self._allow[role] = frozenset(tool_names)

    def allowed(self, role: str) -> List[str]:
        return sorted(self._allow.get(role, frozenset()))

    def names(self) -> List[str]:
        return sorted(self._tools)

    def describe(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": spec.name,
                "description": spec.description,
                "source": spec.source,
                "read_only": spec.read_only,
                "arguments": spec.args_model.model_json_schema(),
                "roles": sorted(role for role, tools in self._allow.items() if spec.name in tools),
            }
            for spec in sorted(self._tools.values(), key=lambda s: s.name)
        ]

    def call(self, context: ToolContext, name: str, arguments: Optional[Dict[str, Any]] = None) -> Any:
        """Call a tool on behalf of ``context.role``; denials and errors are recorded."""
        record: Dict[str, Any] = {"role": context.role, "tool": name, "outcome": "DENIED"}
        context.calls.append(record)
        if not context.principal.has(TOOL_READ):
            raise ToolDenied("identity may not call tools", details={"user_id": context.principal.user_id})
        if context.account_id not in context.principal.accounts:
            raise ToolDenied("tool context is outside the identity's account scope",
                             details={"account_id": context.account_id})
        if name not in self._tools:
            record["reason"] = "UNKNOWN_TOOL"
            raise ToolDenied(f"unknown tool {name!r}; no such tool exists", details={"tool": name,
                                                                                   "reason_code": "UNKNOWN_TOOL"})
        if name not in self._allow.get(context.role, frozenset()):
            record["reason"] = "NOT_ALLOWLISTED"
            raise ToolDenied(f"role {context.role!r} may not call {name!r}",
                             details={"tool": name, "role": context.role, "reason_code": "NOT_ALLOWLISTED"})
        context.budget.charge()
        spec = self._tools[name]
        try:
            args = spec.args_model.model_validate(dict(arguments or {}))
        except ValidationError as exc:
            record.update(outcome="INVALID_ARGUMENTS")
            raise ValidationFailure(f"invalid arguments for tool {name!r}",
                                    details={"errors": exc.errors(include_url=False, include_input=False)}) from exc
        started = time.monotonic()
        try:
            result = spec.handler(args, context)
            encoded = canonical_json(result)
        except PlatformError as exc:
            record.update(outcome="ERROR", error_code=exc.code)
            raise
        except (TypeError, ValueError) as exc:
            record.update(outcome="MALFORMED_RESULT")
            raise ValidationFailure(f"tool {name!r} returned a malformed result: {exc}") from exc
        if len(encoded.encode("utf-8")) > MAX_RESULT_BYTES:
            record.update(outcome="RESULT_TOO_LARGE")
            raise ValidationFailure(f"tool {name!r} result exceeds {MAX_RESULT_BYTES} bytes")
        record.update(
            outcome="OK",
            source=spec.source,
            arguments_hash=canonical_hash(args.model_dump(mode="json")),
            result_hash=canonical_hash(result),
        )
        # Wall-clock timing is kept out of the canonical call record (replay determinism).
        context.timings_ms.append(round((time.monotonic() - started) * 1000, 3))
        return result
