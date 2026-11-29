# Implementation Notes

## Phase 1: Foundation and Contracts
- Implemented JSON-RPC 2.0 / MCP message models (`src/ibkr_mcp_client/mcp/protocol.py`), synthetic in-process test double (`FakeIBKRMCPTransport`), and allowlist-enforcing `MCPClient` (`src/ibkr_mcp_client/mcp/client.py`).
- Enforced strict config-level invariants (`src/ibkr_mcp_client/config.py`): allowlisted tools must be `read_only=true`, cannot match forbidden execution keywords, and must pin `schema_version`, `required_arguments`, `allowed_arguments`, and `required_response_fields`.
- Added tool-description poisoning checks during `tools/list` discovery and schema-drift checks across `schemaVersion`, `readOnlyHint`, input parameter schemas, and required response fields.
- Verified with `tests/test_phase1_mcp_contract.py` (8 contract and negative tests).

## Phase 2: Core Implementation (Authorisation & Official Transport)
- Implemented `UserMediatedAuthorizer` and `AuthSession` (`src/ibkr_mcp_client/security/auth.py`) enforcing explicit user consent, short-lived session TTL, required read-only scopes, and rejection of forbidden write/execution scopes (`orders:write`, `orders:execute`, `funds:transfer`, `account:admin`).
- Implemented `OfficialIBKRMCPTransport` (`src/ibkr_mcp_client/mcp/transport.py`) targeting a user-configured official HTTPS MCP endpoint with `X-MCP-Read-Only: true`, TLS enforcement, and safe bearer token handling (`AuthSession.__repr__` and `AuditRecorder` never print secrets).
- Added safe template configuration `configs/official_readonly_example.json` without any embedded secrets.
- Verified with `tests/test_phase2_auth_and_transport.py` (8 auth, scope, TLS, and secret-redaction tests).

## Phase 3: Reliability and Domain Controls
- Implemented `ReadOnlyPortfolioResearchAdapter` (`src/ibkr_mcp_client/adapters/portfolio_research.py`) separating domain workflows from MCP wire payloads.
- Implemented exact-`Decimal` multi-currency (`GBP`/`USD`/`EUR`) valuation, HHI, effective holdings, top-N concentration, sector/region/currency breakdowns, and policy breach detection (`src/ibkr_mcp_client/workflows/analytics.py`).
- Implemented `ToolOutputSanitizer` (`src/ibkr_mcp_client/security/sanitizer.py`) and item-level quarantine in `run_research_workflow` (`src/ibkr_mcp_client/workflows/research.py`), ensuring malicious tool text cannot expand allowlists or trigger orders while preserving clean timestamped citations.
- Verified with `tests/test_phase3_workflows_and_security.py` (4 precision, analytics, provenance, and prompt-injection tests).

## Phase 4: Integration, Reporting, Evaluation and Demo
- Implemented local paper-only rebalance proposal generator and 8-gate independent policy review (`src/ibkr_mcp_client/workflows/rebalance.py`): enforces `PAPER_PROPOSAL_ONLY`, prohibits `model_approved=True`, validates data freshness (`max_data_age_seconds`), checks instrument/currency allowlists, caps single-order notional and total turnover, verifies post-trade concentration clearance, and guards ambiguous retries via `state_snapshot_hash` reconciliation.
- Built evaluation harness (`src/ibkr_mcp_client/evaluation.py`, `fixtures/evaluation_cases.json`, `scripts/run_eval.py`) covering 6 end-to-end happy-path and adversarial/failure scenarios.
- Built single-command offline demo (`scripts/run_demo.py`), single-command test runner (`scripts/run_tests.py`), GitHub Actions CI (`.github/workflows/ci.yml`), compatibility notes (`docs/compatibility.md`), and operational runbook (`docs/runbook.md`).
- Verified with `tests/test_phase4_paper_proposal_and_eval.py` (6 integration, policy, staleness, reconciliation, evaluation, and CLI tests).
