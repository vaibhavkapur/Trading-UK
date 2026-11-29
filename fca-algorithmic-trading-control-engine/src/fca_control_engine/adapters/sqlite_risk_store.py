from __future__ import annotations

from datetime import datetime
from decimal import Decimal
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any, Dict, List, Optional, Tuple
import uuid

from fca_control_engine.domain.models import (
    CheckResult,
    EngineMode,
    ExposureReservation,
    HaltRecord,
    OrderIntent,
    PolicyVersion,
    ReservationStatus,
    format_utc,
    parse_utc,
    quantize_money,
)
from fca_control_engine.ports.interfaces import RiskStoreUnavailableError


def _gbp_to_pence(amount: Decimal) -> int:
    quantized = quantize_money(amount)
    return int((quantized * Decimal("100")).to_integral_exact())


def _pence_to_gbp(pence: int) -> Decimal:
    return (Decimal(pence) / Decimal("100")).quantize(Decimal("0.01"))


class SQLiteRiskStore:
    """Thread-safe ACID risk store backed by SQLite using BEGIN IMMEDIATE transactions.

    Guarantees that concurrent order intents cannot bypass aggregate strategy or global
    notional caps or sliding-window message rate limits. Uses exact integer minor units
    (GBP pence) in SQL aggregations to eliminate floating-point drift.
    """

    def __init__(self, db_path: str = ":memory:") -> None:
        self._db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._unavailable_fault = False
        self._conn = sqlite3.connect(
            db_path,
            timeout=30.0,
            isolation_level=None,  # Explicit BEGIN IMMEDIATE / COMMIT / ROLLBACK
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            if self._db_path != ":memory:":
                cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=FULL;")
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS reservations (
                    reservation_id TEXT PRIMARY KEY,
                    intent_id TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL UNIQUE,
                    correlation_id TEXT NOT NULL,
                    strategy_id TEXT NOT NULL,
                    instrument TEXT NOT NULL,
                    notional_pence INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    created_utc TEXT NOT NULL,
                    updated_utc TEXT NOT NULL,
                    venue_order_id TEXT,
                    notes TEXT NOT NULL DEFAULT ''
                );
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_reservations_strategy_status
                ON reservations (strategy_id, status);
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS message_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    strategy_id TEXT NOT NULL,
                    timestamp_ms INTEGER NOT NULL,
                    correlation_id TEXT NOT NULL
                );
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_message_events_ts
                ON message_events (timestamp_ms, strategy_id);
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS operational_state (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    engine_mode TEXT NOT NULL,
                    degraded_reason TEXT,
                    global_halt_json TEXT,
                    strategy_halts_json TEXT NOT NULL
                );
                """
            )
            cur.execute(
                """
                INSERT OR IGNORE INTO operational_state (id, engine_mode, degraded_reason, global_halt_json, strategy_halts_json)
                VALUES (1, 'RUNNING', NULL, NULL, '{}');
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def set_fault_mode(self, unavailable: bool) -> None:
        """Fault-injection hook simulating risk store outage."""
        with self._lock:
            self._unavailable_fault = unavailable

    def _ensure_available(self) -> None:
        if self._unavailable_fault:
            raise RiskStoreUnavailableError("Simulated risk store outage (fault injection active).")

    def check_health(self) -> bool:
        with self._lock:
            if self._unavailable_fault:
                return False
            try:
                self._conn.execute("SELECT 1;").fetchone()
                return True
            except sqlite3.Error:
                return False

    def _row_to_reservation(self, row: sqlite3.Row) -> ExposureReservation:
        return ExposureReservation(
            reservation_id=row["reservation_id"],
            intent_id=row["intent_id"],
            idempotency_key=row["idempotency_key"],
            correlation_id=row["correlation_id"],
            strategy_id=row["strategy_id"],
            instrument=row["instrument"],
            notional_gbp=_pence_to_gbp(int(row["notional_pence"])),
            status=ReservationStatus(row["status"]),
            created_utc=parse_utc(row["created_utc"]),
            updated_utc=parse_utc(row["updated_utc"]),
            venue_order_id=row["venue_order_id"],
            notes=row["notes"],
        )

    def get_reservation_by_idempotency_key(self, idempotency_key: str) -> Optional[ExposureReservation]:
        with self._lock:
            self._ensure_available()
            try:
                row = self._conn.execute(
                    "SELECT * FROM reservations WHERE idempotency_key = ?;",
                    (idempotency_key,),
                ).fetchone()
            except sqlite3.Error as exc:
                raise RiskStoreUnavailableError(f"Risk store read failed: {exc}") from exc
            return self._row_to_reservation(row) if row is not None else None

    def get_reservation(self, reservation_id: str) -> Optional[ExposureReservation]:
        with self._lock:
            self._ensure_available()
            row = self._conn.execute(
                "SELECT * FROM reservations WHERE reservation_id = ?;",
                (reservation_id,),
            ).fetchone()
            return self._row_to_reservation(row) if row is not None else None

    def record_message_attempt(
        self,
        strategy_id: str,
        correlation_id: str,
        policy: PolicyVersion,
        now_utc: datetime,
    ) -> CheckResult:
        """Record a message attempt and verify sliding-window rate limits (even for stateless rejections)."""
        with self._lock:
            self._ensure_available()
            now_ms = int(now_utc.timestamp() * 1000)
            cutoff_ms = now_ms - (policy.rate_limit_window_seconds * 1000)
            strategy_limits = policy.strategy_limits.get(strategy_id)
            cur = self._conn.cursor()
            try:
                cur.execute("BEGIN IMMEDIATE;")
                strat_count = int(
                    cur.execute(
                        "SELECT COUNT(*) FROM message_events WHERE strategy_id = ? AND timestamp_ms >= ? AND timestamp_ms <= ?;",
                        (strategy_id, cutoff_ms, now_ms),
                    ).fetchone()[0]
                )
                global_count = int(
                    cur.execute(
                        "SELECT COUNT(*) FROM message_events WHERE timestamp_ms >= ? AND timestamp_ms <= ?;",
                        (cutoff_ms, now_ms),
                    ).fetchone()[0]
                )
                cur.execute(
                    "INSERT INTO message_events (strategy_id, timestamp_ms, correlation_id) VALUES (?, ?, ?);",
                    (strategy_id, now_ms, correlation_id),
                )
                cur.execute("COMMIT;")
            except sqlite3.Error as exc:
                cur.execute("ROLLBACK;")
                raise RiskStoreUnavailableError(f"Risk store rate-check transaction failed: {exc}") from exc

            if strategy_limits is not None and strat_count >= strategy_limits.max_messages_per_window:
                return CheckResult(
                    control_id="FCA-PTC-04",
                    check_name="message_rate_limit",
                    passed=False,
                    code="STRATEGY_MESSAGE_RATE_EXCEEDED",
                    message=(
                        f"Strategy {strategy_id!r} exceeded message rate limit: "
                        f"{strat_count + 1} messages in {policy.rate_limit_window_seconds}s "
                        f"(limit={strategy_limits.max_messages_per_window})."
                    ),
                    details={
                        "strategy_window_count": strat_count + 1,
                        "strategy_limit": strategy_limits.max_messages_per_window,
                        "window_seconds": policy.rate_limit_window_seconds,
                    },
                )
            if global_count >= policy.global_max_messages_per_window:
                return CheckResult(
                    control_id="FCA-PTC-04",
                    check_name="message_rate_limit",
                    passed=False,
                    code="GLOBAL_MESSAGE_RATE_EXCEEDED",
                    message=(
                        f"Global message rate limit exceeded: {global_count + 1} messages in "
                        f"{policy.rate_limit_window_seconds}s (limit={policy.global_max_messages_per_window})."
                    ),
                    details={
                        "global_window_count": global_count + 1,
                        "global_limit": policy.global_max_messages_per_window,
                        "window_seconds": policy.rate_limit_window_seconds,
                    },
                )
            return CheckResult(
                control_id="FCA-PTC-04",
                check_name="message_rate_limit",
                passed=True,
                code="OK",
                message="Message rate within strategy and global sliding-window limits.",
                details={
                    "strategy_window_count": strat_count + 1,
                    "global_window_count": global_count + 1,
                    "window_seconds": policy.rate_limit_window_seconds,
                },
            )

    def atomic_check_and_reserve(
        self,
        intent: OrderIntent,
        notional_gbp: Decimal,
        policy: PolicyVersion,
        now_utc: datetime,
    ) -> Tuple[bool, List[CheckResult], Optional[ExposureReservation]]:
        """Atomically enforce message rate limits, strategy gross cap, and global gross cap, then reserve exposure."""
        with self._lock:
            self._ensure_available()
            strategy_limits = policy.strategy_limits.get(intent.strategy_id)
            if strategy_limits is None:
                return (
                    False,
                    [
                        CheckResult(
                            control_id="FCA-PTC-05",
                            check_name="aggregate_exposure_cap",
                            passed=False,
                            code="STRATEGY_LIMITS_MISSING",
                            message=f"No strategy limits configured for {intent.strategy_id!r}.",
                        )
                    ],
                    None,
                )

            notional_pence = _gbp_to_pence(notional_gbp)
            strat_cap_pence = _gbp_to_pence(strategy_limits.max_gross_notional_gbp)
            global_cap_pence = _gbp_to_pence(policy.global_max_gross_notional_gbp)
            now_ms = int(now_utc.timestamp() * 1000)
            cutoff_ms = now_ms - (policy.rate_limit_window_seconds * 1000)
            checks: List[CheckResult] = []
            cur = self._conn.cursor()

            try:
                cur.execute("BEGIN IMMEDIATE;")

                # 1. Sliding-window message rate check (and record the attempt inside the atomic boundary)
                strat_msgs = int(
                    cur.execute(
                        "SELECT COUNT(*) FROM message_events WHERE strategy_id = ? AND timestamp_ms >= ? AND timestamp_ms <= ?;",
                        (intent.strategy_id, cutoff_ms, now_ms),
                    ).fetchone()[0]
                )
                global_msgs = int(
                    cur.execute(
                        "SELECT COUNT(*) FROM message_events WHERE timestamp_ms >= ? AND timestamp_ms <= ?;",
                        (cutoff_ms, now_ms),
                    ).fetchone()[0]
                )
                cur.execute(
                    "INSERT INTO message_events (strategy_id, timestamp_ms, correlation_id) VALUES (?, ?, ?);",
                    (intent.strategy_id, now_ms, intent.correlation_id),
                )

                if strat_msgs >= strategy_limits.max_messages_per_window:
                    checks.append(
                        CheckResult(
                            control_id="FCA-PTC-04",
                            check_name="message_rate_limit",
                            passed=False,
                            code="STRATEGY_MESSAGE_RATE_EXCEEDED",
                            message=(
                                f"Strategy {intent.strategy_id!r} exceeded message rate limit: "
                                f"{strat_msgs + 1} messages in {policy.rate_limit_window_seconds}s "
                                f"(limit={strategy_limits.max_messages_per_window})."
                            ),
                            details={
                                "strategy_window_count": strat_msgs + 1,
                                "strategy_limit": strategy_limits.max_messages_per_window,
                                "window_seconds": policy.rate_limit_window_seconds,
                            },
                        )
                    )
                    cur.execute("COMMIT;")
                    return False, checks, None

                if global_msgs >= policy.global_max_messages_per_window:
                    checks.append(
                        CheckResult(
                            control_id="FCA-PTC-04",
                            check_name="message_rate_limit",
                            passed=False,
                            code="GLOBAL_MESSAGE_RATE_EXCEEDED",
                            message=(
                                f"Global message rate limit exceeded: {global_msgs + 1} messages in "
                                f"{policy.rate_limit_window_seconds}s (limit={policy.global_max_messages_per_window})."
                            ),
                            details={
                                "global_window_count": global_msgs + 1,
                                "global_limit": policy.global_max_messages_per_window,
                                "window_seconds": policy.rate_limit_window_seconds,
                            },
                        )
                    )
                    cur.execute("COMMIT;")
                    return False, checks, None

                checks.append(
                    CheckResult(
                        control_id="FCA-PTC-04",
                        check_name="message_rate_limit",
                        passed=True,
                        code="OK",
                        message="Message rate within sliding-window limits.",
                        details={
                            "strategy_window_count": strat_msgs + 1,
                            "global_window_count": global_msgs + 1,
                            "window_seconds": policy.rate_limit_window_seconds,
                        },
                    )
                )

                # 2. Aggregate exposure cap check (RESERVED + COMMITTED + AMBIGUOUS_PENDING_RECONCILIATION)
                active_statuses = (
                    ReservationStatus.RESERVED.value,
                    ReservationStatus.COMMITTED.value,
                    ReservationStatus.AMBIGUOUS_PENDING_RECONCILIATION.value,
                )
                strat_used_pence = int(
                    cur.execute(
                        "SELECT COALESCE(SUM(notional_pence), 0) FROM reservations WHERE strategy_id = ? AND status IN (?, ?, ?);",
                        (intent.strategy_id, *active_statuses),
                    ).fetchone()[0]
                )
                global_used_pence = int(
                    cur.execute(
                        "SELECT COALESCE(SUM(notional_pence), 0) FROM reservations WHERE status IN (?, ?, ?);",
                        active_statuses,
                    ).fetchone()[0]
                )

                projected_strat_pence = strat_used_pence + notional_pence
                projected_global_pence = global_used_pence + notional_pence

                if projected_strat_pence > strat_cap_pence:
                    checks.append(
                        CheckResult(
                            control_id="FCA-PTC-05",
                            check_name="strategy_gross_exposure_cap",
                            passed=False,
                            code="STRATEGY_GROSS_CAP_EXCEEDED",
                            message=(
                                f"Projected strategy exposure {_pence_to_gbp(projected_strat_pence)} GBP "
                                f"exceeds cap {strategy_limits.max_gross_notional_gbp} GBP."
                            ),
                            details={
                                "current_gbp": str(_pence_to_gbp(strat_used_pence)),
                                "requested_gbp": str(_pence_to_gbp(notional_pence)),
                                "projected_gbp": str(_pence_to_gbp(projected_strat_pence)),
                                "cap_gbp": str(strategy_limits.max_gross_notional_gbp),
                            },
                        )
                    )
                    cur.execute("COMMIT;")
                    return False, checks, None

                if projected_global_pence > global_cap_pence:
                    checks.append(
                        CheckResult(
                            control_id="FCA-PTC-05",
                            check_name="global_gross_exposure_cap",
                            passed=False,
                            code="GLOBAL_GROSS_CAP_EXCEEDED",
                            message=(
                                f"Projected global exposure {_pence_to_gbp(projected_global_pence)} GBP "
                                f"exceeds cap {policy.global_max_gross_notional_gbp} GBP."
                            ),
                            details={
                                "current_gbp": str(_pence_to_gbp(global_used_pence)),
                                "requested_gbp": str(_pence_to_gbp(notional_pence)),
                                "projected_gbp": str(_pence_to_gbp(projected_global_pence)),
                                "cap_gbp": str(policy.global_max_gross_notional_gbp),
                            },
                        )
                    )
                    cur.execute("COMMIT;")
                    return False, checks, None

                # 3. Insert atomic reservation
                reservation_id = f"RES-{uuid.uuid4().hex[:12].upper()}"
                now_str = format_utc(now_utc)
                cur.execute(
                    """
                    INSERT INTO reservations (
                        reservation_id, intent_id, idempotency_key, correlation_id,
                        strategy_id, instrument, notional_pence, status,
                        created_utc, updated_utc, venue_order_id, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, '');
                    """,
                    (
                        reservation_id,
                        intent.intent_id,
                        intent.idempotency_key,
                        intent.correlation_id,
                        intent.strategy_id,
                        intent.instrument,
                        notional_pence,
                        ReservationStatus.RESERVED.value,
                        now_str,
                        now_str,
                    ),
                )
                cur.execute("COMMIT;")

                checks.append(
                    CheckResult(
                        control_id="FCA-PTC-05",
                        check_name="aggregate_exposure_cap",
                        passed=True,
                        code="OK",
                        message="Exposure atomically reserved within strategy and global gross caps.",
                        details={
                            "reservation_id": reservation_id,
                            "projected_strategy_gbp": str(_pence_to_gbp(projected_strat_pence)),
                            "strategy_cap_gbp": str(strategy_limits.max_gross_notional_gbp),
                            "projected_global_gbp": str(_pence_to_gbp(projected_global_pence)),
                            "global_cap_gbp": str(policy.global_max_gross_notional_gbp),
                        },
                    )
                )
                reservation = ExposureReservation(
                    reservation_id=reservation_id,
                    intent_id=intent.intent_id,
                    idempotency_key=intent.idempotency_key,
                    correlation_id=intent.correlation_id,
                    strategy_id=intent.strategy_id,
                    instrument=intent.instrument,
                    notional_gbp=_pence_to_gbp(notional_pence),
                    status=ReservationStatus.RESERVED,
                    created_utc=now_utc,
                    updated_utc=now_utc,
                )
                return True, checks, reservation
            except sqlite3.IntegrityError as exc:
                cur.execute("ROLLBACK;")
                checks.append(
                    CheckResult(
                        control_id="FCA-AUD-01",
                        check_name="idempotency_guard",
                        passed=False,
                        code="DUPLICATE_IDEMPOTENCY_KEY",
                        message=f"Duplicate idempotency_key {intent.idempotency_key!r} rejected atomically.",
                        details={"error": str(exc)},
                    )
                )
                return False, checks, None
            except sqlite3.Error as exc:
                cur.execute("ROLLBACK;")
                raise RiskStoreUnavailableError(f"Risk store reservation transaction failed: {exc}") from exc

    def finalize_reservation(
        self,
        reservation_id: str,
        new_status: ReservationStatus,
        updated_utc: datetime,
        committed_notional_gbp: Optional[Decimal] = None,
        venue_order_id: Optional[str] = None,
        notes: str = "",
    ) -> ExposureReservation:
        with self._lock:
            self._ensure_available()
            cur = self._conn.cursor()
            try:
                cur.execute("BEGIN IMMEDIATE;")
                row = cur.execute(
                    "SELECT * FROM reservations WHERE reservation_id = ?;",
                    (reservation_id,),
                ).fetchone()
                if row is None:
                    cur.execute("ROLLBACK;")
                    raise KeyError(f"Reservation not found: {reservation_id!r}")
                final_pence = (
                    _gbp_to_pence(committed_notional_gbp)
                    if committed_notional_gbp is not None
                    else int(row["notional_pence"])
                )
                cur.execute(
                    """
                    UPDATE reservations
                    SET status = ?, notional_pence = ?, updated_utc = ?,
                        venue_order_id = COALESCE(?, venue_order_id), notes = ?
                    WHERE reservation_id = ?;
                    """,
                    (
                        new_status.value,
                        final_pence,
                        format_utc(updated_utc),
                        venue_order_id,
                        notes,
                        reservation_id,
                    ),
                )
                updated_row = cur.execute(
                    "SELECT * FROM reservations WHERE reservation_id = ?;",
                    (reservation_id,),
                ).fetchone()
                cur.execute("COMMIT;")
                return self._row_to_reservation(updated_row)
            except sqlite3.Error as exc:
                cur.execute("ROLLBACK;")
                raise RiskStoreUnavailableError(f"Risk store finalize failed: {exc}") from exc

    def get_exposure_summary(self) -> Dict[str, Any]:
        with self._lock:
            self._ensure_available()
            active_statuses = (
                ReservationStatus.RESERVED.value,
                ReservationStatus.COMMITTED.value,
                ReservationStatus.AMBIGUOUS_PENDING_RECONCILIATION.value,
            )
            rows = self._conn.execute(
                """
                SELECT strategy_id, COALESCE(SUM(notional_pence), 0) AS total_pence, COUNT(*) AS active_count
                FROM reservations
                WHERE status IN (?, ?, ?)
                GROUP BY strategy_id;
                """,
                active_statuses,
            ).fetchall()
            per_strategy: Dict[str, Dict[str, Any]] = {}
            global_pence = 0
            for row in rows:
                pence = int(row["total_pence"])
                global_pence += pence
                per_strategy[row["strategy_id"]] = {
                    "gross_notional_gbp": str(_pence_to_gbp(pence)),
                    "active_reservations": int(row["active_count"]),
                }
            return {
                "global_gross_notional_gbp": str(_pence_to_gbp(global_pence)),
                "ambiguous_pending_count": self.count_ambiguous_reservations(),
                "strategies": per_strategy,
            }

    def count_ambiguous_reservations(self) -> int:
        with self._lock:
            self._ensure_available()
            row = self._conn.execute(
                "SELECT COUNT(*) FROM reservations WHERE status = ?;",
                (ReservationStatus.AMBIGUOUS_PENDING_RECONCILIATION.value,),
            ).fetchone()
            return int(row[0])

    def list_reservations(self, status: Optional[ReservationStatus] = None) -> List[ExposureReservation]:
        with self._lock:
            self._ensure_available()
            if status is None:
                rows = self._conn.execute("SELECT * FROM reservations ORDER BY created_utc ASC;").fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM reservations WHERE status = ? ORDER BY created_utc ASC;",
                    (status.value,),
                ).fetchall()
            return [self._row_to_reservation(r) for r in rows]

    def save_operational_state(
        self,
        mode: EngineMode,
        global_halt: Optional[HaltRecord],
        strategy_halts: Dict[str, HaltRecord],
        degraded_reason: Optional[str],
    ) -> None:
        with self._lock:
            self._ensure_available()
            global_json = (
                json.dumps(
                    {
                        "scope": global_halt.scope,
                        "actor": global_halt.actor,
                        "reason": global_halt.reason,
                        "incident_ticket": global_halt.incident_ticket,
                        "correlation_id": global_halt.correlation_id,
                        "halted_utc": format_utc(global_halt.halted_utc),
                    }
                )
                if global_halt
                else None
            )
            strat_json = json.dumps(
                {
                    sid: {
                        "scope": rec.scope,
                        "actor": rec.actor,
                        "reason": rec.reason,
                        "incident_ticket": rec.incident_ticket,
                        "correlation_id": rec.correlation_id,
                        "halted_utc": format_utc(rec.halted_utc),
                    }
                    for sid, rec in strategy_halts.items()
                }
            )
            cur = self._conn.cursor()
            try:
                cur.execute("BEGIN IMMEDIATE;")
                cur.execute(
                    """
                    UPDATE operational_state
                    SET engine_mode = ?, degraded_reason = ?, global_halt_json = ?, strategy_halts_json = ?
                    WHERE id = 1;
                    """,
                    (mode.value, degraded_reason, global_json, strat_json),
                )
                cur.execute("COMMIT;")
            except sqlite3.Error as exc:
                cur.execute("ROLLBACK;")
                raise RiskStoreUnavailableError(f"Failed to persist operational state: {exc}") from exc

    def load_operational_state(
        self,
    ) -> Tuple[EngineMode, Optional[HaltRecord], Dict[str, HaltRecord], Optional[str]]:
        with self._lock:
            self._ensure_available()
            row = self._conn.execute("SELECT * FROM operational_state WHERE id = 1;").fetchone()
            if row is None:
                return EngineMode.RUNNING, None, {}, None
            mode = EngineMode(row["engine_mode"])
            degraded_reason = row["degraded_reason"]
            global_halt: Optional[HaltRecord] = None
            if row["global_halt_json"]:
                raw = json.loads(row["global_halt_json"])
                global_halt = HaltRecord(
                    scope=raw["scope"],
                    actor=raw["actor"],
                    reason=raw["reason"],
                    incident_ticket=raw["incident_ticket"],
                    correlation_id=raw["correlation_id"],
                    halted_utc=parse_utc(raw["halted_utc"]),
                )
            strategy_halts: Dict[str, HaltRecord] = {}
            for sid, raw in json.loads(row["strategy_halts_json"]).items():
                strategy_halts[sid] = HaltRecord(
                    scope=raw["scope"],
                    actor=raw["actor"],
                    reason=raw["reason"],
                    incident_ticket=raw["incident_ticket"],
                    correlation_id=raw["correlation_id"],
                    halted_utc=parse_utc(raw["halted_utc"]),
                )
            return mode, global_halt, strategy_halts, degraded_reason
