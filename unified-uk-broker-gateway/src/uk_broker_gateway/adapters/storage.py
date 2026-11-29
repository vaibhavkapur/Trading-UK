"""SQLite persistence for orders, fills, idempotency ledger, transactional outbox, and audit log.

Also redacts any accidental secret-like keys before persisting audit entries.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import hashlib
import json
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

from ..clock import format_utc, parse_utc
from ..domain.models import (
    AccountType,
    AssetClass,
    AuditRecord,
    BrokerId,
    CanonicalOrder,
    Fill,
    OrderSide,
    OrderState,
    OrderType,
    OutboxEntry,
    OutboxStatus,
    ProductClass,
    TimeInForce,
)
from ..domain.money import CurrencyCode

SECRET_KEY_MARKERS = ("token", "secret", "password", "api_key", "apikey", "authorization", "credential")


def redact_secrets(obj: Any) -> Any:
    """Recursively redact values whose keys look like credentials or tokens."""
    if isinstance(obj, dict):
        sanitized: Dict[str, Any] = {}
        for k, v in obj.items():
            key_lower = str(k).lower()
            if any(marker in key_lower for marker in SECRET_KEY_MARKERS) and key_lower not in {
                "credential_ttl_seconds",
                "credential_env",
                "credential_valid",
                "credentials_checked",
            }:
                sanitized[k] = "***REDACTED***"
            else:
                sanitized[k] = redact_secrets(v)
        return sanitized
    if isinstance(obj, list):
        return [redact_secrets(x) for x in obj]
    return obj


def compute_payload_hash(payload: Dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class IdempotencyRecord:
    client_id: str
    idempotency_key: str
    payload_hash: str
    order_id: str
    created_at_utc: datetime


class GatewayStore:
    """SQLite-backed transactional gateway store (PostgreSQL schema mirrored in docs/schema.sql)."""

    def __init__(self, sqlite_path: str = ":memory:") -> None:
        self._conn = sqlite3.connect(sqlite_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS idempotency_ledger (
                client_id TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                payload_hash TEXT NOT NULL,
                order_id TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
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
                quantity TEXT NOT NULL,
                order_type TEXT NOT NULL,
                time_in_force TEXT NOT NULL,
                limit_price TEXT,
                stop_price TEXT,
                quote_currency TEXT NOT NULL,
                settlement_currency TEXT NOT NULL,
                short_sale INTEGER NOT NULL,
                guaranteed_stop INTEGER NOT NULL,
                broker_order_id TEXT,
                filled_quantity TEXT NOT NULL,
                average_fill_price TEXT,
                state TEXT NOT NULL,
                rejection_reason TEXT,
                state_history_json TEXT NOT NULL,
                created_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS fills (
                fill_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                broker TEXT NOT NULL,
                broker_exec_id TEXT NOT NULL,
                canonical_symbol TEXT NOT NULL,
                product_class TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity TEXT NOT NULL,
                price TEXT NOT NULL,
                price_currency TEXT NOT NULL,
                settlement_currency TEXT NOT NULL,
                gross_notional_settlement TEXT NOT NULL,
                commission TEXT NOT NULL,
                stamp_duty TEXT NOT NULL,
                fx_fee TEXT NOT NULL,
                financing_fee TEXT NOT NULL,
                executed_at_utc TEXT NOT NULL,
                UNIQUE (broker, broker_exec_id)
            );

            CREATE TABLE IF NOT EXISTS outbox (
                outbox_id TEXT PRIMARY KEY,
                order_id TEXT NOT NULL,
                broker TEXT NOT NULL,
                idempotency_key TEXT NOT NULL,
                correlation_id TEXT NOT NULL,
                status TEXT NOT NULL,
                attempts INTEGER NOT NULL,
                last_error TEXT,
                created_at_utc TEXT NOT NULL,
                updated_at_utc TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                audit_id TEXT PRIMARY KEY,
                timestamp_utc TEXT NOT NULL,
                correlation_id TEXT NOT NULL,
                config_version TEXT NOT NULL,
                event_type TEXT NOT NULL,
                broker TEXT,
                order_id TEXT,
                idempotency_key TEXT,
                outcome TEXT NOT NULL,
                details_json TEXT NOT NULL
            );
            """
        )
        self._conn.commit()

    # ---- Idempotency Ledger ----

    def get_idempotency(self, client_id: str, idempotency_key: str) -> Optional[IdempotencyRecord]:
        row = self._conn.execute(
            "SELECT * FROM idempotency_ledger WHERE client_id = ? AND idempotency_key = ?",
            (client_id, idempotency_key),
        ).fetchone()
        if row is None:
            return None
        return IdempotencyRecord(
            client_id=row["client_id"],
            idempotency_key=row["idempotency_key"],
            payload_hash=row["payload_hash"],
            order_id=row["order_id"],
            created_at_utc=parse_utc(row["created_at_utc"]),
        )

    def create_order_with_outbox(
        self,
        *,
        order: CanonicalOrder,
        payload_hash: str,
        outbox: OutboxEntry,
    ) -> None:
        """Atomically persist idempotency key, canonical order, and pending outbox entry."""
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO idempotency_ledger (client_id, idempotency_key, payload_hash, order_id, created_at_utc)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    order.client_id,
                    order.idempotency_key,
                    payload_hash,
                    order.order_id,
                    format_utc(order.created_at_utc),
                ),
            )
            self._upsert_order_no_commit(order)
            self._upsert_outbox_no_commit(outbox)

    # ---- Orders ----

    def save_order(self, order: CanonicalOrder) -> None:
        with self._conn:
            self._upsert_order_no_commit(order)

    def _upsert_order_no_commit(self, order: CanonicalOrder) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO orders (
                order_id, client_id, idempotency_key, correlation_id, config_version,
                broker, account_id, account_type, canonical_symbol, broker_native_instrument_id,
                product_class, asset_class, side, quantity, order_type, time_in_force,
                limit_price, stop_price, quote_currency, settlement_currency,
                short_sale, guaranteed_stop, broker_order_id, filled_quantity,
                average_fill_price, state, rejection_reason, state_history_json,
                created_at_utc, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                order.order_id,
                order.client_id,
                order.idempotency_key,
                order.correlation_id,
                order.config_version,
                order.broker.value,
                order.account_id,
                order.account_type.value,
                order.canonical_symbol,
                order.broker_native_instrument_id,
                order.product_class.value,
                order.asset_class.value,
                order.side.value,
                format(order.quantity, "f"),
                order.order_type.value,
                order.time_in_force.value,
                format(order.limit_price, "f") if order.limit_price is not None else None,
                format(order.stop_price, "f") if order.stop_price is not None else None,
                order.quote_currency.value,
                order.settlement_currency.value,
                1 if order.short_sale else 0,
                1 if order.guaranteed_stop else 0,
                order.broker_order_id,
                format(order.filled_quantity, "f"),
                format(order.average_fill_price, "f") if order.average_fill_price is not None else None,
                order.state.value,
                order.rejection_reason,
                json.dumps(order.state_history),
                format_utc(order.created_at_utc),
                format_utc(order.updated_at_utc),
            ),
        )

    def get_order(self, order_id: str) -> Optional[CanonicalOrder]:
        row = self._conn.execute("SELECT * FROM orders WHERE order_id = ?", (order_id,)).fetchone()
        return self._row_to_order(row) if row is not None else None

    def list_orders(
        self,
        *,
        broker: Optional[BrokerId] = None,
        state: Optional[OrderState] = None,
    ) -> List[CanonicalOrder]:
        sql = "SELECT * FROM orders WHERE 1=1"
        params: List[Any] = []
        if broker is not None:
            sql += " AND broker = ?"
            params.append(broker.value)
        if state is not None:
            sql += " AND state = ?"
            params.append(state.value)
        sql += " ORDER BY created_at_utc ASC, order_id ASC"
        rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_order(r) for r in rows]

    def _row_to_order(self, row: sqlite3.Row) -> CanonicalOrder:
        return CanonicalOrder(
            order_id=row["order_id"],
            client_id=row["client_id"],
            idempotency_key=row["idempotency_key"],
            correlation_id=row["correlation_id"],
            config_version=row["config_version"],
            broker=BrokerId(row["broker"]),
            account_id=row["account_id"],
            account_type=AccountType(row["account_type"]),
            canonical_symbol=row["canonical_symbol"],
            broker_native_instrument_id=row["broker_native_instrument_id"],
            product_class=ProductClass(row["product_class"]),
            asset_class=AssetClass(row["asset_class"]),
            side=OrderSide(row["side"]),
            quantity=Decimal(row["quantity"]),
            order_type=OrderType(row["order_type"]),
            time_in_force=TimeInForce(row["time_in_force"]),
            limit_price=Decimal(row["limit_price"]) if row["limit_price"] is not None else None,
            stop_price=Decimal(row["stop_price"]) if row["stop_price"] is not None else None,
            quote_currency=CurrencyCode(row["quote_currency"]),
            settlement_currency=CurrencyCode(row["settlement_currency"]),
            short_sale=bool(row["short_sale"]),
            guaranteed_stop=bool(row["guaranteed_stop"]),
            broker_order_id=row["broker_order_id"],
            filled_quantity=Decimal(row["filled_quantity"]),
            average_fill_price=(
                Decimal(row["average_fill_price"]) if row["average_fill_price"] is not None else None
            ),
            state=OrderState(row["state"]),
            rejection_reason=row["rejection_reason"],
            state_history=json.loads(row["state_history_json"]),
            created_at_utc=parse_utc(row["created_at_utc"]),
            updated_at_utc=parse_utc(row["updated_at_utc"]),
        )

    # ---- Fills (Deduplicated by (broker, broker_exec_id)) ----

    def record_fill(self, fill: Fill) -> bool:
        """Insert fill; returns True if newly inserted, False if suppressed as duplicate."""
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT OR IGNORE INTO fills (
                    fill_id, order_id, broker, broker_exec_id, canonical_symbol,
                    product_class, side, quantity, price, price_currency,
                    settlement_currency, gross_notional_settlement, commission,
                    stamp_duty, fx_fee, financing_fee, executed_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    fill.fill_id,
                    fill.order_id,
                    fill.broker.value,
                    fill.broker_exec_id,
                    fill.canonical_symbol,
                    fill.product_class.value,
                    fill.side.value,
                    format(fill.quantity, "f"),
                    format(fill.price, "f"),
                    fill.price_currency.value,
                    fill.settlement_currency.value,
                    format(fill.gross_notional_settlement, "f"),
                    format(fill.commission, "f"),
                    format(fill.stamp_duty, "f"),
                    format(fill.fx_fee, "f"),
                    format(fill.financing_fee, "f"),
                    format_utc(fill.executed_at_utc),
                ),
            )
            return cursor.rowcount > 0

    def list_fills(self, *, order_id: Optional[str] = None, broker: Optional[BrokerId] = None) -> List[Fill]:
        sql = "SELECT * FROM fills WHERE 1=1"
        params: List[Any] = []
        if order_id is not None:
            sql += " AND order_id = ?"
            params.append(order_id)
        if broker is not None:
            sql += " AND broker = ?"
            params.append(broker.value)
        sql += " ORDER BY executed_at_utc ASC, fill_id ASC"
        rows = self._conn.execute(sql, params).fetchall()
        return [
            Fill(
                fill_id=r["fill_id"],
                order_id=r["order_id"],
                broker=BrokerId(r["broker"]),
                broker_exec_id=r["broker_exec_id"],
                canonical_symbol=r["canonical_symbol"],
                product_class=ProductClass(r["product_class"]),
                side=OrderSide(r["side"]),
                quantity=Decimal(r["quantity"]),
                price=Decimal(r["price"]),
                price_currency=CurrencyCode(r["price_currency"]),
                settlement_currency=CurrencyCode(r["settlement_currency"]),
                gross_notional_settlement=Decimal(r["gross_notional_settlement"]),
                commission=Decimal(r["commission"]),
                stamp_duty=Decimal(r["stamp_duty"]),
                fx_fee=Decimal(r["fx_fee"]),
                financing_fee=Decimal(r["financing_fee"]),
                executed_at_utc=parse_utc(r["executed_at_utc"]),
            )
            for r in rows
        ]

    # ---- Outbox ----

    def save_outbox(self, entry: OutboxEntry) -> None:
        with self._conn:
            self._upsert_outbox_no_commit(entry)

    def _upsert_outbox_no_commit(self, entry: OutboxEntry) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO outbox (
                outbox_id, order_id, broker, idempotency_key, correlation_id,
                status, attempts, last_error, created_at_utc, updated_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.outbox_id,
                entry.order_id,
                entry.broker.value,
                entry.idempotency_key,
                entry.correlation_id,
                entry.status.value,
                entry.attempts,
                entry.last_error,
                format_utc(entry.created_at_utc),
                format_utc(entry.updated_at_utc),
            ),
        )

    def get_outbox_for_order(self, order_id: str) -> Optional[OutboxEntry]:
        row = self._conn.execute("SELECT * FROM outbox WHERE order_id = ?", (order_id,)).fetchone()
        if row is None:
            return None
        return OutboxEntry(
            outbox_id=row["outbox_id"],
            order_id=row["order_id"],
            broker=BrokerId(row["broker"]),
            idempotency_key=row["idempotency_key"],
            correlation_id=row["correlation_id"],
            status=OutboxStatus(row["status"]),
            attempts=int(row["attempts"]),
            last_error=row["last_error"],
            created_at_utc=parse_utc(row["created_at_utc"]),
            updated_at_utc=parse_utc(row["updated_at_utc"]),
        )

    def list_outbox(self) -> List[OutboxEntry]:
        rows = self._conn.execute("SELECT * FROM outbox ORDER BY created_at_utc ASC").fetchall()
        return [
            OutboxEntry(
                outbox_id=r["outbox_id"],
                order_id=r["order_id"],
                broker=BrokerId(r["broker"]),
                idempotency_key=r["idempotency_key"],
                correlation_id=r["correlation_id"],
                status=OutboxStatus(r["status"]),
                attempts=int(r["attempts"]),
                last_error=r["last_error"],
                created_at_utc=parse_utc(r["created_at_utc"]),
                updated_at_utc=parse_utc(r["updated_at_utc"]),
            )
            for r in rows
        ]

    # ---- Audit Log ----

    def append_audit(self, record: AuditRecord) -> None:
        clean_details = redact_secrets(record.details)
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO audit_log (
                    audit_id, timestamp_utc, correlation_id, config_version,
                    event_type, broker, order_id, idempotency_key, outcome, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.audit_id,
                    format_utc(record.timestamp_utc),
                    record.correlation_id,
                    record.config_version,
                    record.event_type,
                    record.broker.value if record.broker else None,
                    record.order_id,
                    record.idempotency_key,
                    record.outcome,
                    json.dumps(clean_details, sort_keys=True),
                ),
            )

    def list_audit(
        self,
        *,
        correlation_id: Optional[str] = None,
        broker: Optional[BrokerId] = None,
        limit: int = 200,
    ) -> List[AuditRecord]:
        sql = "SELECT * FROM audit_log WHERE 1=1"
        params: List[Any] = []
        if correlation_id is not None:
            sql += " AND correlation_id = ?"
            params.append(correlation_id)
        if broker is not None:
            sql += " AND broker = ?"
            params.append(broker.value)
        sql += " ORDER BY timestamp_utc ASC, audit_id ASC LIMIT ?"
        params.append(limit)
        rows = self._conn.execute(sql, params).fetchall()
        return [
            AuditRecord(
                audit_id=r["audit_id"],
                timestamp_utc=parse_utc(r["timestamp_utc"]),
                correlation_id=r["correlation_id"],
                config_version=r["config_version"],
                event_type=r["event_type"],
                broker=BrokerId(r["broker"]) if r["broker"] else None,
                order_id=r["order_id"],
                idempotency_key=r["idempotency_key"],
                outcome=r["outcome"],
                details=json.loads(r["details_json"]),
            )
            for r in rows
        ]
