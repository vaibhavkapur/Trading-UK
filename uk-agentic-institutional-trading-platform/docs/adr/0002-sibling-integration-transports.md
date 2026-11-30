# ADR 0002 — How Sibling Projects Are Invoked

**Status:** accepted · **Date:** 2026-11-29

## Context
Phase 0 found: all 24 Python siblings are stdlib-only `src`-layout packages (`requires-python >= 3.9`,
`dependencies = []`) with importable modules; the two Rust projects ship CLIs; the four TypeScript projects are
MCP stdio servers. None is published to a package index.

## Decision
| Sibling kind | Transport | Mechanism |
|---|---|---|
| Python (24) | `python-import` | `pip install --no-deps --no-build-isolation -e <sibling>` into the flagship venv (`scripts/install_siblings.py`), then normal imports |
| Rust (2) | `subprocess-json` | `integrations/process.run_bounded`: fixed argv, absolute validated executable, timeout, output cap, minimal env, no shell |
| TypeScript MCP (4) | `mcp-stdio` | `integrations/mcp/stdio_client.McpStdioClient`: local process, JSON-RPC over stdio, explicit read-only tool allowlist |

No `sys.path` manipulation, no copied sources, no HTTP services, no arbitrary command execution.

## Consequences
- Editable installs write only git-ignored `*.egg-info` into sibling trees; `git status` in Trading-UK stays clean.
- Adapters are coupled to sibling module-level APIs that carry no stability promise. Each adapter has a contract
  test that fails loudly if the sibling API changes.
- Rust/Node artefacts must exist (`make setup` builds them); a missing artefact is an explicit `INTEGRATION_ERROR`,
  and the capability is reported `blocked`, never silently skipped.
