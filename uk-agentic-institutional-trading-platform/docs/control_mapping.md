# FCA-Oriented Control Mapping

**This is not a compliance assessment.** Project 31 is an independent educational simulation. It makes no
determination of regulated status, legal compliance, best execution or FCA certification, and no limit in it is a
regulatory threshold. The mapping shows which simulated control addresses which *theme*, where it is implemented,
and which test exercises it.

## 1. What Was Verified Against Official Material

| Source | Checked | Date | Result |
|---|---|---|---|
| FCA, "Multi-firm review of algorithmic trading controls: high-level observations" (fca.org.uk, published and last updated 21/08/2025) | The page's own section headings and its description of its status | 29 November 2026 | Headings used below: **Governance** (self-assessment and validation; role of the compliance function; algorithmic inventories; deployment of algorithms including material changes), **Development and testing** (conformance testing; simulation testing; controlled deployment), **Risk controls** (pre/post-trade controls), **Market abuse surveillance**. The page describes itself as observations that create no new requirements, relating to MiFID RTS 6 and principal trading firms |

**Not verified:** the text of MiFID RTS 6 or any FCA Handbook provision, whether any of it would apply to a system
like this, and whether these controls would satisfy it. The "theme" column below is a pointer for a reader, not a
citation of a requirement. Anything described as a legal requirement elsewhere should be treated as unverified.

Owner for every row is the fictional role named; in a real firm these would be accountable people.

## 2. Mapping

| # | Theme (FCA review heading) | Simulated control | Implementation | Test evidence | Owner (demo role) | Limitations |
|---|---|---|---|---|---|---|
| 1 | Governance — algorithmic inventories | Registry of all 30 integrated components with capability, transport, status and operations | `configs/capability-registry.yaml`, `integrations/base.py`, `GET /v1/capabilities` | `tests/contract/*` (registry resolution per adapter), `tests/integration/test_api.py::test_capabilities_list_all_thirty_projects_with_honest_status` | Risk administrator | An inventory of software components, not of trading algorithms in the regulatory sense |
| 2 | Governance — deployment and material changes | Policy is versioned by hash; activation needs the risk-admin role and is audited; the sibling control engine refuses a policy without a dual-control change approval and an approved strategy record; a changed policy invalidates open proposals | `services/controls.py::PolicyStore`, `services/policy.py::activate`, `configs/policy.example.yaml` | `test_policy_change_creates_a_new_version_and_requires_risk_admin`, `test_c07_a_policy_change_after_approval_blocks_submission` | Risk administrator | Change approval is data in a config file; there is no real change-management workflow |
| 3 | Governance — role of the compliance function | Independent approval separated from proposing; advisory compliance explanation that cannot alter a decision | `services/approvals.py`, `agents/roles.py::explain_compliance` (sibling 15) | `test_proposer_cannot_approve_own_proposal_and_wrong_roles_are_denied`, `tests/contract/test_15_compliance_review.py`, `test_removing_the_independence_check_allows_self_approval` | Approver | Fictional identities; no competence, training or independence of real people is represented |
| 4 | Governance — self-assessment and validation | Machine-readable verification, integration, scenario and evaluation reports generated from real runs | `scripts/verification_report.py`, `reports/*.json` | The reports themselves; gates that did not run are recorded as not run | Risk administrator | This is test evidence for software, not an RTS 6 self-assessment |
| 5 | Development and testing — conformance testing | Simulated FIX 4.4 session: order lifecycle, resend/gap-fill, duplicate handling, reject, reconnect | `integrations/execution/fix.py` (sibling 25) | `tests/contract/test_25_fix_execution.py` (C14) | Trader | In-memory simulated counterparty. Not conformance testing against any venue |
| 6 | Development and testing — simulation testing | Deterministic scenarios including stressed conditions: outage, ambiguous acknowledgement, partial fills, stale data, kill switch, hostile inputs | `workflows/scenarios.py`, `services/execution.py::SimulationProfile` | `tests/scenarios`, `tests/security`, `tests/replay` | Risk administrator | Synthetic prices, no order book or market impact |
| 7 | Development and testing — controlled deployment | Only one mode exists; every proposal and event carries it; no live switch | `config.py`, `domain/models.py::Mode` | `test_c01_there_is_exactly_one_mode_and_other_modes_fail_closed`, `scripts/check_release_bundle.py` | Risk administrator | Nothing is ever deployed to a market, so phased deployment is not represented |
| 8 | Risk controls — pre-trade | Price collar, maximum order quantity and notional, restricted list, permitted universe, quote freshness, message rate, gross exposure caps (sibling 27); cash buffer, concentration, risk-model coverage, product eligibility, routing envelope (flagship) | `services/policy.py`, `integrations/risk_compliance/policy_gate.py` | `tests/contract/test_27_policy_gate.py`, policy cases PO-01…PO-16 in `tests/scenarios/test_agent_and_policy_evaluation.py` | Risk administrator | Illustrative limits; GBP limit orders with unit multiplier only |
| 9 | Risk controls — pre-trade (atomic limits) | Exposure and cash reserved by a single conditional update inside the command transaction; released only on verified outcomes | `services/controls.py::Reservations`, `services/execution.py` | `test_concurrent_reservations_never_exceed_the_cap`, `test_c08_*` (SQLite and PostgreSQL), `test_removing_the_atomic_reservation_lets_exposure_exceed_the_cap` | Risk administrator | Row-level concurrency is shown only on PostgreSQL |
| 10 | Risk controls — kill functionality | Kill switch blocks new submissions at the command boundary and again immediately before sending; missing or unreadable state is treated as active; working orders are left working and cancelled explicitly | `services/controls.py::KillSwitch`, `services/execution.py` | `test_kill_switch_fails_closed_when_missing_or_unreadable`, `test_c09_*`, `test_removing_the_kill_switch_check_lets_an_order_through` | Risk administrator | Does not cancel resting orders automatically (documented choice); sibling 27's restart procedure is not wired in |
| 11 | Risk controls — post-trade | Reconciliation of OMS, venue record and broker status; ledger tie-out; TCA; post-trade risk recomputation | `services/execution.py::reconcile`, `services/ledger.py`, `services/posttrade.py` | `tests/integration/test_ledger_accounting.py`, DEMO-A, DEMO-B10, `test_c19_*` | Risk administrator | Trade-date cash; no custodian or settlement reconciliation |
| 12 | Risk controls — real-time monitoring | Health endpoint with outbox depth, unknown orders, held reservations, rejected proposals, reconciliation discrepancies, stale-data age | `platform.py::health`, `GET /v1/health` | `tests/integration/test_api.py`, DEMO-B10 | Risk administrator | Counters only; no alerting system is attached |
| 13 | Risk controls — incident recovery | Restart recovery: accepted commands are not lost, unknown orders are never resent, the outbox replays without double posting | `services/execution.py::recover`, `persistence/store.py::OutboxDispatcher` | `tests/replay/test_restart_and_replay.py` (C13) | Risk administrator | Single process; no disaster-recovery site or backup schedule |
| 14 | Market abuse surveillance | Order-lifecycle events feed the sibling detectors; cases are stored with an evidence hash, deduplicated on replay, and dispositioned by a human reviewer | `services/posttrade.py::SurveillanceService`, `integrations/risk_compliance/surveillance.py` (sibling 30) | `tests/contract/test_30_surveillance.py`, DEMO-B9 (C21) | Surveillance reviewer | Three order-flow indicators on synthetic events. A case is a review flag, never a finding of misconduct. No market-abuse risk assessment exists |
| 15 | Record keeping and audit (cross-cutting; not a heading of the review) | Append-only, hash-chained audit records; correlation ids link research, proposal, policy, approval, route, fills and postings; credential-like values redacted | `persistence/store.py`, `workflows/orchestrator.py::evidence_package` | `test_audit_chain_verifies_and_detects_alteration`, `test_c22_*`, `test_c27_*` | Surveillance reviewer | Tamper-evident, not tamper-proof; no retention or backup policy is implemented |

## 3. Unresolved Questions

1. Would any part of RTS 6 apply to an approval-gated, human-initiated paper workflow like this one? Not assessed.
2. The kill switch leaves working orders in place. Whether a real kill function should cancel them is a policy
   decision this project does not make.
3. Retention periods, record formats and time-stamping accuracy for real records were not researched.
4. Best execution is not assessed: the router compares simulated all-in costs on synthetic venue data.
5. The surveillance indicators are the sibling's; their calibration against real market behaviour is unknown.
