#!/usr/bin/env python3
"""Release-bundle gate: no live execution configuration, no credentials.

Checks the files that would ship (everything except git-ignored build output):

1. no secret-shaped strings (API keys, private keys, bearer tokens, passwords in URLs);
2. no broker production/demo API hostnames in runtime code or configuration
   (documentation may link to vendor docs);
3. the only execution mode named in code and configuration is OFFLINE_SIMULATION;
4. no real-looking account identifiers in fixtures (demo aliases only);
5. no machine-specific home-directory paths in anything that ships.

This is a pattern scan, not a substitute for a dedicated secret scanner; the
verification report records which dedicated scanners were available.
Exit status is non-zero on any finding. ``--json`` prints machine-readable output.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Dict, List

ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {".venv", "node_modules", ".git", "var", "__pycache__", ".pytest_cache", ".mypy_cache",
             ".ruff_cache", "dist", "test-results", ".hypothesis", "playwright-report"}
SKIP_FILES = {".trading-uk-root"}  # git-ignored local pointer written by `make setup`; never ships
TEXT_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".jsx", ".json", ".yaml", ".yml", ".toml", ".md", ".sql",
                 ".sh", ".env", ".example", ".ini", ".cfg", ".css", ".html", ".txt", ""}
RUNTIME_DIRS = ("backend/src", "configs", "fixtures", "infrastructure", "frontend/src", "scripts")

SECRET_PATTERNS = {
    "private-key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"),
    "aws-access-key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    "anthropic-or-openai-key": re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_\-]{24,}\b"),
    "github-token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "slack-token": re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"),
    "bearer-literal": re.compile(r"Authorization['\"]?\s*[:=]\s*['\"]Bearer\s+[A-Za-z0-9._\-]{20,}"),
    "password-in-url": re.compile(r"://[^/\s:@]+:(?!ukt-test-only\b)[^@\s/]{6,}@(?!127\.0\.0\.1|localhost|postgres\b)"),
}
# Broker API hosts must never appear in runtime code/config of the offline platform.
LIVE_HOSTS = re.compile(
    r"(api\.ibkr\.com|api-fxtrade\.oanda\.com|api-fxpractice\.oanda\.com|stream-fx(?:trade|practice)\.oanda\.com|"
    r"live\.trading212\.com|demo\.trading212\.com|api\.ig\.com|demo-api\.ig\.com|gateway\.saxobank\.com|"
    r"api\.openai\.com|api\.anthropic\.com)",
    re.IGNORECASE,
)
MODE_ASSIGNMENT = re.compile(r"\bmode\s*[:=]\s*['\"]?([A-Z_]{4,})['\"]?")
FORBIDDEN_MODES = {"LIVE", "PRODUCTION", "PROD", "REAL", "LIVE_TRADING", "DEMO_LIVE"}
MACHINE_PATH = re.compile(r"(?:/Users|/home)/(?!runner/|app/|node/|ukt/)[A-Za-z0-9._-]+/")
ACCOUNT_ID = re.compile(r"\b(?:U\d{7,8}|DU\d{6,8}|\d{3}-\d{3}-\d{7,8}-\d{3})\b")  # IBKR / OANDA shapes


def shipped_files() -> List[Path]:
    files = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in relative.parts) or relative.name in SKIP_FILES:
            continue
        if path.suffix.lower() not in TEXT_SUFFIXES or path.stat().st_size > 2_000_000:
            continue
        files.append(path)
    return sorted(files)


def scan() -> List[Dict[str, str]]:
    findings: List[Dict[str, str]] = []
    this_file = Path(__file__).resolve()
    for path in shipped_files():
        relative = str(path.relative_to(ROOT))
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        runtime = relative.startswith(RUNTIME_DIRS)
        for number, line in enumerate(text.splitlines(), start=1):
            if path.resolve() != this_file:
                for name, pattern in SECRET_PATTERNS.items():
                    if pattern.search(line):
                        findings.append({"check": f"secret:{name}", "file": relative, "line": str(number)})
                if MACHINE_PATH.search(line):
                    findings.append({"check": "machine-path", "file": relative, "line": str(number)})
                if runtime and LIVE_HOSTS.search(line):
                    findings.append({"check": "live-host-in-runtime", "file": relative, "line": str(number)})
            if runtime and relative.startswith(("configs", "infrastructure")):
                for match in MODE_ASSIGNMENT.finditer(line):
                    if match.group(1) in FORBIDDEN_MODES:
                        findings.append({"check": "forbidden-mode", "file": relative, "line": str(number)})
            if relative.startswith("fixtures") and ACCOUNT_ID.search(line):
                findings.append({"check": "real-looking-account-id", "file": relative, "line": str(number)})
    env_files = [p for p in ROOT.glob(".env*") if p.name != ".env.example"]
    for path in env_files:
        findings.append({"check": "env-file-present", "file": path.name, "line": "0"})
    return findings


def main() -> int:
    findings = scan()
    result = {"files_scanned": len(shipped_files()), "findings": findings, "passed": not findings}
    if "--json" in sys.argv[1:]:
        print(json.dumps(result, indent=2))
    else:
        print(f"release bundle scan: {result['files_scanned']} files, {len(findings)} finding(s)")
        for finding in findings:
            print(f"  {finding['check']}: {finding['file']}:{finding['line']}")
    return 0 if not findings else 1


if __name__ == "__main__":
    raise SystemExit(main())
