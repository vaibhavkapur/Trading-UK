-- Compatible DDL schema for SQLite (default offline store) and PostgreSQL.
-- All timestamps are stored as ISO-8601 UTC strings (or TIMESTAMPTZ in PostgreSQL deployments).
-- Monetary amounts and quantities are stored as exact decimal strings to avoid floating-point drift.

CREATE TABLE IF NOT EXISTS compliance_evaluations (
    case_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    client_order_id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    instrument TEXT NOT NULL,
    decision TEXT NOT NULL CHECK (decision IN ('PASS', 'REVIEW', 'BLOCK')),
    policy_version TEXT NOT NULL,
    policy_hash TEXT NOT NULL,
    evaluated_at_utc TEXT NOT NULL,
    order_payload_json TEXT NOT NULL,
    rule_results_json TEXT NOT NULL,
    fca_themes_json TEXT NOT NULL,
    evidence_snapshot_json TEXT NOT NULL,
    injection_detected INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_eval_client_order ON compliance_evaluations (client_order_id);
CREATE INDEX IF NOT EXISTS idx_eval_strategy ON compliance_evaluations (strategy_id);
CREATE INDEX IF NOT EXISTS idx_eval_decision ON compliance_evaluations (decision);

CREATE TABLE IF NOT EXISTS reviewer_queue (
    case_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('PENDING', 'UPHELD', 'OVERRIDDEN', 'ESCALATED', 'EVIDENCE_REQUESTED')),
    deterministic_decision TEXT NOT NULL CHECK (deterministic_decision IN ('PASS', 'REVIEW', 'BLOCK')),
    effective_decision TEXT NOT NULL CHECK (effective_decision IN ('PASS', 'REVIEW', 'BLOCK')),
    priority TEXT NOT NULL CHECK (priority IN ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')),
    created_at_utc TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL,
    assigned_reviewer TEXT,
    override_reason TEXT,
    policy_version TEXT NOT NULL,
    FOREIGN KEY (case_id) REFERENCES compliance_evaluations (case_id)
);

CREATE TABLE IF NOT EXISTS audit_history (
    audit_id TEXT PRIMARY KEY,
    case_id TEXT,
    correlation_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    reviewer_identity TEXT NOT NULL,
    previous_decision TEXT,
    new_decision TEXT,
    reason TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_case ON audit_history (case_id);
CREATE INDEX IF NOT EXISTS idx_audit_corr ON audit_history (correlation_id);

CREATE TABLE IF NOT EXISTS kill_switch_state (
    scope TEXT PRIMARY KEY,
    active INTEGER NOT NULL DEFAULT 0,
    reason TEXT NOT NULL,
    updated_by TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    updated_at_utc TEXT NOT NULL
);
