# Adapter Authoring Guide

This guide is the working contract for anyone adding or changing one of the 30
sibling adapters under `backend/src/uk_trading/integrations/`.

## 1. Ground Rules

- **One adapter, one contract-test file, one baseline record per sibling project.**
- **Invoke real sibling code.** Python siblings are installed as editable packages
  by `scripts/install_siblings.py`; import them normally (`import ib_engine`).
  Never touch `sys.path`, never copy sibling sources, never re-implement sibling
  business logic in the adapter. The adapter only *translates* between flagship
  contracts (`uk_trading.domain.models`) and the sibling API.
- **Rust tools** (projects 19 and 29) run through
  `uk_trading.integrations.process.run_bounded` with a fixed argv, timeout and
  output cap. **TypeScript MCP servers** (projects 8-11) run through
  `uk_trading.integrations.mcp.stdio_client.McpStdioClient` with an explicit
  read-only tool allowlist. No shell, no string-interpolated commands, no HTTP.
- **Never modify a sibling project.** Tests/demos may create git-ignored build
  output (`__pycache__`, `target/`, `dist/`); anything else must go to a temp
  directory. `git -C <Trading-UK> status --short` must stay empty.
- **No network, no credentials, no live mode.** If a sibling has a demo/live
  transport, the adapter must only construct its offline simulator/mock path.
- **Units are explicit.** Money and quantities are `Decimal` (strings on the
  wire); never pass a float into a `Decimal` field. LSE equity prices are quoted
  in `GBX` and settle in `GBP`; convert with `uk_trading.domain.money`.
  Floats are fine inside analytics result dictionaries with stated tolerances.
- **Explicit errors, no silent fallbacks.** Map sibling failures onto
  `uk_trading.domain.errors`: `CapabilityUnsupported` (unsupported
  product/venue/order type), `ValidationFailure` (bad input), `MissingFX`,
  `MissingMarketData`, `StaleData`, `PolicyDenied`, `IntegrationFailure`
  (sibling raised/malformed output), `IntegrationTimeout`.
- **Shared scenario inputs.** Operations take flagship objects (instrument,
  quote, FX, snapshot, clock) as arguments and translate them into the sibling's
  input types. Where a sibling can only run from its own fixture files, say so
  in `limitations` and return the fixture clock/hash in the result; never mix
  fixtures silently. Sibling-native identifiers come from
  `instrument.venue_ids[<key>]`; report which keys the adapter needs.
- **Determinism.** Same inputs give byte-identical canonical output. No wall
  clock, no unseeded randomness, no hidden state between calls.
- **Python 3.9.** `from __future__ import annotations`; builtin generics (`list[str]`, `dict[str, Any]`) are fine
  in annotations, use `typing.Optional`/`Union` rather than `X | None`. Pydantic models evaluate annotations at
  runtime, so keep them 3.9-valid.
- **Status vocabulary:** `planned`, `fixture-verified`, `demo-verified`,
  `blocked`, `unsupported`. `fixture-verified` is the ceiling for anything run
  on synthetic fixtures; it never implies broker connectivity.

## 2. Adapter Shape

```python
class GiltAnalyticsAdapter(IntegrationAdapter):
    project_number = 20
    project_dir = "uk-government-bond-analytics-engine"
    capability = "GiltAnalyticsAdapter"
    responsibility = "Gilt pricing, curve and duration risk"
    required_proof = "clean/dirty price, accrued interest and DV01 reconciliation"
    operations = ["price_gilt", "portfolio_dv01", "curve_shock"]
    limitations = ["conventional gilts only; index-linked gilts are rejected"]

    def self_check(self) -> AdapterEvidence: ...
```

`self_check()` runs the plan's *required proof* against the sibling on
documented fixtures and returns `self.evidence(invoked=[...], summary={...})`.
`invoked` lists the real sibling callables/commands used. The summary must be
JSON-safe, deterministic and meaningful (actual numbers, not "ok").

## 3. Contract Tests

`tests/contract/test_<NN>_<short_name>.py`, marked `@pytest.mark.sibling`,
using the `settings`/`registry` fixtures from `tests/conftest.py` and builders
from `tests/helpers.py`. Each file covers at least: the required proof with
known-answer assertions (independently computed where arithmetic is involved),
one unsupported/invalid-input path, determinism (two calls, equal canonical
hash) and that the registry resolves the adapter class.

## 4. Baseline Record

`reports/baseline/<NN>-<project_dir>.json`:

```json
{
  "project_number": 20,
  "project_dir": "uk-government-bond-analytics-engine",
  "revision": "<git rev-parse HEAD of Trading-UK>",
  "language": "python",
  "package": "gilt_analytics",
  "entry_points": ["gilt-analytics = gilt_analytics.cli:main"],
  "licence": "<licence found, or 'none declared'>",
  "test_command": "./scripts/run_tests.sh",
  "test_result": {"exit_code": 0, "passed": 57, "failed": 0, "skipped": 0, "duration_seconds": 1.9},
  "demo_command": "./scripts/run_demo.sh",
  "demo_result": {"exit_code": 0, "notes": "..."},
  "interface": "python-import | subprocess-json | mcp-stdio",
  "public_api_used": ["gilt_analytics.pricing.price_bond(...)"],
  "fixtures": ["fixtures/portfolio_positions.json"],
  "numerical_assumptions": ["Act/Act ICMA", "T+1 settlement"],
  "units_and_identifiers": "how the sibling names instruments, currencies, units",
  "conflicts_and_gaps": ["anything that does not map cleanly onto the flagship contract"],
  "status": "fixture-verified",
  "blockers": []
}
```

Record the real outcome of the sibling's own documented test and demo
commands, including failures. Do not "fix" a failing sibling.
