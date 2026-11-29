# Implementation Notes

## Phase 1: Foundation and Contracts
- Implemented exact `Decimal` models, enums, canonical SHA-256 `compute_proposal_hash`, and config loading in `src/mbatp/models.py`.
- Implemented strict UTC clock abstraction (`src/mbatp/clock.py`) supporting deterministic replay via fixed timestamps and clock advancement for TTL/freshness testing.
- Built explicit deterministic `WorkflowStateMachine` (`src/mbatp/state_machine.py`) enforcing `INIT -> RESEARCH -> PROPOSAL -> POLICY -> APPROVAL -> SIMULATED_EXECUTION -> RECONCILE -> COMPLETED` plus halt/reject states.
- Implemented append-only SHA-256 hash-chained `AuditTrail` (`src/mbatp/audit.py`) with automatic credential/token redaction and tamper verification (`verify_chain()`).
- Implemented W3C-shaped `Tracer` (`src/mbatp/tracing.py`) with JSONL export and optional `opentelemetry-api` forwarding.
- Verified with `tests/test_phase1_foundation.py`.

## Phase 2: Core Implementation (Mock MCP & Gateway Adapters)
- Built `BrokerCapabilityRegistry` (`src/mbatp/registry.py`) enforcing paper-only mode, network-policy endpoint validation, and explicit account selection (`validate_explicit_account`).
- Built `BrokerGateway` and `MockPaperBrokerAdapter` (`src/mbatp/gateway.py`) separating domain logic from broker transport and adding deterministic fault injection (`healthy`, `outage_503`, `timeout_ambiguous_filled`, `timeout_ambiguous_not_filled`, `broker_reject`).
- Built `ReadOnlyMCPHub` (`src/mbatp/mcp_adapters.py`) exposing only read-only market, research, and portfolio snapshot tools with required provenance and UTC timestamps.
- Built `EvidenceStore` (`src/mbatp/evidence.py`) and sandboxed `ResearchPlanningAgent` (`src/mbatp/research_agent.py`) comparing `ig_paper` and `ibkr_paper` hypothetical allocations while quarantining adversarial notes.
- Verified with `tests/test_phase2_mcp_gateway.py`.

## Phase 3: Reliability and Domain Controls
- Built default-deny `NetworkPolicy` (`src/mbatp/network_policy.py`) permanently blocking live broker hosts and external egress in offline mode.
- Built independent `PolicyRiskEngine` (`src/mbatp/policy_engine.py`) checking kill switch, paper-only mode, adversarial tampering, explicit account & capability match, quote/evidence freshness, single-order notional, gross exposure, per-broker exposure, single-name concentration, minimum cash buffer, and session order count.
- Built `ApprovalService` (`src/mbatp/approval.py`) with HMAC-SHA256 signing, role separation, exact field + hash binding, and UTC expiry.
- Built `ApprovalAPIHandler` (`src/mbatp/approval_api.py`) serving a loopback-only HTML approval queue and JSON API via stdlib WSGI (plus optional FastAPI adapter `create_fastapi_app`).
- Built `KillSwitch` (`src/mbatp/kill_switch.py`) and `PaperOMS` (`src/mbatp/paper_oms.py`) with idempotency, pending-order anti-reroute locks, and ledger reconciliation.
- Verified with `tests/test_phase3_controls_oms.py`.

## Phase 4: Integration, Reporting and Demo
- Built `TradingPlatformWorkflow` (`src/mbatp/workflow.py`) orchestrating all stages with tracing and audit trail recording.
- Built reproducible offline demo & evaluation suite (`src/mbatp/demo.py`), CLI (`src/mbatp/cli.py`), and single-command scripts (`scripts/run_demo.py`, `scripts/run_tests.py`).
- Verified 22 unit, integration, adversarial, outage-recovery, and deterministic replay tests in `tests/test_phase4_workflow_replay.py` and across all phase test modules.
- Measured local execution on Python 3.9.6 (`macOS-26.5.1-arm64-arm-64bit`): 22 tests passed in 0.029s; full 4-scenario + replay demo ran in 6.52 ms.
