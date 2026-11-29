-- PostgreSQL 15+ production-oriented schema for Global Multi-Currency Portfolio Engine
-- Exact decimal arithmetic via NUMERIC(28, 10) and timezone-aware TIMESTAMPTZ.

CREATE TABLE IF NOT EXISTS ledger_events (
    event_id        TEXT PRIMARY KEY,
    event_type      TEXT NOT NULL,
    timestamp_utc   TIMESTAMPTZ NOT NULL,
    correlation_id  TEXT NOT NULL,
    source          TEXT NOT NULL,
    revision        INTEGER NOT NULL CHECK (revision >= 1),
    fingerprint     CHAR(64) NOT NULL,
    payload_json    JSONB NOT NULL,
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS journal_entries (
    entry_id             TEXT PRIMARY KEY,
    event_id             TEXT NOT NULL REFERENCES ledger_events(event_id),
    correlation_id       TEXT NOT NULL,
    timestamp_utc        TIMESTAMPTZ NOT NULL,
    description          TEXT NOT NULL,
    config_version       TEXT NOT NULL,
    is_settlement_entry  BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE TABLE IF NOT EXISTS journal_postings (
    posting_id  BIGSERIAL PRIMARY KEY,
    entry_id    TEXT NOT NULL REFERENCES journal_entries(entry_id),
    account     TEXT NOT NULL,
    currency    CHAR(3) NOT NULL,
    debit       NUMERIC(28, 10) NOT NULL CHECK (debit >= 0),
    credit      NUMERIC(28, 10) NOT NULL CHECK (credit >= 0),
    memo        TEXT NOT NULL DEFAULT '',
    CHECK ((debit > 0 AND credit = 0) OR (credit > 0 AND debit = 0))
);

CREATE TABLE IF NOT EXISTS fx_rate_quotes (
    quote_id    BIGSERIAL PRIMARY KEY,
    base_ccy    CHAR(3) NOT NULL,
    quote_ccy   CHAR(3) NOT NULL CHECK (base_ccy <> quote_ccy),
    rate        NUMERIC(28, 10) NOT NULL CHECK (rate > 0),
    as_of_utc   TIMESTAMPTZ NOT NULL,
    source      TEXT NOT NULL,
    revision    TEXT NOT NULL,
    licence     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nav_snapshots (
    snapshot_id     BIGSERIAL PRIMARY KEY,
    portfolio_id    TEXT NOT NULL,
    config_version  TEXT NOT NULL,
    as_of_utc       TIMESTAMPTZ NOT NULL,
    correlation_id  TEXT NOT NULL,
    base_currency   CHAR(3) NOT NULL,
    nav_base        NUMERIC(28, 10) NOT NULL,
    state_digest    CHAR(64) NOT NULL,
    snapshot_json   JSONB NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_ledger_events_ts ON ledger_events (timestamp_utc);
CREATE INDEX IF NOT EXISTS idx_journal_entries_ts ON journal_entries (timestamp_utc);
CREATE INDEX IF NOT EXISTS idx_journal_postings_entry_ccy ON journal_postings (entry_id, currency);
CREATE INDEX IF NOT EXISTS idx_fx_quotes_pair_ts ON fx_rate_quotes (base_ccy, quote_ccy, as_of_utc DESC);
CREATE INDEX IF NOT EXISTS idx_nav_snapshots_portfolio_ts ON nav_snapshots (portfolio_id, as_of_utc DESC);
