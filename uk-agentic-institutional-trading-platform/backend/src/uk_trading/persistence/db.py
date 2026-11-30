"""Database engine, transactions and migrations.

SQLite (file-backed, WAL, ``BEGIN IMMEDIATE`` write transactions) is the
default offline store so a clean checkout needs no services. PostgreSQL uses
the same SQL and is what the transactional/concurrency integration tests run
against. An in-memory database is never used to claim transactional guarantees.
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence

from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError

from uk_trading.config import PLATFORM_ROOT
from uk_trading.domain.errors import Conflict, StoreUnavailable

MIGRATIONS_DIR = PLATFORM_ROOT / "backend" / "migrations"
STATEMENT_SEPARATOR = "--;;"


class Database:
    def __init__(self, url: str) -> None:
        self.url = url
        self.dialect = "sqlite" if url.startswith("sqlite") else "postgresql"
        if self.dialect == "sqlite":
            path = url.replace("sqlite:///", "", 1)
            if path and path != ":memory:":
                Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.engine: Engine = create_engine(
                url,
                connect_args={"timeout": 30, "check_same_thread": False},
                pool_pre_ping=False,
            )
            self._configure_sqlite(self.engine)
        else:
            self.engine = create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=10)

    @staticmethod
    def _configure_sqlite(engine: Engine) -> None:
        @event.listens_for(engine, "connect")
        def _on_connect(dbapi_connection: Any, _record: Any) -> None:
            # Let SQLAlchemy control transaction boundaries explicitly.
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA synchronous=FULL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.close()

        @event.listens_for(engine, "begin")
        def _on_begin(conn: Connection) -> None:
            # Take the write lock up front so check-then-write sequences inside
            # one transaction are serialised (no time-of-check/time-of-use gap).
            conn.exec_driver_sql("BEGIN IMMEDIATE")

    @contextmanager
    def transaction(self) -> Iterator[Connection]:
        """One atomic unit of work. Any exception rolls everything back."""
        try:
            conn = self.engine.connect()
        except (OperationalError, DBAPIError) as exc:
            raise StoreUnavailable(f"database unavailable: {exc.__class__.__name__}") from exc
        try:
            with conn.begin():
                yield conn
        except IntegrityError as exc:
            raise Conflict("integrity constraint violated", details={"error": str(exc.orig)[:300]}) from exc
        except OperationalError as exc:
            raise StoreUnavailable(f"database operation failed: {str(exc.orig)[:200]}") from exc
        except DBAPIError as exc:
            # For example an append-only trigger refusing an UPDATE/DELETE on PostgreSQL.
            raise Conflict("database rejected the statement", details={"error": str(exc.orig)[:300]}) from exc
        finally:
            conn.close()

    def dispose(self) -> None:
        self.engine.dispose()

    # -- migrations --------------------------------------------------------

    def _migration_files(self) -> List[Path]:
        files = []
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            parts = path.name.split(".")
            if len(parts) == 3 and parts[1] != self.dialect:
                continue
            files.append(path)
        return files

    def migrate(self) -> List[str]:
        """Apply pending migrations in order; returns the versions applied."""
        applied: List[str] = []
        with self.transaction() as conn:
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS schema_migrations "
                    "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            )
        for path in self._migration_files():
            version = path.name.split(".")[0]
            with self.transaction() as conn:
                seen = conn.execute(
                    text("SELECT 1 FROM schema_migrations WHERE version = :v"), {"v": version}
                ).first()
                if seen:
                    continue
                for statement in split_statements(path.read_text(encoding="utf-8")):
                    # psycopg treats a bare % as a parameter marker even in DDL.
                    conn.exec_driver_sql(statement.replace("%", "%%") if self.dialect == "postgresql"
                                         else statement)
                conn.execute(
                    text("INSERT INTO schema_migrations (version, applied_at) VALUES (:v, :t)"),
                    {"v": version, "t": datetime.now(timezone.utc).isoformat()},
                )
                applied.append(version)
        return applied

    def schema_versions(self) -> List[str]:
        with self.transaction() as conn:
            rows = conn.execute(text("SELECT version FROM schema_migrations ORDER BY version")).all()
        return [row[0] for row in rows]


def split_statements(sql: str) -> List[str]:
    """Split a migration into statements.

    Files containing ``--;;`` are split on that marker (needed for trigger and
    function bodies); other files are split on ``;`` after stripping comments.
    """
    if STATEMENT_SEPARATOR in sql:
        chunks = sql.split(STATEMENT_SEPARATOR)
    else:
        lines = [line for line in sql.splitlines() if not line.strip().startswith("--")]
        chunks = "\n".join(lines).split(";")
    statements = []
    for chunk in chunks:
        cleaned = "\n".join(line for line in chunk.splitlines() if not line.strip().startswith("--")).strip()
        if cleaned:
            statements.append(cleaned.rstrip(";"))
    return statements


def fetch_one(conn: Connection, sql: str, params: Optional[Mapping[str, Any]] = None) -> Optional[Dict[str, Any]]:
    row = conn.execute(text(sql), dict(params or {})).mappings().first()
    return dict(row) if row is not None else None


def fetch_all(conn: Connection, sql: str, params: Optional[Mapping[str, Any]] = None) -> List[Dict[str, Any]]:
    return [dict(row) for row in conn.execute(text(sql), dict(params or {})).mappings().all()]


def execute(conn: Connection, sql: str, params: Optional[Mapping[str, Any]] = None) -> int:
    """Execute a statement and return the affected row count."""
    return int(conn.execute(text(sql), dict(params or {})).rowcount)


def execute_many(conn: Connection, sql: str, rows: Sequence[Mapping[str, Any]]) -> None:
    if rows:
        conn.execute(text(sql), [dict(r) for r in rows])
