"""Persistence adapters: In-Memory, SQLite (offline default), and PostgreSQL schema/adapter."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Dict, List, Optional

from saxo_engine.domain.models import (
    FillRecord,
    InstrumentKey,
    OrderDuration,
    OrderRecord,
    OrderSide,
    OrderStatus,
    OrderType,
)
from saxo_engine.domain.money import (
    format_utc_timestamp,
    parse_utc_timestamp,
    to_decimal,
)

POSTGRES_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS saxo_orders (
    external_reference TEXT PRIMARY KEY,
    correlation_id TEXT NOT NULL,
    broker_order_id TEXT,
    account_key TEXT NOT NULL,
    uic INTEGER NOT NULL,
    asset_type TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity NUMERIC(24, 8) NOT NULL,
    filled_quantity NUMERIC(24, 8) NOT NULL DEFAULT 0,
    order_type TEXT NOT NULL,
    duration TEXT NOT NULL,
    limit_price NUMERIC(24, 8),
    stop_price NUMERIC(24, 8),
    average_fill_price NUMERIC(24, 8),
    status TEXT NOT NULL,
    rejection_reason TEXT,
    requires_reconciliation BOOLEAN NOT NULL DEFAULT FALSE,
    mapped_payload_json JSONB,
    created_at_utc TIMESTAMPTZ NOT NULL,
    updated_at_utc TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS saxo_fills (
    fill_id TEXT PRIMARY KEY,
    broker_order_id TEXT NOT NULL,
    external_reference TEXT NOT NULL REFERENCES saxo_orders(external_reference),
    account_key TEXT NOT NULL,
    uic INTEGER NOT NULL,
    asset_type TEXT NOT NULL,
    side TEXT NOT NULL,
    quantity NUMERIC(24, 8) NOT NULL,
    price NUMERIC(24, 8) NOT NULL,
    currency TEXT NOT NULL,
    commission_gbp NUMERIC(18, 4) NOT NULL,
    executed_at_utc TIMESTAMPTZ NOT NULL
);
"""


class InMemoryStateStore:
    """Thread-local / single-process in-memory OMS ledger for unit tests."""

    def __init__(self) -> None:
        self._orders: Dict[str, OrderRecord] = {}
        self._fills: Dict[str, FillRecord] = {}

    def save_order(self, order: OrderRecord) -> None:
        self._orders[order.external_reference] = order

    def get_order_by_external_ref(self, external_reference: str) -> Optional[OrderRecord]:
        return self._orders.get(external_reference)

    def list_orders(self, account_key: Optional[str] = None) -> List[OrderRecord]:
        items = list(self._orders.values())
        if account_key is not None:
            items = [o for o in items if o.account_key == account_key]
        return sorted(items, key=lambda o: (o.created_at_utc, o.external_reference))

    def save_fill(self, fill: FillRecord) -> None:
        self._fills[fill.fill_id] = fill

    def list_fills(self, account_key: Optional[str] = None) -> List[FillRecord]:
        items = list(self._fills.values())
        if account_key is not None:
            items = [f for f in items if f.account_key == account_key]
        return sorted(items, key=lambda f: (f.executed_at_utc, f.fill_id))


class SQLiteStateStore:
    """Zero-dependency local SQLite persistence store for reproducible demos."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS saxo_orders (
                    external_reference TEXT PRIMARY KEY,
                    correlation_id TEXT NOT NULL,
                    broker_order_id TEXT,
                    account_key TEXT NOT NULL,
                    uic INTEGER NOT NULL,
                    asset_type TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    filled_quantity TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    duration TEXT NOT NULL,
                    limit_price TEXT,
                    stop_price TEXT,
                    average_fill_price TEXT,
                    status TEXT NOT NULL,
                    rejection_reason TEXT,
                    requires_reconciliation INTEGER NOT NULL,
                    mapped_payload_json TEXT,
                    created_at_utc TEXT NOT NULL,
                    updated_at_utc TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS saxo_fills (
                    fill_id TEXT PRIMARY KEY,
                    broker_order_id TEXT NOT NULL,
                    external_reference TEXT NOT NULL,
                    account_key TEXT NOT NULL,
                    uic INTEGER NOT NULL,
                    asset_type TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    price TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    commission_gbp TEXT NOT NULL,
                    executed_at_utc TEXT NOT NULL
                );
                """
            )

    def save_order(self, order: OrderRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO saxo_orders (
                    external_reference, correlation_id, broker_order_id, account_key,
                    uic, asset_type, side, quantity, filled_quantity, order_type, duration,
                    limit_price, stop_price, average_fill_price, status, rejection_reason,
                    requires_reconciliation, mapped_payload_json, created_at_utc, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(external_reference) DO UPDATE SET
                    broker_order_id=excluded.broker_order_id,
                    filled_quantity=excluded.filled_quantity,
                    average_fill_price=excluded.average_fill_price,
                    status=excluded.status,
                    rejection_reason=excluded.rejection_reason,
                    requires_reconciliation=excluded.requires_reconciliation,
                    mapped_payload_json=excluded.mapped_payload_json,
                    updated_at_utc=excluded.updated_at_utc
                """,
                (
                    order.external_reference,
                    order.correlation_id,
                    order.broker_order_id,
                    order.account_key,
                    order.instrument_key.uic,
                    order.instrument_key.asset_type.value,
                    order.side.value,
                    str(order.quantity),
                    str(order.filled_quantity),
                    order.order_type.value,
                    order.duration.value,
                    str(order.limit_price) if order.limit_price is not None else None,
                    str(order.stop_price) if order.stop_price is not None else None,
                    str(order.average_fill_price) if order.average_fill_price is not None else None,
                    order.status.value,
                    order.rejection_reason,
                    1 if order.requires_reconciliation else 0,
                    json.dumps(order.mapped_payload, sort_keys=True) if order.mapped_payload else None,
                    format_utc_timestamp(order.created_at_utc),
                    format_utc_timestamp(order.updated_at_utc),
                ),
            )

    def get_order_by_external_ref(self, external_reference: str) -> Optional[OrderRecord]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM saxo_orders WHERE external_reference = ?", (external_reference,)
            ).fetchone()
        return self._row_to_order(row) if row is not None else None

    def list_orders(self, account_key: Optional[str] = None) -> List[OrderRecord]:
        with self._connect() as conn:
            if account_key is None:
                rows = conn.execute(
                    "SELECT * FROM saxo_orders ORDER BY created_at_utc, external_reference"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM saxo_orders WHERE account_key = ? ORDER BY created_at_utc, external_reference",
                    (account_key,),
                ).fetchall()
        return [self._row_to_order(r) for r in rows]

    def save_fill(self, fill: FillRecord) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO saxo_fills (
                    fill_id, broker_order_id, external_reference, account_key,
                    uic, asset_type, side, quantity, price, currency,
                    commission_gbp, executed_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fill.fill_id,
                    fill.broker_order_id,
                    fill.external_reference,
                    fill.account_key,
                    fill.instrument_key.uic,
                    fill.instrument_key.asset_type.value,
                    fill.side.value,
                    str(fill.quantity),
                    str(fill.price),
                    fill.currency,
                    str(fill.commission_gbp),
                    format_utc_timestamp(fill.executed_at_utc),
                ),
            )

    def list_fills(self, account_key: Optional[str] = None) -> List[FillRecord]:
        with self._connect() as conn:
            if account_key is None:
                rows = conn.execute(
                    "SELECT * FROM saxo_fills ORDER BY executed_at_utc, fill_id"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM saxo_fills WHERE account_key = ? ORDER BY executed_at_utc, fill_id",
                    (account_key,),
                ).fetchall()
        return [
            FillRecord(
                fill_id=r["fill_id"],
                broker_order_id=r["broker_order_id"],
                external_reference=r["external_reference"],
                account_key=r["account_key"],
                instrument_key=InstrumentKey.from_raw(int(r["uic"]), str(r["asset_type"])),
                side=OrderSide(r["side"]),
                quantity=to_decimal(r["quantity"], field_name="quantity"),
                price=to_decimal(r["price"], field_name="price"),
                currency=r["currency"],
                commission_gbp=to_decimal(r["commission_gbp"], field_name="commission_gbp"),
                executed_at_utc=parse_utc_timestamp(r["executed_at_utc"]),
            )
            for r in rows
        ]

    @staticmethod
    def _row_to_order(r: sqlite3.Row) -> OrderRecord:
        return OrderRecord(
            external_reference=r["external_reference"],
            correlation_id=r["correlation_id"],
            broker_order_id=r["broker_order_id"],
            account_key=r["account_key"],
            instrument_key=InstrumentKey.from_raw(int(r["uic"]), str(r["asset_type"])),
            side=OrderSide(r["side"]),
            quantity=to_decimal(r["quantity"], field_name="quantity"),
            filled_quantity=to_decimal(r["filled_quantity"], field_name="filled_quantity"),
            order_type=OrderType(r["order_type"]),
            duration=OrderDuration(r["duration"]),
            limit_price=to_decimal(r["limit_price"], field_name="limit_price")
            if r["limit_price"] is not None
            else None,
            stop_price=to_decimal(r["stop_price"], field_name="stop_price")
            if r["stop_price"] is not None
            else None,
            average_fill_price=to_decimal(r["average_fill_price"], field_name="average_fill_price")
            if r["average_fill_price"] is not None
            else None,
            status=OrderStatus(r["status"]),
            rejection_reason=r["rejection_reason"],
            requires_reconciliation=bool(r["requires_reconciliation"]),
            mapped_payload=json.loads(r["mapped_payload_json"])
            if r["mapped_payload_json"]
            else None,
            created_at_utc=parse_utc_timestamp(r["created_at_utc"]),
            updated_at_utc=parse_utc_timestamp(r["updated_at_utc"]),
        )


class PostgresStateStore:
    """Optional PostgreSQL persistence store (requires `psycopg` optional extra)."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def _connect(self):
        try:
            import psycopg  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Optional dependency 'psycopg' is required for PostgresStateStore. "
                "Install with: pip install -e '.[postgres]'"
            ) from exc
        return psycopg.connect(self._dsn)

    def ensure_schema(self) -> None:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(POSTGRES_SCHEMA_SQL)
            conn.commit()
