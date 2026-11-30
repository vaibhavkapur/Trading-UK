-- 0001_initial: durable workflow, execution and ledger state.
-- Portable across SQLite (default offline profile) and PostgreSQL.
-- Exact amounts are TEXT decimal strings; limit arithmetic that must be
-- evaluated atomically in SQL uses BIGINT minor units (pence).

CREATE TABLE counters (
    name  TEXT PRIMARY KEY,
    value BIGINT NOT NULL
);

CREATE TABLE events (
    event_id          TEXT PRIMARY KEY,
    event_type        TEXT NOT NULL,
    aggregate_id      TEXT NOT NULL,
    aggregate_version INTEGER NOT NULL,
    occurred_at       TEXT NOT NULL,
    recorded_at       TEXT NOT NULL,
    correlation_id    TEXT NOT NULL,
    causation_id      TEXT,
    mode              TEXT NOT NULL,
    schema_version    TEXT NOT NULL,
    payload           TEXT NOT NULL,
    UNIQUE (aggregate_id, aggregate_version)
);
CREATE INDEX events_correlation_idx ON events (correlation_id);

CREATE TABLE outbox (
    seq          BIGINT PRIMARY KEY,
    event_id     TEXT NOT NULL UNIQUE REFERENCES events (event_id),
    created_at   TEXT NOT NULL,
    published_at TEXT
);

CREATE TABLE inbox (
    consumer     TEXT NOT NULL,
    event_id     TEXT NOT NULL,
    processed_at TEXT NOT NULL,
    PRIMARY KEY (consumer, event_id)
);

CREATE TABLE documents (
    kind           TEXT NOT NULL,
    doc_id         TEXT NOT NULL,
    version        INTEGER NOT NULL,
    account_id     TEXT,
    correlation_id TEXT,
    created_at     TEXT NOT NULL,
    body           TEXT NOT NULL,
    PRIMARY KEY (kind, doc_id, version)
);
CREATE INDEX documents_correlation_idx ON documents (correlation_id);
CREATE INDEX documents_kind_idx ON documents (kind, created_at);

CREATE TABLE workflows (
    workflow_id    TEXT PRIMARY KEY,
    account_id     TEXT NOT NULL,
    portfolio_id   TEXT NOT NULL,
    state          TEXT NOT NULL,
    version        INTEGER NOT NULL,
    correlation_id TEXT NOT NULL,
    proposal_id    TEXT,
    created_by     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    body           TEXT NOT NULL
);

CREATE TABLE proposals (
    proposal_id    TEXT PRIMARY KEY,
    proposal_hash  TEXT NOT NULL,
    account_id     TEXT NOT NULL,
    portfolio_id   TEXT NOT NULL,
    proposer_id    TEXT NOT NULL,
    workflow_id    TEXT,
    status         TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    expires_at     TEXT NOT NULL,
    body           TEXT NOT NULL
);

CREATE TABLE approvals (
    approval_id         TEXT PRIMARY KEY,
    proposal_id         TEXT NOT NULL UNIQUE REFERENCES proposals (proposal_id),
    proposal_hash       TEXT NOT NULL,
    approver_id         TEXT NOT NULL,
    decision            TEXT NOT NULL,
    nonce               TEXT NOT NULL UNIQUE,
    decided_at          TEXT NOT NULL,
    expires_at          TEXT NOT NULL,
    consumed_at         TEXT,
    consumed_by_command TEXT,
    body                TEXT NOT NULL
);

CREATE TABLE execution_commands (
    command_id      TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    proposal_id     TEXT NOT NULL UNIQUE REFERENCES proposals (proposal_id),
    approval_id     TEXT NOT NULL UNIQUE REFERENCES approvals (approval_id),
    status          TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    body            TEXT NOT NULL
);

CREATE TABLE orders (
    order_id         TEXT PRIMARY KEY,
    client_order_id  TEXT NOT NULL UNIQUE,
    proposal_id      TEXT NOT NULL REFERENCES proposals (proposal_id),
    leg_id           TEXT NOT NULL,
    account_id       TEXT NOT NULL,
    portfolio_id     TEXT NOT NULL,
    status           TEXT NOT NULL,
    version          INTEGER NOT NULL,
    reconciled       INTEGER NOT NULL DEFAULT 0,
    correlation_id   TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    body             TEXT NOT NULL,
    UNIQUE (proposal_id, leg_id)
);
CREATE INDEX orders_status_idx ON orders (status);

CREATE TABLE execution_reports (
    exec_id     TEXT PRIMARY KEY,
    order_id    TEXT NOT NULL REFERENCES orders (order_id),
    sequence    INTEGER NOT NULL,
    exec_type   TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    body        TEXT NOT NULL,
    UNIQUE (order_id, sequence)
);

CREATE TABLE fills (
    fill_id     TEXT PRIMARY KEY,
    exec_id     TEXT NOT NULL UNIQUE REFERENCES execution_reports (exec_id),
    order_id    TEXT NOT NULL REFERENCES orders (order_id),
    recorded_at TEXT NOT NULL,
    body        TEXT NOT NULL
);

-- Simulated broker/venue-side record. Conceptually external to the platform:
-- it is what reconciliation queries after an ambiguous acknowledgement.
CREATE TABLE venue_sim_orders (
    client_order_id TEXT PRIMARY KEY,
    broker_id       TEXT NOT NULL,
    venue_id        TEXT NOT NULL,
    recorded_at     TEXT NOT NULL,
    reports         TEXT NOT NULL
);

CREATE TABLE journal_entries (
    entry_id       TEXT PRIMARY KEY,
    posting_id     TEXT NOT NULL UNIQUE,
    portfolio_id   TEXT NOT NULL,
    seq            BIGINT NOT NULL UNIQUE,
    effective_time TEXT NOT NULL,
    fill_ref       TEXT,
    body           TEXT NOT NULL
);
CREATE INDEX journal_portfolio_idx ON journal_entries (portfolio_id, seq);

CREATE TABLE limit_buckets (
    bucket         TEXT PRIMARY KEY,
    cap_minor      BIGINT NOT NULL,
    reserved_minor BIGINT NOT NULL DEFAULT 0,
    used_minor     BIGINT NOT NULL DEFAULT 0,
    policy_version TEXT NOT NULL,
    CHECK (cap_minor >= 0),
    CHECK (reserved_minor >= 0),
    CHECK (used_minor >= 0)
);

CREATE TABLE reservations (
    reservation_id TEXT PRIMARY KEY,
    bucket         TEXT NOT NULL REFERENCES limit_buckets (bucket),
    order_ref      TEXT NOT NULL,
    amount_minor   BIGINT NOT NULL,
    consumed_minor BIGINT NOT NULL DEFAULT 0,
    status         TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL,
    UNIQUE (bucket, order_ref),
    CHECK (amount_minor >= 0),
    CHECK (consumed_minor >= 0)
);

CREATE TABLE controls (
    name       TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    version    INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);

CREATE TABLE policy_versions (
    policy_version TEXT PRIMARY KEY,
    activated_at   TEXT NOT NULL,
    activated_by   TEXT NOT NULL,
    active         INTEGER NOT NULL,
    body           TEXT NOT NULL
);

CREATE TABLE audit_events (
    seq            BIGINT PRIMARY KEY,
    event_id       TEXT NOT NULL UNIQUE,
    correlation_id TEXT NOT NULL,
    causation_id   TEXT,
    actor          TEXT NOT NULL,
    actor_role     TEXT NOT NULL,
    action         TEXT NOT NULL,
    object_type    TEXT NOT NULL,
    object_id      TEXT NOT NULL,
    object_version INTEGER NOT NULL,
    outcome        TEXT NOT NULL,
    timestamp      TEXT NOT NULL,
    payload_hash   TEXT NOT NULL,
    payload        TEXT NOT NULL,
    prev_hash      TEXT NOT NULL,
    integrity_hash TEXT NOT NULL
);
CREATE INDEX audit_correlation_idx ON audit_events (correlation_id);
CREATE INDEX audit_object_idx ON audit_events (object_type, object_id);

CREATE TABLE surveillance_cases (
    case_id       TEXT PRIMARY KEY,
    rule_id       TEXT NOT NULL,
    evidence_hash TEXT NOT NULL,
    status        TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    body          TEXT NOT NULL,
    UNIQUE (rule_id, evidence_hash)
);

CREATE TABLE research_jobs (
    job_id       TEXT PRIMARY KEY,
    kind         TEXT NOT NULL,
    status       TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    body         TEXT NOT NULL
);

INSERT INTO counters (name, value) VALUES ('audit_seq', 0);
INSERT INTO counters (name, value) VALUES ('outbox_seq', 0);
INSERT INTO counters (name, value) VALUES ('journal_seq', 0);
INSERT INTO counters (name, value) VALUES ('clock_ticks', 0);
