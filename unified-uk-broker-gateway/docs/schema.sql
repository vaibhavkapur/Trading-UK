-- PostgreSQL schema for Unified UK Broker Gateway
-- Mirrors the embedded SQLite tables used for local offline execution.

CREATE TABLE IF NOT EXISTS idempotency_ledger (
    client_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    order_id TEXT NOT NULL,
    created_at_utc TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (client_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    client_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    broker TEXT NOT NULL,
    account_id TEXT NOT NULL,
    account_type TEXT NOT NULL,
    canonical_symbol TEXT NOT NULL,
    broker_native_instrument_id TEXT NOT NULL,
    product_class TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity NUMERIC(24, 8) NOT NULL,
    order_type TEXT NOT NULL,
    time_in_force TEXT NOT NULL,
    limit_price NUMERIC(24, 8),
    stop_price NUMERIC(24, 8),
    quote_currency TEXT NOT NULL,
    settlement_currency TEXT NOT NULL,
    short_sale BOOLEAN NOT NULL DEFAULT FALSE,
    guaranteed_stop BOOLEAN NOT NULL DEFAULT FALSE,
    broker_order_id TEXT,
    filled_quantity NUMERIC(24, 8) NOT NULL DEFAULT 0,
    average_fill_price NUMERIC(24, 8),
    state TEXT NOT NULL,
    rejection_reason TEXT,
    state_history_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at_utc TIMESTAMPTZ NOT NULL,
    updated_at_utc TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_orders_broker_state ON orders (broker, state);
CREATE INDEX IF NOT EXISTS idx_orders_correlation ON orders (correlation_id);

CREATE TABLE IF NOT EXISTS fills (
    fill_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders (order_id),
    broker TEXT NOT NULL,
    broker_exec_id TEXT NOT NULL,
    canonical_symbol TEXT NOT NULL,
    product_class TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity NUMERIC(24, 8) NOT NULL,
    price NUMERIC(24, 8) NOT NULL,
    price_currency TEXT NOT NULL,
    settlement_currency TEXT NOT NULL,
    gross_notional_settlement NUMERIC(24, 6) NOT NULL,
    commission NUMERIC(24, 6) NOT NULL DEFAULT 0,
    stamp_duty NUMERIC(24, 6) NOT NULL DEFAULT 0,
    fx_fee NUMERIC(24, 6) NOT NULL DEFAULT 0,
    financing_fee NUMERIC(24, 6) NOT NULL DEFAULT 0,
    executed_at_utc TIMESTAMPTZ NOT NULL,
    UNIQUE (broker, broker_exec_id)
);

CREATE INDEX IF NOT EXISTS idx_fills_order_id ON fills (order_id);

CREATE TABLE IF NOT EXISTS outbox (
    outbox_id TEXT PRIMARY KEY,
    order_id TEXT NOT NULL REFERENCES orders (order_id),
    broker TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    correlation_id TEXT NOT NULL,
    status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at_utc TIMESTAMPTZ NOT NULL,
    updated_at_utc TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox (status, broker);

CREATE TABLE IF NOT EXISTS audit_log (
    audit_id TEXT PRIMARY KEY,
    timestamp_utc TIMESTAMPTZ NOT NULL,
    correlation_id TEXT NOT NULL,
    config_version TEXT NOT NULL,
    event_type TEXT NOT NULL,
    broker TEXT,
    order_id TEXT,
    idempotency_key TEXT,
    outcome TEXT NOT NULL,
    details_json JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_audit_correlation ON audit_log (correlation_id);
CREATE INDEX IF NOT EXISTS idx_audit_broker_ts ON audit_log (broker, timestamp_utc DESC);
