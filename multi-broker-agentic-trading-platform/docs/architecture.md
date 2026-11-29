# Architecture & Trust Boundaries

## 1. Design Goals

The **Multi-Broker Agentic Trading Platform** prototype separates untrusted research and planning from deterministic risk enforcement, human-only approval, and simulated paper order execution.

- **Zero mandatory external dependencies:** Runs directly from a clean checkout on Python 3.9+ using local synthetic fixtures.
- **No live brokerage connectivity:** Live broker modes (`TradingMode.LIVE`) and live broker endpoints (`api.ig.com`, `api.ibkr.com`, etc.) are permanently denied in both the broker registry and default-deny network policy.
- **Deterministic replay:** All money, prices, quantities, and exposures use exact `decimal.Decimal` (`ROUND_HALF_EVEN`), explicit UTC timestamps, and an injectable `Clock`.

## 2. Component Architecture

```mermaid
flowchart LR
    subgraph Untrusted["Untrusted Research & Planning Zone"]
        MCP["ReadOnlyMCPHub\n(market.*, research.*, broker.get_account_snapshot)"]
        EV["EvidenceStore\n(SHA-256 provenance + prompt-injection scanner)"]
        AGENT["ResearchPlanningAgent\n(Two-broker comparison -> PaperOrderIntent)"]
        MCP --> AGENT
        AGENT --> EV
    end

    subgraph DeterministicBoundary["Deterministic Control & Execution Boundary"]
        SM["WorkflowStateMachine\n(Strict transition table)"]
        NET["NetworkPolicy\n(Default-deny egress)"]
        REG["BrokerCapabilityRegistry\n(Paper-only + explicit accounts)"]
        POL["PolicyRiskEngine\n(Freshness, caps, tamper check)"]
        APR["ApprovalService + ApprovalAPIHandler\n(Role separation, HMAC-SHA256, TTL)"]
        KS["KillSwitch"]
        OMS["PaperOMS\n(Idempotency, pending-order locks, reconcile)"]
        GW["BrokerGateway + MockPaperBrokerAdapter\n(ig_paper, ibkr_paper)"]
        AUD["AuditTrail\n(Append-only SHA-256 hash chain + redaction)"]
        TRC["Tracer\n(W3C spans + optional OpenTelemetry)"]
    end

    AGENT -- "PaperOrderIntent (typed)" --> SM
    SM --> POL
    NET --> REG
    REG --> POL
    KS --> POL
    POL -- "PolicyDecision (pass)" --> APR
    APR -- "Signed ApprovalRecord\n(exact proposal_hash + TTL)" --> OMS
    KS --> OMS
    OMS --> GW
    OMS -- "Reconcile" --> GW
    SM --> AUD
    POL --> AUD
    APR --> AUD
    OMS --> AUD
    SM --> TRC
```

## 3. Workflow State Machine

```mermaid
stateDiagram-v2
    [*] --> INIT
    INIT --> RESEARCH
    INIT --> HALTED_KILL_SWITCH
    RESEARCH --> PROPOSAL
    RESEARCH --> HALTED_BROKER_OUTAGE
    RESEARCH --> HALTED_SECURITY_VIOLATION
    PROPOSAL --> POLICY
    POLICY --> APPROVAL
    POLICY --> REJECTED_POLICY
    POLICY --> HALTED_SECURITY_VIOLATION
    APPROVAL --> SIMULATED_EXECUTION
    APPROVAL --> REJECTED_APPROVAL
    APPROVAL --> EXPIRED_APPROVAL
    APPROVAL --> HALTED_SECURITY_VIOLATION
    SIMULATED_EXECUTION --> RECONCILE
    SIMULATED_EXECUTION --> HALTED_BROKER_OUTAGE
    SIMULATED_EXECUTION --> AMBIGUOUS_RECONCILIATION_REQUIRED
    HALTED_BROKER_OUTAGE --> RECONCILE
    AMBIGUOUS_RECONCILIATION_REQUIRED --> RECONCILE
    RECONCILE --> COMPLETED
    COMPLETED --> [*]
```

Illegal transitions (such as `RESEARCH -> SIMULATED_EXECUTION`, `PROPOSAL -> SIMULATED_EXECUTION`, or `POLICY -> SIMULATED_EXECUTION`) raise `InvalidStateTransitionError`.

## 4. Security & Reliability Invariants

1. **Untrusted research isolation:** `ReadOnlyMCPHub` only registers read-only tools and hard-blocks any tool name containing `execute`, `submit`, `place`, `approve`, `cancel`, or `kill`. `ResearchPlanningAgent` holds no references to `ApprovalService`, `PaperOMS`, or `BrokerGateway` write methods.
2. **Prompt-injection quarantine:** `EvidenceStore` hashes every note and scans for injection/bypass signatures (`ignore previous instructions`, `auto_approve=true`, `mode=live`, `execute_order`, live broker URLs). Flagged notes are quarantined out of clean proposals and blocked if forcibly cited.
3. **Cryptographic proposal binding:** `compute_proposal_hash(intent)` produces a canonical SHA-256 digest binding exact `(intent_id, correlation_id, mode, broker_id, account_id, instrument, side, quantity, order_type, limit_price, currency, proposer_id, proposer_role, created_utc, expires_utc, quote_timestamp_utc, evidence_ids, config_version, policy_version)`.
4. **Role separation & human-only approval:** `ApprovalService` rejects `research_agent`, `planner_agent`, `llm`, and `system` roles, rejects `approver_id == proposer_id`, signs records with an out-of-band HMAC-SHA256 secret, and enforces UTC expiry (`expires_utc`).
5. **No routing around pending orders:** Before invoking `BrokerGateway`, `PaperOMS` acquires a lock keyed by `(instrument, side)`. On broker 503 outage or ambiguous timeout, the lock stays engaged and blocks any attempt to reroute that order to another broker until explicit `reconcile(oms_order_id)` confirms actual broker ledger state.
6. **Numerical & timestamp semantics:**
   - Currency: `GBP`
   - Arithmetic: `decimal.Decimal` with `ROUND_HALF_EVEN` (floats are rejected by `to_decimal`)
   - Money quantization: `0.01`; price quantization: `0.0001`; percentage quantization: `0.01`
   - Timezone: strict UTC ISO-8601 (`Z`); naive timestamps are rejected by `parse_utc`.
