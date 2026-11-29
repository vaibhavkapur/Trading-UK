-- Reference PostgreSQL schema corresponding to the default SQLite persistent store.
-- Use this schema when deploying with PostgreSQL (see docker-compose.yml).

CREATE TABLE IF NOT EXISTS fix_sessions (
    session_id TEXT PRIMARY KEY,
    begin_string TEXT NOT NULL,
    sender_comp_id TEXT NOT NULL,
    target_comp_id TEXT NOT NULL,
    next_in_seq BIGINT NOT NULL CHECK (next_in_seq >= 1),
    next_out_seq BIGINT NOT NULL CHECK (next_out_seq >= 1),
    config_version TEXT NOT NULL,
    created_utc TIMESTAMPTZ NOT NULL,
    updated_utc TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS fix_messages (
    session_id TEXT NOT NULL REFERENCES fix_sessions(session_id),
    direction TEXT NOT NULL CHECK (direction IN ('IN', 'OUT')),
    msg_seq_num BIGINT NOT NULL CHECK (msg_seq_num >= 1),
    msg_type TEXT NOT NULL,
    sending_time TEXT NOT NULL,
    poss_dup BOOLEAN NOT NULL DEFAULT FALSE,
    correlation_id TEXT,
    raw_message TEXT NOT NULL,
    recorded_utc TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (session_id, direction, msg_seq_num)
);

CREATE TABLE IF NOT EXISTS oms_orders (
    cl_ord_id TEXT PRIMARY KEY,
    orig_cl_ord_id TEXT,
    order_id TEXT,
    correlation_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    account TEXT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    ord_type TEXT NOT NULL,
    currency TEXT NOT NULL,
    order_qty NUMERIC(18, 6) NOT NULL,
    price NUMERIC(18, 6),
    cum_qty NUMERIC(18, 6) NOT NULL DEFAULT 0,
    leaves_qty NUMERIC(18, 6) NOT NULL,
    avg_px NUMERIC(18, 6) NOT NULL DEFAULT 0,
    ord_status TEXT NOT NULL,
    last_exec_id TEXT,
    reject_reason TEXT,
    config_version TEXT NOT NULL,
    created_utc TIMESTAMPTZ NOT NULL,
    updated_utc TIMESTAMPTZ NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_oms_orders_order_id ON oms_orders(order_id);
CREATE INDEX IF NOT EXISTS idx_oms_orders_correlation_id ON oms_orders(correlation_id);

CREATE TABLE IF NOT EXISTS oms_executions (
    session_id TEXT NOT NULL,
    exec_id TEXT NOT NULL,
    cl_ord_id TEXT NOT NULL REFERENCES oms_orders(cl_ord_id),
    order_id TEXT NOT NULL,
    exec_type TEXT NOT NULL,
    ord_status TEXT NOT NULL,
    last_qty NUMERIC(18, 6) NOT NULL DEFAULT 0,
    last_px NUMERIC(18, 6) NOT NULL DEFAULT 0,
    cum_qty NUMERIC(18, 6) NOT NULL DEFAULT 0,
    leaves_qty NUMERIC(18, 6) NOT NULL DEFAULT 0,
    avg_px NUMERIC(18, 6) NOT NULL DEFAULT 0,
    poss_dup BOOLEAN NOT NULL DEFAULT FALSE,
    recorded_utc TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (session_id, exec_id)
);

CREATE TABLE IF NOT EXISTS audit_events (
    event_id BIGSERIAL PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    session_id TEXT,
    event_type TEXT NOT NULL,
    config_version TEXT NOT NULL,
    payload_json JSONB NOT NULL,
    outcome TEXT NOT NULL,
    recorded_utc TIMESTAMPTZ NOT NULL
);
