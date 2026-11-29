"""SQLite persistence and structured audit trail (PostgreSQL-compatible DDL)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Optional

from .types import (
    AffectedDeal,
    AuditEvent,
    DealConfirmation,
    DealStatus,
    Direction,
    OrderAction,
    OrderIntent,
    OrderType,
    Position,
    PositionStatus,
    ProductType,
    RiskDecision,
    format_utc,
    parse_utc,
)


SCHEMA_SQL = """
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
"""


def _dec_str(value: Optional[Decimal]) -> Optional[str]:
    return str(value) if value is not None else None


def _parse_opt_dec(value: Optional[str]) -> Optional[Decimal]:
    return Decimal(value) if value is not None else None


class ExecutionStore:
    """SQLite-backed execution, position, confirmation, and audit store."""

    def __init__(self, db_path: str = ":memory:") -> None:
        self.db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def record_session(
        self,
        session_id: str,
        account_id: str,
        auth_mode: str,
        environment: str,
        base_url: str,
        issued_at_utc: str,
        expires_at_utc: str,
        status: str,
        correlation_id: str,
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO engine_sessions (
                session_id, account_id, auth_mode, environment, base_url,
                issued_at_utc, expires_at_utc, status, correlation_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                session_id,
                account_id,
                auth_mode,
                environment,
                base_url,
                issued_at_utc,
                expires_at_utc,
                status,
                correlation_id,
            ),
        )
        self._conn.commit()

    def record_intent(
        self,
        intent: OrderIntent,
        config_version: str,
        decision: RiskDecision,
        deal_reference: Optional[str] = None,
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO order_intents (
                intent_id, correlation_id, config_version, action, epic, direction,
                size, order_type, stop_level, stop_distance, limit_level, limit_distance,
                guaranteed_stop, target_deal_id, deal_reference, decision,
                rejection_reasons_json, created_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                intent.intent_id,
                intent.correlation_id,
                config_version,
                intent.action.value,
                intent.epic,
                intent.direction.value,
                str(intent.size),
                intent.order_type.value,
                _dec_str(decision.resolved_stop_level or intent.stop_level),
                _dec_str(intent.stop_distance),
                _dec_str(decision.resolved_limit_level or intent.limit_level),
                _dec_str(intent.limit_distance),
                1 if intent.guaranteed_stop else 0,
                intent.target_deal_id,
                deal_reference,
                "APPROVED" if decision.approved else "REJECTED",
                json.dumps(decision.reasons),
                format_utc(intent.created_at_utc),
            ),
        )
        self._conn.commit()

    def record_confirmation(
        self, confirmation: DealConfirmation, correlation_id: str
    ) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO deal_confirmations (
                deal_reference, correlation_id, deal_id, epic, direction,
                deal_status, status, reason, size, level, stop_level, limit_level,
                profit, profit_currency, affected_deals_json, confirmed_at_utc
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                confirmation.deal_reference,
                correlation_id,
                confirmation.deal_id,
                confirmation.epic,
                confirmation.direction.value,
                confirmation.deal_status.value,
                confirmation.status,
                confirmation.reason,
                str(confirmation.size),
                _dec_str(confirmation.level),
                _dec_str(confirmation.stop_level),
                _dec_str(confirmation.limit_level),
                _dec_str(confirmation.profit),
                confirmation.profit_currency,
                json.dumps([asdict(a) for a in confirmation.affected_deals]),
                format_utc(confirmation.confirmed_at_utc),
            ),
        )
        self._conn.commit()

    def save_position(self, position: Position) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO positions (
                deal_id, deal_reference, epic, product_type, direction, size,
                open_level, stop_level, limit_level, currency, notional_gbp,
                margin_gbp, stop_risk_gbp, status, opened_at_utc, closed_at_utc,
                realized_pnl_gbp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                position.deal_id,
                position.deal_reference,
                position.epic,
                position.product_type.value,
                position.direction.value,
                str(position.size),
                str(position.open_level),
                _dec_str(position.stop_level),
                _dec_str(position.limit_level),
                position.currency,
                str(position.notional_gbp),
                str(position.margin_gbp),
                _dec_str(position.stop_risk_gbp),
                position.status.value,
                format_utc(position.opened_at_utc),
                format_utc(position.closed_at_utc) if position.closed_at_utc else None,
                _dec_str(position.realized_pnl_gbp),
            ),
        )
        self._conn.commit()

    def get_position(self, deal_id: str) -> Optional[Position]:
        row = self._conn.execute(
            "SELECT * FROM positions WHERE deal_id = ?", (deal_id,)
        ).fetchone()
        return self._row_to_position(row) if row else None

    def list_positions(self, status: Optional[PositionStatus] = None) -> List[Position]:
        if status is None:
            rows = self._conn.execute(
                "SELECT * FROM positions ORDER BY opened_at_utc ASC, deal_id ASC"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM positions WHERE status = ? ORDER BY opened_at_utc ASC, deal_id ASC",
                (status.value,),
            ).fetchall()
        return [self._row_to_position(r) for r in rows]

    def get_confirmation(self, deal_reference: str) -> Optional[DealConfirmation]:
        row = self._conn.execute(
            "SELECT * FROM deal_confirmations WHERE deal_reference = ?", (deal_reference,)
        ).fetchone()
        if row is None:
            return None
        affected = [
            AffectedDeal(deal_id=a["deal_id"], status=a["status"])
            for a in json.loads(row["affected_deals_json"])
        ]
        return DealConfirmation(
            deal_reference=row["deal_reference"],
            deal_id=row["deal_id"],
            epic=row["epic"],
            direction=Direction(row["direction"]),
            deal_status=DealStatus(row["deal_status"]),
            status=row["status"],
            reason=row["reason"],
            size=Decimal(row["size"]),
            level=_parse_opt_dec(row["level"]),
            stop_level=_parse_opt_dec(row["stop_level"]),
            limit_level=_parse_opt_dec(row["limit_level"]),
            profit=_parse_opt_dec(row["profit"]),
            profit_currency=row["profit_currency"],
            affected_deals=affected,
            confirmed_at_utc=parse_utc(row["confirmed_at_utc"]),
        )

    def append_audit(
        self,
        correlation_id: str,
        config_version: str,
        event_type: str,
        timestamp_utc: str,
        payload: Dict[str, Any],
    ) -> AuditEvent:
        event_id = f"evt-{uuid.uuid4().hex[:12]}"
        self._conn.execute(
            """
            INSERT INTO audit_events (
                event_id, correlation_id, config_version, event_type, timestamp_utc, payload_json
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                correlation_id,
                config_version,
                event_type,
                timestamp_utc,
                json.dumps(payload, default=str, sort_keys=True),
            ),
        )
        self._conn.commit()
        return AuditEvent(
            event_id=event_id,
            correlation_id=correlation_id,
            config_version=config_version,
            event_type=event_type,
            timestamp_utc=parse_utc(timestamp_utc),
            payload=payload,
        )

    def list_audit_events(self, correlation_id: Optional[str] = None) -> List[Dict[str, Any]]:
        if correlation_id:
            rows = self._conn.execute(
                "SELECT * FROM audit_events WHERE correlation_id = ? ORDER BY rowid ASC",
                (correlation_id,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM audit_events ORDER BY rowid ASC"
            ).fetchall()
        return [
            {
                "event_id": r["event_id"],
                "correlation_id": r["correlation_id"],
                "config_version": r["config_version"],
                "event_type": r["event_type"],
                "timestamp_utc": r["timestamp_utc"],
                "payload": json.loads(r["payload_json"]),
            }
            for r in rows
        ]

    def export_trace(self) -> Dict[str, Any]:
        intents = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM order_intents ORDER BY rowid ASC"
            ).fetchall()
        ]
        confirmations = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM deal_confirmations ORDER BY rowid ASC"
            ).fetchall()
        ]
        positions = [
            dict(r)
            for r in self._conn.execute(
                "SELECT * FROM positions ORDER BY rowid ASC"
            ).fetchall()
        ]
        return {
            "order_intents": intents,
            "deal_confirmations": confirmations,
            "positions": positions,
            "audit_events": self.list_audit_events(),
        }

    @staticmethod
    def _row_to_position(row: sqlite3.Row) -> Position:
        return Position(
            deal_id=row["deal_id"],
            deal_reference=row["deal_reference"],
            epic=row["epic"],
            product_type=ProductType(row["product_type"]),
            direction=Direction(row["direction"]),
            size=Decimal(row["size"]),
            open_level=Decimal(row["open_level"]),
            stop_level=_parse_opt_dec(row["stop_level"]),
            limit_level=_parse_opt_dec(row["limit_level"]),
            currency=row["currency"],
            notional_gbp=Decimal(row["notional_gbp"]),
            margin_gbp=Decimal(row["margin_gbp"]),
            stop_risk_gbp=_parse_opt_dec(row["stop_risk_gbp"]),
            status=PositionStatus(row["status"]),
            opened_at_utc=parse_utc(row["opened_at_utc"]),
            closed_at_utc=parse_utc(row["closed_at_utc"]) if row["closed_at_utc"] else None,
            realized_pnl_gbp=_parse_opt_dec(row["realized_pnl_gbp"]),
        )
