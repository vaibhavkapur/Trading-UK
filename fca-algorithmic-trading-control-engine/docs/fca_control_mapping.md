# FCA Algorithmic Trading Review Themes — Control Mapping

> **Important disclaimer:** This mapping is an educational institutional engineering prototype aligned with selected themes from the FCA's *Algorithmic Trading Controls — High-Level Observations* multi-firm review. It is **not** legal advice and **not** a certified regulatory compliance product. Production deployment requires independent legal/regulatory applicability assessment (e.g., FCA MAR, SYSC, MiFID II RTS 6) and formal validation.

**Reference material:** [FCA Multi-Firm Review: Algorithmic Trading Controls — High-Level Observations](https://www.fca.org.uk/publications/multi-firm-reviews/algorithmic-trading-controls-high-level-observations)

## Control Matrix (`configs/control_matrix.json`, v1.0.0)

| Control ID | FCA Review Theme | Control Title | Owner Role | Enforcement Point | Failure Mode | Evidence Artifacts |
|---|---|---|---|---|---|---|
| `FCA-GOV-01` | Governance and Oversight | Strategy Approval Registry and Deployment Gate | Algorithmic Trading Governance Committee | `pre_trade.strategy_registry` | `FAIL_CLOSED` | `configs/strategies.json`, change approval records, audited `strategy_version` per decision |
| `FCA-GOV-02` | Development, Testing and Change Management | Versioned Policy Configuration and Change Approval Trail | Head of Electronic Trading Risk | `governance.policy_registry` | `FAIL_CLOSED` | Immutable `configs/policy_v*.json`, SHA-256 checksums, four-eyes `change_approval`, CI test results |
| `FCA-PTC-01` | Pre-Trade Risk Controls | Order Size and Order Notional Limits | Pre-Trade Risk Controls Owner | `pre_trade.size_and_notional` | `REJECT_ORDER` | Policy thresholds, per-order exact-`Decimal` `CheckResult` records with `correlation_id` |
| `FCA-PTC-02` | Pre-Trade Risk Controls | Dynamic Price Collar Validation | Pre-Trade Risk Controls Owner | `pre_trade.price_collar` | `REJECT_ORDER` | Reference quote UTC timestamp/mid-price and computed bps deviation on decision |
| `FCA-PTC-03` | Pre-Trade Risk Controls | Restricted Instrument List Enforcement | Compliance Surveillance Lead | `pre_trade.restricted_instruments` | `REJECT_ORDER` | Policy `restricted_instruments` & strategy `allowed_instruments`, rejection audit trail |
| `FCA-PTC-04` | Pre-Trade Risk Controls | Message Rate Throttling | Electronic Trading Infrastructure Lead | `pre_trade.message_rate` | `REJECT_ORDER_AND_ALERT` | Sliding-window strategy & global counts, `HIGH` alerts, audit entries |
| `FCA-PTC-05` | Pre-Trade Risk Controls | Atomic Exposure Reservation and Aggregate Cap Enforcement | Head of Electronic Trading Risk | `risk_store.atomic_reservation` | `FAIL_CLOSED` | Reservation ledger transitions, 32-order concurrent stress test proof |
| `FCA-REL-01` | Market Data Integrity and Fail-Closed Operation | Stale Market Data and Unavailable Risk Store Protection | Site Reliability and Trading Controls Lead | `pre_trade.freshness_and_store_health` | `FAIL_CLOSED` | Stale-quote rejections, fault-injection tests, `DEGRADED_FAIL_CLOSED` alerts |
| `FCA-REL-02` | Kill Switch and Incident Management | Per-Strategy and Global Kill Switch with Authorised Controlled Restart | Head of Trading Operations | `state_machine.kill_switch` | `FAIL_CLOSED` | Persisted halt state, incident drill transcript proving unauthorised restart denial and dual-control recovery |
| `FCA-AUD-01` | Record Keeping, Reconciliation and Audit Evidence | Tamper-Evident Audit Trail, Idempotent Reconciliation and Evidence Pack | Regulatory Reporting and Audit Lead | `audit.hash_chain_and_evidence_pack` | `FAIL_CLOSED` | Verified SHA-256 audit hash chain, exported & checksum-verified `evidence_pack.json` |

## Applicability Assumptions & Scope Boundaries

1. **Simulated cash-equity model:** Instruments (`AZN.L`, `HSBA.L`, `SHEL.L`, `ULVR.L`, `BARC.L`, `EMBARGO.L`) and quotes are synthetic GBP fixtures; no licensed real-time market data or brokerage connectivity is used.
2. **Single-node ACID ledger:** SQLite with `BEGIN IMMEDIATE` and WAL mode models the transactional atomicity of a production PostgreSQL/Redis risk store while running cleanly offline with zero external services.
3. **Out-of-scope for this prototype:** Direct market access (DMA) / sponsored access venue drop-copy protocols, real FIX session recovery, intraday P&L / drawdown VaR engines, MAR post-trade market abuse surveillance, and firm-specific regulatory attestations.
