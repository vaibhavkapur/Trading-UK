#!/usr/bin/env python3
"""Aggregate (and optionally re-run) the sibling baseline.

``reports/baseline/<NN>-<dir>.json`` holds one record per sibling project,
written when each adapter was built: the sibling's own documented test and
demo commands and their real results. This script

* without flags: merges those records into ``reports/baseline.json``;
* with ``--check``: also re-runs every sibling's test command (fixed argv
  table below, no shell strings from JSON), fails on any non-zero exit and
  verifies the sibling project directories are still clean.

Only git-ignored output is created inside sibling trees.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from uk_trading.config import PLATFORM_ROOT, resolve_sibling_root

BASELINE_DIR = PLATFORM_ROOT / "reports" / "baseline"
SHELL_SCRIPT = ["bash", "scripts/run_tests.sh"]
PY_SCRIPT = [sys.executable, "scripts/run_tests.py"]
RUST_SCRIPT = ["bash", "scripts/test.sh"]
NPM_TEST = ["npm", "test", "--silent"]
# Fixed command per project (argv arrays; never built from report contents).
TEST_COMMANDS: Dict[int, List[str]] = {
    **{n: SHELL_SCRIPT for n in (1, 2, 3, 4, 5, 6, 16, 18, 20, 21, 22, 23, 24, 25, 26, 27, 28, 30)},
    **{n: PY_SCRIPT for n in (7, 12, 13, 14, 15, 17)},
    **{n: NPM_TEST for n in (8, 9, 10, 11)},
    **{n: RUST_SCRIPT for n in (19, 29)},
}


def revision(root: Path, project_dirs: List[str]) -> str:
    """Last commit that touched any of the 30 sibling directories.

    The flagship lives in the same repository, so ``HEAD`` moves with every
    flagship commit; the sibling revision must not.
    """
    git = shutil.which("git")
    if not git or not (root / ".git").exists():
        return "unknown"
    out = subprocess.run([git, "-C", str(root), "log", "-1", "--format=%H", "--", *project_dirs],  # noqa: S603
                         capture_output=True, text=True, check=False)
    return out.stdout.strip() or "unknown"


def working_tree_clean(root: Path, project_dirs: List[str]) -> Optional[bool]:
    """True when no tracked or untracked (non-ignored) change exists inside the sibling directories."""
    git = shutil.which("git")
    if not git or not (root / ".git").exists():
        return None
    out = subprocess.run([git, "-C", str(root), "status", "--porcelain", "--", *project_dirs],  # noqa: S603
                         capture_output=True, text=True, check=False)
    return out.returncode == 0 and out.stdout.strip() == ""


def scrub(text: str, root: Path) -> str:
    """Replace machine-specific absolute paths so the recorded baseline is portable."""
    for absolute, portable in ((str(Path(sys.executable).parent), ".venv/bin"), (str(root), "<trading-uk>"),
                               (str(Path.home()), "~")):
        text = text.replace(absolute, portable)
    return text


def rerun(root: Path, record: dict) -> dict:
    number = int(record["project_number"])
    argv = list(TEST_COMMANDS[number])
    executable = shutil.which(argv[0]) or argv[0]
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTEST_ADDOPTS="-p no:cacheprovider",
               PATH=f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}")
    started = time.perf_counter()
    try:
        out = subprocess.run([executable, *argv[1:]], cwd=str(root / record["project_dir"]), env=env,  # noqa: S603
                             capture_output=True, text=True, timeout=900, check=False)
        code, tail = out.returncode, (out.stdout + out.stderr).strip().splitlines()[-3:]
    except (OSError, subprocess.TimeoutExpired) as exc:
        code, tail = -1, [f"{exc.__class__.__name__}: {exc}"[:300]]
    return {"command": scrub(" ".join(argv), root), "exit_code": code,
            "duration_seconds": round(time.perf_counter() - started, 2),
            "output_tail": [scrub(line, root) for line in tail]}


def main() -> int:
    check = "--check" in sys.argv[1:]
    root = resolve_sibling_root()
    records = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(BASELINE_DIR.glob("*.json"))]
    numbers = sorted(int(r["project_number"]) for r in records)
    problems: List[str] = []
    if numbers != list(range(1, 31)):
        problems.append(f"baseline records missing for projects {sorted(set(range(1, 31)) - set(numbers))}")
    project_dirs = sorted(str(r["project_dir"]) for r in records)
    current = revision(root, project_dirs)
    reruns = {}
    for record in sorted(records, key=lambda r: int(r["project_number"])):
        number = int(record["project_number"])
        recorded = record.get("test_result", {})
        if recorded.get("exit_code") != 0:
            problems.append(f"project {number}: recorded baseline tests did not pass")
        if check:
            result = rerun(root, record)
            reruns[number] = result
            status = "ok" if result["exit_code"] == 0 else "FAILED"
            print(f"[{status}] {number:>2} {record['project_dir']} ({result['duration_seconds']}s)")
            if result["exit_code"] != 0:
                problems.append(f"project {number}: re-run exit {result['exit_code']}: {result['output_tail']}")
    clean = working_tree_clean(root, project_dirs)
    if clean is False:
        problems.append("sibling project directories are not clean after the baseline run")
    summary = {
        "projects": len(records),
        "sibling_tests_passed_recorded": sum(int(r.get("test_result", {}).get("passed") or 0) for r in records),
        "sibling_tests_failed_recorded": sum(int(r.get("test_result", {}).get("failed") or 0) for r in records),
        "all_recorded_test_commands_exit_zero": all(r.get("test_result", {}).get("exit_code") == 0 for r in records),
        "all_recorded_demo_commands_exit_zero": all(r.get("demo_result", {}).get("exit_code") == 0 for r in records),
        "by_language": {lang: sum(1 for r in records if r.get("language") == lang)
                        for lang in sorted({str(r.get("language")) for r in records})},
        "by_interface": {kind: sum(1 for r in records if r.get("interface") == kind)
                         for kind in sorted({str(r.get("interface")) for r in records})},
        "licence_not_declared": sorted(int(r["project_number"]) for r in records
                                       if str(r.get("licence", "")).lower().startswith("none")),
        "recorded_revisions": sorted({str(r.get("revision")) for r in records}),
    }
    report = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "trading_uk_revision": current,
        "working_tree_clean": clean,
        "rerun_performed": check,
        "reruns": reruns,
        "summary": summary,
        "problems": problems,
        "projects": sorted(records, key=lambda r: int(r["project_number"])),
    }
    (PLATFORM_ROOT / "reports" / "baseline.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"baseline: {summary['projects']} projects, {summary['sibling_tests_passed_recorded']} sibling tests "
          f"passed, {summary['sibling_tests_failed_recorded']} failed; revision {current[:12]}; "
          f"sibling directories clean: {clean}")
    for problem in problems:
        print(f"  problem: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
