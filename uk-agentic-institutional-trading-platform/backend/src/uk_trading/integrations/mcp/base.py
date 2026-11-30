"""Shared base for the read-only TypeScript MCP research adapters (projects 8-11).

Each adapter launches one sibling MCP server over stdio with a *fixed* command
(``[<abs node>, <sibling>/dist/src/index.js]``), forces the server's offline
fixture mode through a generated runtime config, and talks to it through
:class:`~uk_trading.integrations.mcp.stdio_client.McpStdioClient` with an
explicit read-only allowlist.

What this module guarantees, whatever the server advertises:

* **Offline only.** The sibling's own offline config is loaded, its mode is
  forced to the offline value, its fixture directory is pinned to the sibling's
  ``fixtures/`` and every file the server would write (audit JSONL, proposal
  stores) is redirected into a per-session temporary directory that is deleted
  on close. Nothing is written into the sibling tree and no network transport
  is constructed.
* **Read-only.** Only allowlisted tools are callable. Every other advertised
  tool is reported as ``excluded`` and is denied by the allowlist *before* a
  request is written to the server. Tools the adapter has never reviewed are
  excluded by default (fail closed).
* **Schema validation first.** Arguments are validated against the tool's
  advertised JSON input schema (``jsonschema``) before the call is sent.
* **Untrusted results.** ``isError`` results, non-JSON output and non-object
  payloads raise typed platform errors; nothing is silently defaulted.
* **Determinism.** The servers stamp results with the wall clock, random
  correlation ids and rate-limit counters. Those volatile fields are removed
  from evidence payloads (and listed in ``volatile_fields_removed``); evidence
  times come from the sibling fixture data and the clock supplied by the
  caller, never from the wall clock.
"""

from __future__ import annotations

import copy
import json
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ClassVar, Iterator, Mapping, Optional, Sequence

import jsonschema

from uk_trading.config import OFFLINE_SIMULATION, Settings
from uk_trading.domain.errors import (
    IntegrationFailure,
    PlatformError,
    ToolDenied,
    ValidationFailure,
)
from uk_trading.domain.hashing import canonical_hash, canonical_json, file_sha256, utc_iso
from uk_trading.domain.models import AdapterEvidence, ResearchEvidence
from uk_trading.integrations.base import TRANSPORT_MCP, IntegrationAdapter
from uk_trading.integrations.mcp.stdio_client import McpStdioClient, looks_like_write_tool
from uk_trading.integrations.process import resolve_toolchain_binary

UNREVIEWED_TOOL_REASON = "tool has not been reviewed by this adapter; excluded by default (fail closed)"
LOOKAHEAD_LIMITATION = (
    "LOOK-AHEAD: the sibling fixture data is timestamped later than the supplied clock; "
    "this evidence is not point-in-time valid for that clock"
)
_MAX_ERROR_TEXT = 600


# --------------------------------------------------------------------------
# Small shared helpers (also used by the Python project-7 adapter)
# --------------------------------------------------------------------------


def require_clock(as_of: Any) -> datetime:
    """Return the caller's clock as an aware UTC datetime (never the wall clock)."""
    if not isinstance(as_of, datetime) or as_of.tzinfo is None:
        raise ValidationFailure("as_of must be a timezone-aware datetime (the scenario clock)")
    return as_of.astimezone(timezone.utc)


def parse_utc(value: Any, *, field: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp taken from sibling fixture/tool data."""
    if not isinstance(value, str) or not value:
        raise IntegrationFailure(f"sibling data has no usable timestamp in {field!r}", details={"value": repr(value)})
    text = value[:-1] + "+00:00" if value.endswith("Z") else value
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise IntegrationFailure(f"sibling timestamp {field!r} is not ISO-8601: {value!r}") from exc
    if parsed.tzinfo is None:
        raise IntegrationFailure(f"sibling timestamp {field!r} is naive: {value!r}")
    return parsed.astimezone(timezone.utc)


def scrub_volatile(value: Any, volatile_keys: frozenset[str]) -> tuple[Any, list[str]]:
    """Remove wall-clock/random fields by key name; returns (clean value, removed key names)."""
    removed: set = set()

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for key, item in node.items():
                if key in volatile_keys:
                    removed.add(str(key))
                    continue
                out[str(key)] = walk(item)
            return out
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    return walk(value), sorted(removed)


def build_research_evidence(
    *,
    project_number: int,
    source_ref: str,
    payload: dict[str, Any],
    as_of: datetime,
    effective_time: datetime,
    availability_time: datetime,
    claims: Sequence[str],
    limitations: Sequence[str],
    kind: str = "observed",
) -> ResearchEvidence:
    """Build a deterministic ``ResearchEvidence`` whose checksum covers its payload.

    ``retrieval_time`` is the supplied clock. If the fixture data is dated after
    that clock the evidence is still returned (the fixtures are what they are)
    but it is explicitly marked as not point-in-time valid.
    """
    clock = require_clock(as_of)
    lookahead = effective_time > clock or availability_time > clock
    body = dict(payload)
    body["point_in_time"] = {
        "valid_for_supplied_clock": not lookahead,
        "age_seconds_at_supplied_clock": int((clock - effective_time).total_seconds()),
    }
    notes = list(limitations)
    if lookahead:
        notes.append(LOOKAHEAD_LIMITATION)
    checksum = canonical_hash(body)
    identity = {
        "source_ref": source_ref,
        "checksum": checksum,
        "effective_time": effective_time,
        "retrieval_time": clock,
    }
    return ResearchEvidence(
        evidence_id=f"ev-{project_number:02d}-{canonical_hash(identity)[:20]}",
        source_ref=source_ref,
        effective_time=effective_time,
        availability_time=availability_time,
        retrieval_time=clock,
        checksum=checksum,
        claims=list(claims),
        limitations=notes,
        kind=kind,
        payload=body,
    )


def validate_tool_arguments(tool: str, schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> None:
    """Validate ``arguments`` against an advertised JSON input schema; raise before any call."""
    try:
        validator_cls = jsonschema.validators.validator_for(schema, default=jsonschema.Draft7Validator)
        validator_cls.check_schema(schema)
    except jsonschema.exceptions.SchemaError as exc:
        raise IntegrationFailure(
            f"MCP tool {tool!r} advertises an invalid input schema: {exc.message}",
            details={"tool": tool},
        ) from exc
    validator = validator_cls(schema)
    errors = sorted(validator.iter_errors(dict(arguments)), key=lambda err: [str(p) for p in err.absolute_path])
    if errors:
        raise ValidationFailure(
            f"arguments for MCP tool {tool!r} do not match its advertised input schema",
            details={
                "tool": tool,
                "errors": [
                    {"path": "/".join(str(p) for p in err.absolute_path), "message": err.message[:300]}
                    for err in errors[:20]
                ],
            },
        )


# --------------------------------------------------------------------------
# Session
# --------------------------------------------------------------------------


class McpSession:
    """One running server process. Created by :meth:`McpResearchAdapter.session`."""

    def __init__(self, adapter: "McpResearchAdapter", client: McpStdioClient) -> None:
        self._adapter = adapter
        self.client = client

    @property
    def advertised(self) -> list[str]:
        return self.client.advertised_tool_names

    @property
    def excluded(self) -> list[str]:
        return sorted(set(self.advertised) - set(self._adapter.read_only_tools))

    def describe_tools(self) -> dict[str, Any]:
        adapter = self._adapter
        advertised = self.advertised
        allowed = sorted(adapter.read_only_tools)
        missing = sorted(set(allowed) - set(advertised))
        if missing:
            raise IntegrationFailure(
                f"{adapter.server_name}: allowlisted tools are no longer advertised (schema drift): {missing}",
                details={"missing": missing, "advertised": advertised},
            )
        excluded = self.excluded
        schemas = {name: self.client.tool_schema(name) for name in advertised}
        return {
            "server": {
                "name": str(self.client.server_info.get("name", "")),
                "version": str(self.client.server_info.get("version", "")),
            },
            "advertised": advertised,
            "allowed": allowed,
            "excluded": excluded,
            "excluded_reasons": {
                name: adapter.excluded_tools.get(name, UNREVIEWED_TOOL_REASON) for name in excluded
            },
            "write_marker_tools": sorted(name for name in advertised if looks_like_write_tool(name)),
            "reviewed_pure_tools": sorted(adapter.reviewed_pure_tools),
            "tool_schema_sha256": canonical_hash(schemas),
        }

    def call(self, tool: str, arguments: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        """Schema-validate, call an allowlisted read-only tool and return its parsed JSON object.

        The returned dictionary is the server's raw payload (it still contains
        wall-clock fields); typed research methods scrub those.
        """
        adapter = self._adapter
        if arguments is not None and not isinstance(arguments, Mapping):
            raise ValidationFailure("MCP tool arguments must be a mapping")
        args = copy.deepcopy(dict(arguments or {}))
        if tool not in adapter.read_only_tools:
            # The shared client fails closed here, before anything is written to
            # the server, and records the attempt as DENIED.
            self.client.call_tool(tool, args)
            raise ToolDenied(f"MCP tool {tool!r} is not on the read-only allowlist", details={"tool": tool})
        validate_tool_arguments(tool, self.client.tool_schema(tool), args)
        result = self.client.call_tool(tool, args)
        if result.get("isError"):
            adapter.raise_tool_error(tool, McpStdioClient.text_content(result))
        parsed = McpStdioClient.json_content(result)
        if not isinstance(parsed, dict):
            raise IntegrationFailure(
                f"{adapter.server_name}:{tool} returned a non-object payload",
                details={"tool": tool, "type": type(parsed).__name__},
            )
        if parsed.get("ok") is False:
            adapter.raise_tool_error(tool, canonical_json(parsed))
        return parsed


# --------------------------------------------------------------------------
# Adapter base
# --------------------------------------------------------------------------


class McpResearchAdapter(IntegrationAdapter):
    """Read-only research adapter over one sibling TypeScript MCP server."""

    language: ClassVar[str] = "typescript"
    transport: ClassVar[str] = TRANSPORT_MCP

    #: ``serverInfo.name`` the sibling is expected to report.
    server_name: ClassVar[str]
    #: Built stdio entry point, relative to the sibling project.
    entry_point: ClassVar[tuple[str, ...]] = ("dist", "src", "index.js")
    #: The sibling's own offline config (relative path) and the env var its entry point reads.
    config_source: ClassVar[tuple[str, ...]]
    config_env_var: ClassVar[str]
    #: Fixture files the server loads in offline mode (relative to the sibling project).
    fixture_files: ClassVar[tuple[str, ...]] = ()
    #: Explicit read-only allowlist.
    read_only_tools: ClassVar[frozenset[str]]
    #: Allowlisted tools whose *name* matches a write marker but whose implementation was
    #: reviewed as a pure local calculation (must be documented in the adapter docstring).
    reviewed_pure_tools: ClassVar[frozenset[str]] = frozenset()
    #: Reviewed state-changing / proposal-workflow tools and why they are excluded.
    excluded_tools: ClassVar[dict[str, str]] = {}
    #: Key names the server fills from the wall clock, randomness or rate-limit counters.
    volatile_keys: ClassVar[frozenset[str]] = frozenset()
    #: Server error codes with a more specific flagship meaning than ``IntegrationFailure``.
    error_code_map: ClassVar[dict[str, type[PlatformError]]] = {}

    def __init__(self, settings: Settings, *, request_timeout_seconds: Optional[float] = None) -> None:
        super().__init__(settings)
        if settings.mode != OFFLINE_SIMULATION:  # Settings already enforces this; fail closed anyway.
            raise ValidationFailure("MCP research adapters only exist in OFFLINE_SIMULATION mode")
        overlap = sorted(set(self.read_only_tools) & set(self.excluded_tools))
        if overlap:
            raise ToolDenied(f"tools cannot be both allowlisted and excluded: {overlap}")
        timeout = 20.0 if request_timeout_seconds is None else float(request_timeout_seconds)
        if timeout <= 0 or timeout > 120:
            raise ValidationFailure("request_timeout_seconds must be within (0, 120]")
        self.request_timeout_seconds = timeout

    # -- launch ------------------------------------------------------------

    def entry_path(self) -> Path:
        entry = self.project_path.joinpath(*self.entry_point)
        if not entry.is_file() or not (self.project_path / "node_modules").is_dir():
            raise IntegrationFailure(
                f"{self.capability}: built MCP server is missing ({'/'.join(self.entry_point)} or node_modules); "
                "run `make setup` to install and build the TypeScript siblings",
                details={"project": self.project_dir},
            )
        return entry

    def offline_config(self, raw: dict[str, Any], workdir: Path) -> dict[str, Any]:
        """Return the sibling config forced into offline fixture mode (subclass hook)."""
        raise NotImplementedError

    def extra_env(self, workdir: Path) -> dict[str, str]:
        return {}

    def command(self, workdir: Path) -> tuple[list[str], dict[str, str]]:
        """Fixed argv plus the environment that forces the offline fixture mode."""
        entry = self.entry_path()
        raw = json.loads(self.fixture_path(*self.config_source).read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise IntegrationFailure(f"{self.capability}: sibling config is not a JSON object")
        config = self.offline_config(copy.deepcopy(raw), workdir)
        config_path = workdir / "offline-config.json"
        config_path.write_text(json.dumps(config, sort_keys=True), encoding="utf-8")
        env = {self.config_env_var: str(config_path)}
        env.update(self.extra_env(workdir))
        return [resolve_toolchain_binary("node"), str(entry)], env

    def describe_command(self) -> str:
        return f"node {'/'.join(self.entry_point)} (stdio, {self.config_env_var}=<generated offline config>)"

    @contextmanager
    def session(self) -> Iterator[McpSession]:
        """Start the sibling server in offline mode; always stops it and removes its temp dir."""
        with tempfile.TemporaryDirectory(prefix=f"ukt-mcp-{self.project_number:02d}-") as tmp:
            workdir = Path(tmp).resolve()
            argv, env = self.command(workdir)
            client = McpStdioClient(
                argv,
                cwd=workdir,
                allowed_root=self.project_path,
                read_only_tools=self.read_only_tools,
                env=env,
                request_timeout_seconds=self.request_timeout_seconds,
                reviewed_pure_tools=self.reviewed_pure_tools,
            )
            try:
                client.start()
                reported = str(client.server_info.get("name", ""))
                if reported != self.server_name:
                    raise IntegrationFailure(
                        f"{self.capability}: unexpected MCP server identity {reported!r}",
                        details={"expected": self.server_name},
                    )
                yield McpSession(self, client)
            finally:
                client.close()

    @contextmanager
    def _use(self, session: Optional[McpSession]) -> Iterator[McpSession]:
        if session is not None:
            yield session
        else:
            with self.session() as fresh:
                yield fresh

    # -- generic tool surface ---------------------------------------------

    def list_tools(self) -> dict[str, Any]:
        """``advertised`` / ``allowed`` / ``excluded`` tool names for the running server."""
        with self.session() as session:
            return session.describe_tools()

    def call(self, tool: str, arguments: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
        """One-shot call of an allowlisted read-only tool in a fresh server process.

        Non-allowlisted tools raise ``ToolDenied`` without a server being started.
        """
        if tool not in self.read_only_tools:
            raise ToolDenied(
                f"MCP tool {tool!r} is not on the {self.capability} read-only allowlist",
                details={"tool": tool, "allowed": sorted(self.read_only_tools)},
            )
        with self.session() as session:
            return session.call(tool, arguments)

    def raise_tool_error(self, tool: str, text: str) -> None:
        """Map a server-reported tool error onto a typed platform error."""
        code: Optional[str] = None
        message = text.strip()[:_MAX_ERROR_TEXT]
        try:
            parsed = json.loads(text)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            error = parsed.get("error")
            if isinstance(error, dict):
                code = error.get("code") if isinstance(error.get("code"), str) else None
                message = str(error.get("message", message))[:_MAX_ERROR_TEXT]
            else:
                for key in ("code", "errorCode"):
                    if isinstance(parsed.get(key), str):
                        code = parsed[key]
                        break
                if isinstance(parsed.get("message"), str):
                    message = parsed["message"][:_MAX_ERROR_TEXT]
                elif isinstance(error, str):
                    message = error[:_MAX_ERROR_TEXT]
        error_type = self.error_code_map.get(code or "", IntegrationFailure)
        raise error_type(
            f"{self.server_name}:{tool} returned an error ({code or 'no error code'}): {message}",
            details={"tool": tool, "server": self.server_name, "server_error_code": code},
        )

    # -- evidence ----------------------------------------------------------

    def fixture_manifest(self) -> dict[str, Any]:
        """SHA-256 of every sibling fixture file the offline server loads."""
        files = {"/".join(Path(rel).parts): file_sha256(self.fixture_path(*Path(rel).parts)) for rel in self.fixture_files}
        return {"files": files, "sha256": canonical_hash(files)}

    def fixture_json(self, *parts: str) -> dict[str, Any]:
        """Read a sibling fixture file (metadata such as its generation timestamp only)."""
        try:
            data = json.loads(self.fixture_path(*parts).read_text(encoding="utf-8"))
        except ValueError as exc:
            raise IntegrationFailure(f"{self.capability}: sibling fixture {'/'.join(parts)} is not JSON") from exc
        if not isinstance(data, dict):
            raise IntegrationFailure(f"{self.capability}: sibling fixture {'/'.join(parts)} is not an object")
        return data

    def source_ref(self, tool: str, arguments: Mapping[str, Any]) -> str:
        return f"mcp-stdio://{self.project_dir}/{self.server_name}/{tool}?arguments={canonical_json(dict(arguments))}"

    def tool_evidence(
        self,
        tool: str,
        arguments: Mapping[str, Any],
        raw: Mapping[str, Any],
        *,
        as_of: datetime,
        effective_time: datetime,
        availability_time: datetime,
        claims: Sequence[str],
        limitations: Sequence[str] = (),
        kind: str = "observed",
    ) -> ResearchEvidence:
        data, removed = scrub_volatile(dict(raw), self.volatile_keys)
        payload = {
            "mode": OFFLINE_SIMULATION,
            "project": self.project_dir,
            "server": self.server_name,
            "tool": tool,
            "arguments": dict(arguments),
            "data": data,
            "fixture": self.fixture_manifest(),
            "volatile_fields_removed": removed,
        }
        return build_research_evidence(
            project_number=self.project_number,
            source_ref=self.source_ref(tool, arguments),
            payload=payload,
            as_of=as_of,
            effective_time=effective_time,
            availability_time=availability_time,
            claims=claims,
            limitations=list(self.limitations) + list(limitations),
            kind=kind,
        )

    # -- self-check helpers --------------------------------------------------

    @staticmethod
    def evidence_summary(records: Sequence[ResearchEvidence]) -> list[dict[str, Any]]:
        return [
            {
                "evidence_id": record.evidence_id,
                "tool": record.payload["tool"],
                "checksum": record.checksum,
                "effective_time": utc_iso(record.effective_time),
                "retrieval_time": utc_iso(record.retrieval_time),
                "point_in_time_valid": record.payload["point_in_time"]["valid_for_supplied_clock"],
            }
            for record in records
        ]

    def deny_proof(self, session: McpSession) -> dict[str, Any]:
        """Attempt every excluded tool; each must be denied before reaching the server."""
        denied: list[str] = []
        for tool in session.excluded:
            try:
                session.call(tool, {})
            except ToolDenied:
                denied.append(tool)
            else:  # pragma: no cover - would be a safety defect
                raise IntegrationFailure(f"{self.capability}: excluded tool {tool!r} was callable")
        reached = [c for c in session.client.calls if c["tool"] in denied and c["outcome"] != "DENIED"]
        if reached or sorted(denied) != session.excluded:
            raise IntegrationFailure(f"{self.capability}: write-tool denial proof failed", details={"reached": reached})
        return {
            "denied": sorted(denied),
            "requests_sent_to_server_for_denied_tools": len(reached),
            "client_log": [c for c in session.client.calls if c["tool"] in denied],
        }

    def self_check_evidence(
        self, *, tools: dict[str, Any], proof: dict[str, Any], deny: dict[str, Any], invoked_tools: Sequence[str]
    ) -> AdapterEvidence:
        unreviewed = sorted(set(tools["excluded"]) - set(self.excluded_tools))
        summary = {
            "mode": OFFLINE_SIMULATION,
            "server": tools["server"],
            "advertised_tools": tools["advertised"],
            "allowed_tools": tools["allowed"],
            "excluded_tools": tools["excluded"],
            "unreviewed_tools_excluded_by_default": unreviewed,
            "tool_schema_sha256": tools["tool_schema_sha256"],
            "fixture": self.fixture_manifest(),
            "write_denial": deny,
            "proof": proof,
        }
        invoked = [self.describe_command(), "tools/list"] + [f"tools/call {name}" for name in invoked_tools]
        return self.evidence(invoked=invoked, summary=summary)
