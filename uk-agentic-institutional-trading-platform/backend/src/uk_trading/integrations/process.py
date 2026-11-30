"""Bounded subprocess runner for standalone sibling tools (Rust, Node).

Rules enforced here rather than left to callers:

* fixed argument arrays only -- never a shell, never string interpolation;
* the executable must be an absolute path inside the sibling tree or one of
  the allowlisted toolchain binaries resolved once from ``PATH``;
* hard timeout, bounded stdout/stderr, controlled working directory;
* a minimal environment with no inherited secrets.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from uk_trading.domain.errors import IntegrationFailure, IntegrationTimeout, ValidationFailure

ALLOWED_TOOLCHAIN_BINARIES = frozenset({"node", "cargo"})
_SAFE_ENV_KEYS = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "CARGO_HOME", "RUSTUP_HOME")
_FORBIDDEN_ARG_CHARS = ("\x00",)


@dataclass(frozen=True)
class CompletedRun:
    argv: List[str]
    returncode: int
    stdout: str
    stderr: str
    duration_ms: float

    def json(self) -> Any:
        try:
            return json.loads(self.stdout)
        except json.JSONDecodeError as exc:
            raise IntegrationFailure(
                "sibling tool returned malformed JSON",
                details={"argv": self.argv[:2], "error": str(exc)},
            ) from exc

    def jsonl(self) -> List[Any]:
        rows = []
        for number, line in enumerate(self.stdout.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise IntegrationFailure(
                    f"sibling tool returned malformed JSONL at line {number}",
                    details={"argv": self.argv[:2]},
                ) from exc
        return rows


def resolve_toolchain_binary(name: str) -> str:
    if name not in ALLOWED_TOOLCHAIN_BINARIES:
        raise ValidationFailure(f"{name!r} is not an allowlisted toolchain binary")
    found = shutil.which(name)
    if not found:
        raise IntegrationFailure(f"required toolchain binary {name!r} was not found on PATH")
    return str(Path(found).resolve())


def minimal_env(extra: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    env = {key: os.environ[key] for key in _SAFE_ENV_KEYS if key in os.environ}
    for key, value in (extra or {}).items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise ValidationFailure("environment entries must be strings")
        env[key] = value
    return env


def validate_argv(argv: Sequence[str], *, allowed_root: Path) -> List[str]:
    if not argv:
        raise ValidationFailure("empty command")
    checked: List[str] = []
    for arg in argv:
        if not isinstance(arg, str):
            raise ValidationFailure("command arguments must be strings")
        if any(ch in arg for ch in _FORBIDDEN_ARG_CHARS):
            raise ValidationFailure("command argument contains a forbidden character")
        checked.append(arg)
    executable = Path(checked[0])
    if not executable.is_absolute():
        raise ValidationFailure("executable must be an absolute path (no PATH lookup at call time)")
    resolved = executable.resolve()
    toolchain = {resolve_toolchain_binary(n) for n in ALLOWED_TOOLCHAIN_BINARIES if shutil.which(n)}
    root = allowed_root.resolve()
    if str(resolved) not in toolchain and root not in resolved.parents:
        raise ValidationFailure(
            "executable is neither an allowlisted toolchain binary nor inside the sibling tree",
            details={"executable": str(resolved)},
        )
    if not resolved.is_file():
        raise IntegrationFailure(
            f"sibling executable is missing: {resolved.name} (run `make setup` to build it)",
            details={"executable": str(resolved)},
        )
    checked[0] = str(resolved)
    return checked


def run_bounded(
    argv: Sequence[str],
    *,
    cwd: Path,
    allowed_root: Path,
    timeout_seconds: float = 60.0,
    max_output_bytes: int = 8 * 1024 * 1024,
    stdin_text: Optional[str] = None,
    env: Optional[Dict[str, str]] = None,
    check: bool = True,
) -> CompletedRun:
    """Run a fixed command with a timeout and an output cap."""
    command = validate_argv(argv, allowed_root=allowed_root)
    workdir = cwd.resolve()
    if not workdir.is_dir():
        raise ValidationFailure("working directory does not exist")
    if timeout_seconds <= 0 or timeout_seconds > 900:
        raise ValidationFailure("timeout must be within (0, 900] seconds")
    started = time.perf_counter()
    try:
        proc = subprocess.run(  # noqa: S603 - fixed argv, shell=False, validated executable
            command,
            cwd=str(workdir),
            env=minimal_env(env),
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout_seconds,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise IntegrationTimeout(
            f"sibling tool timed out after {timeout_seconds}s",
            details={"argv": command[:2]},
        ) from exc
    except OSError as exc:
        raise IntegrationFailure(f"sibling tool could not be started: {exc}", details={"argv": command[:2]}) from exc
    duration_ms = (time.perf_counter() - started) * 1000.0
    for stream_name, stream in (("stdout", proc.stdout), ("stderr", proc.stderr)):
        if len(stream.encode("utf-8", errors="replace")) > max_output_bytes:
            raise IntegrationFailure(
                f"sibling tool {stream_name} exceeded {max_output_bytes} bytes",
                details={"argv": command[:2]},
            )
    result = CompletedRun(command, proc.returncode, proc.stdout, proc.stderr, duration_ms)
    if check and proc.returncode != 0:
        raise IntegrationFailure(
            f"sibling tool exited with status {proc.returncode}",
            details={"argv": command[:2], "stderr": proc.stderr[-2000:]},
        )
    return result
