"""Minimal, bounded MCP stdio client (JSON-RPC 2.0, newline-delimited).

The client is deliberately read-only from the platform's point of view:

* it launches a fixed local command (no network transport);
* every ``tools/call`` is checked against an explicit read-only allowlist --
  tools that create proposals, approvals or orders are never callable through
  the agent-facing registry, whatever the server advertises;
* requests have deadlines and responses have a size cap;
* tool results are treated as untrusted data and validated by the caller.
"""

from __future__ import annotations

import json
import queue
import subprocess
import threading
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Optional, Sequence

from uk_trading.domain.errors import IntegrationFailure, IntegrationTimeout, ToolDenied
from uk_trading.integrations.process import minimal_env, validate_argv

PROTOCOL_VERSION = "2024-11-05"
# Name fragments that mark a tool as state-changing. A tool matching any of
# these can never be placed on a read-only allowlist.
WRITE_TOOL_MARKERS = (
    "approve",
    "approval",
    "submit",
    "execute",
    "place",
    "cancel",
    "create",
    "propos",
    "close",
    "modify",
    "amend",
    "replace",
    "confirm",
    "revoke",
    "delete",
    "write",
    "kill",
)


def looks_like_write_tool(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in WRITE_TOOL_MARKERS)


class McpStdioClient:
    """Context-managed client for one local MCP server process."""

    def __init__(
        self,
        argv: Sequence[str],
        *,
        cwd: Path,
        allowed_root: Path,
        read_only_tools: FrozenSet[str],
        env: Optional[Dict[str, str]] = None,
        request_timeout_seconds: float = 20.0,
        max_message_bytes: int = 2 * 1024 * 1024,
        reviewed_pure_tools: FrozenSet[str] = frozenset(),
    ) -> None:
        self._argv = validate_argv(argv, allowed_root=allowed_root)
        self._cwd = cwd.resolve()
        self._env = minimal_env(env)
        self._timeout = request_timeout_seconds
        self._max_bytes = max_message_bytes
        for tool in read_only_tools:
            # ``reviewed_pure_tools`` is for tools whose *name* matches a write
            # marker but whose implementation was reviewed as a pure, local
            # calculation (the adapter must document that review).
            if looks_like_write_tool(tool) and tool not in reviewed_pure_tools:
                raise ToolDenied(
                    f"tool {tool!r} looks state-changing and cannot be allowlisted as read-only",
                    details={"tool": tool},
                )
        self._allow = frozenset(read_only_tools)
        self._proc: Optional[subprocess.Popen] = None
        self._responses: "queue.Queue[Any]" = queue.Queue()
        self._reader: Optional[threading.Thread] = None
        self._next_id = 0
        self.server_info: Dict[str, Any] = {}
        self.advertised_tools: List[Dict[str, Any]] = []
        self.calls: List[Dict[str, Any]] = []

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> "McpStdioClient":
        try:
            self.start()
        except BaseException:
            # A failed handshake must not leave the child process running.
            self.close()
            raise
        return self

    def __exit__(self, *exc_info: Any) -> None:
        self.close()

    def start(self) -> None:
        try:
            self._proc = subprocess.Popen(  # noqa: S603 - validated fixed argv, shell=False
                self._argv,
                cwd=str(self._cwd),
                env=self._env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                shell=False,
            )
        except OSError as exc:
            raise IntegrationFailure(f"MCP server could not be started: {exc}") from exc
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        result = self._request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "uk-trading-platform", "version": "0.1.0"},
            },
        )
        self.server_info = dict(result.get("serverInfo", {}))
        self._notify("notifications/initialized", {})
        listed = self._request("tools/list", {})
        tools = listed.get("tools", [])
        if not isinstance(tools, list):
            raise IntegrationFailure("MCP server returned a malformed tools/list result")
        self.advertised_tools = tools

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
            proc.terminate()
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
        finally:
            if proc.stdout:
                proc.stdout.close()

    # -- protocol ----------------------------------------------------------

    def _read_loop(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                if len(line.encode("utf-8", errors="replace")) > self._max_bytes:
                    self._responses.put(IntegrationFailure("MCP message exceeded the size limit"))
                    return
                line = line.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    self._responses.put(IntegrationFailure("MCP server emitted malformed JSON"))
                    return
                if isinstance(message, dict) and "id" in message and ("result" in message or "error" in message):
                    self._responses.put(message)
        except (OSError, ValueError):
            pass
        self._responses.put(IntegrationFailure("MCP server closed its output stream"))

    def _send(self, message: Dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise IntegrationFailure("MCP client is not started")
        try:
            proc.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
            proc.stdin.flush()
        except OSError as exc:
            raise IntegrationFailure(f"MCP server is not accepting input: {exc}") from exc

    def _notify(self, method: str, params: Dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def _request(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        self._next_id += 1
        request_id = self._next_id
        self._send({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params})
        while True:
            try:
                message = self._responses.get(timeout=self._timeout)
            except queue.Empty as exc:
                self.close()
                raise IntegrationTimeout(f"MCP request {method!r} timed out after {self._timeout}s") from exc
            if isinstance(message, Exception):
                raise message
            if message.get("id") != request_id:
                continue
            if "error" in message:
                error = message["error"] or {}
                raise IntegrationFailure(
                    f"MCP error for {method!r}: {error.get('message', 'unknown error')}",
                    details={"code": error.get("code")},
                )
            result = message.get("result")
            if not isinstance(result, dict):
                raise IntegrationFailure(f"MCP result for {method!r} is not an object")
            return result

    # -- public API --------------------------------------------------------

    @property
    def advertised_tool_names(self) -> List[str]:
        return sorted(str(t.get("name")) for t in self.advertised_tools if isinstance(t, dict))

    @property
    def allowed_tool_names(self) -> List[str]:
        return sorted(self._allow)

    def tool_schema(self, name: str) -> Dict[str, Any]:
        for tool in self.advertised_tools:
            if isinstance(tool, dict) and tool.get("name") == name:
                return dict(tool.get("inputSchema") or {})
        raise IntegrationFailure(f"MCP server does not advertise tool {name!r}")

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Call an allowlisted read-only tool; anything else is denied."""
        if name not in self._allow:
            self.calls.append({"tool": name, "outcome": "DENIED"})
            raise ToolDenied(
                f"MCP tool {name!r} is not on the read-only allowlist",
                details={"tool": name, "allowed": sorted(self._allow)},
            )
        if name not in self.advertised_tool_names:
            raise IntegrationFailure(f"MCP server does not advertise tool {name!r}")
        result = self._request("tools/call", {"name": name, "arguments": dict(arguments or {})})
        self.calls.append({"tool": name, "outcome": "ERROR" if result.get("isError") else "OK"})
        return result

    @staticmethod
    def text_content(result: Dict[str, Any]) -> str:
        parts = []
        for item in result.get("content", []) or []:
            if isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "\n".join(parts)

    @classmethod
    def json_content(cls, result: Dict[str, Any]) -> Any:
        """Structured content if present, else the text content parsed as JSON."""
        if isinstance(result.get("structuredContent"), (dict, list)):
            return result["structuredContent"]
        text = cls.text_content(result)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise IntegrationFailure("MCP tool result is not valid JSON") from exc
