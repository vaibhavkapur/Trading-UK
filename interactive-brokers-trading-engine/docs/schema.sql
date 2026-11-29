-- Optional PostgreSQL schema for persistent execution journaling and reconciliation.
-- Default offline runs use an identical embedded SQLite schema with zero external dependencies.

CREATE TABLE IF NOT EXISTS audit_events (
    id BIGSERIAL PRIMARY KEY,
    timestamp TIMESTAMPTZ NOT NULL,
    correlation_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload_json JSONB NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_events_corr ON audit_events (correlation_id);
CREATE INDEX IF NOT EXISTS idx_audit_events_type ON audit_events (event_type);

CREATE TABLE IF NOT EXISTS executions (
    exec_id TEXT PRIMARY KEY,
    order_id INTEGER NOT NULL,
    perm_id BIGINT NOT NULL,
    con_id BIGINT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    shares NUMERIC(18, 6) NOT NULL,
    price_quote NUMERIC(18, 6) NOT NULL,
    price_settlement NUMERIC(18, 6) NOT NULL,
    quote_currency TEXT NOT NULL,
    settlement_currency TEXT NOT NULL,
    commission NUMERIC(18, 2) NOT NULL,
    tax NUMERIC(18, 2) NOT NULL,
    commission_currency TEXT NOT NULL,
    order_ref TEXT NOT NULL,
    timestamp TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS order_snapshots (
    intent_id TEXT PRIMARY KEY,
    order_id INTEGER,
    correlation_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    status TEXT NOT NULL,
    filled_qty NUMERIC(18, 6) NOT NULL,
    remaining_qty NUMERIC(18, 6) NOT NULL,
    cancelled_qty NUMERIC(18, 6) NOT NULL,
    payload_json JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS reconciliations (
    id BIGSERIAL PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    timestamp TIMESTAMPTZ NOT NULL,
    matched BOOLEAN NOT NULL,
    payload_json JSONB NOT NULL
);
