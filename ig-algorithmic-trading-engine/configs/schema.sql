-- PostgreSQL / SQLite compatible schema for IG Algorithmic Trading Engine
-- Timestamps stored as UTC ISO-8601 strings; monetary values stored as exact decimal strings.

CREATE TABLE IF NOT EXISTS engine_sessions (
    session_id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    auth_mode TEXT NOT NULL,
    environment TEXT NOT NULL,
    base_url TEXT NOT NULL,
    issued_at_utc TEXT NOT NULL,
    expires_at_utc TEXT NOT NULL,
    status TEXT NOT NULL,
    correlation_id TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS order_intents (
    intent_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    action TEXT NOT NULL,
    epic TEXT NOT NULL,
    direction TEXT NOT NULL,
    size TEXT NOT NULL,
    order_type TEXT NOT NULL,
    stop_level TEXT,
    stop_distance TEXT,
    limit_level TEXT,
    limit_distance TEXT,
    guaranteed_stop INTEGER NOT NULL DEFAULT 0,
    target_deal_id TEXT,
    deal_reference TEXT,
    decision TEXT NOT NULL,
    rejection_reasons_json TEXT NOT NULL,
    created_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deal_confirmations (
    deal_reference TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    deal_id TEXT,
    epic TEXT NOT NULL,
    direction TEXT NOT NULL,
    deal_status TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL,
    size TEXT NOT NULL,
    level TEXT,
    stop_level TEXT,
    limit_level TEXT,
    profit TEXT,
    profit_currency TEXT,
    affected_deals_json TEXT NOT NULL,
    confirmed_at_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS positions (
    deal_id TEXT PRIMARY KEY,
    deal_reference TEXT NOT NULL,
    epic TEXT NOT NULL,
    product_type TEXT NOT NULL,
    direction TEXT NOT NULL,
    size TEXT NOT NULL,
    open_level TEXT NOT NULL,
    stop_level TEXT,
    limit_level TEXT,
    currency TEXT NOT NULL,
    notional_gbp TEXT NOT NULL,
    margin_gbp TEXT NOT NULL,
    stop_risk_gbp TEXT,
    status TEXT NOT NULL,
    opened_at_utc TEXT NOT NULL,
    closed_at_utc TEXT,
    realized_pnl_gbp TEXT
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    event_type TEXT NOT NULL,
    timestamp_utc TEXT NOT NULL,
    payload_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_audit_correlation ON audit_events (correlation_id);
CREATE INDEX IF NOT EXISTS idx_intents_deal_ref ON order_intents (deal_reference);
CREATE INDEX IF NOT EXISTS idx_positions_epic_status ON positions (epic, status);
