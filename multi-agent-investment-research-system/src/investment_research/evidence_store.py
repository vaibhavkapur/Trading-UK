"""Immutable point-in-time evidence store with SQLite (default) and optional DuckDB backend,
SHA-256 tamper verification, strict as_of_utc filtering, and pure-Python TF-IDF retrieval.
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from investment_research.models import (
    EvidenceImmutabilityError,
    FinancialStatement,
    MarketSnapshot,
    SourceDocument,
    SourceType,
    format_utc,
    parse_utc,
    sha256_canonical,
    to_decimal,
    utc_now,
)


_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


def _tokenize(text: str) -> List[str]:
    return _TOKEN_RE.findall(text.lower())


def compute_tfidf_scores(query: str, texts: Sequence[str]) -> List[float]:
    """Pure-Python TF-IDF cosine similarity (optional lightweight vector search without external deps)."""
    if not texts:
        return []
    docs_tokens = [_tokenize(t) for t in texts]
    query_tokens = _tokenize(query)
    if not query_tokens:
        return [1.0 for _ in texts]

    n_docs = len(docs_tokens)
    df: Counter[str] = Counter()
    for tokens in docs_tokens:
        for term in set(tokens):
            df[term] += 1

    def idf(term: str) -> float:
        return math.log((n_docs + 1.0) / (df.get(term, 0) + 1.0)) + 1.0

    def vector(tokens: Sequence[str]) -> Dict[str, float]:
        tf = Counter(tokens)
        total = float(len(tokens)) if tokens else 1.0
        return {term: (count / total) * idf(term) for term, count in tf.items()}

    q_vec = vector(query_tokens)
    q_norm = math.sqrt(sum(v * v for v in q_vec.values()))
    if q_norm == 0.0:
        return [0.0 for _ in texts]

    scores: List[float] = []
    for tokens in docs_tokens:
        d_vec = vector(tokens)
        d_norm = math.sqrt(sum(v * v for v in d_vec.values()))
        if d_norm == 0.0:
            scores.append(0.0)
            continue
        dot = sum(q_val * d_vec.get(term, 0.0) for term, q_val in q_vec.items())
        scores.append(round(dot / (q_norm * d_norm), 6))
    return scores


class ImmutableEvidenceStore:
    """Append-only, content-hashed evidence store backed by SQLite (or optional DuckDB mirror).

    Immutability is enforced in two layers:
    1. SQL triggers forbid UPDATE and DELETE on stored evidence tables.
    2. Re-inserting an existing document/statement ID with different content raises
       `EvidenceImmutabilityError`; identical content is idempotent.
    3. Every read verifies the stored `content_sha256` against the recomputed hash.
    """

    def __init__(self, db_path: str = ":memory:", use_duckdb_mirror: bool = False) -> None:
        self._db_path = db_path
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._duckdb_conn: Any = None
        if use_duckdb_mirror:
            try:
                import duckdb  # type: ignore

                self._duckdb_conn = duckdb.connect(database=":memory:")
            except ImportError:
                self._duckdb_conn = None
        self._init_schema()

    def close(self) -> None:
        self._conn.close()
        if self._duckdb_conn is not None:
            self._duckdb_conn.close()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS source_documents (
                document_id TEXT PRIMARY KEY,
                issuer_ticker TEXT NOT NULL,
                company_name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_name TEXT NOT NULL,
                authority_rank INTEGER NOT NULL,
                fiscal_period TEXT NOT NULL,
                published_at_utc TEXT NOT NULL,
                ingested_at_utc TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                entitlement TEXT NOT NULL,
                url TEXT NOT NULL,
                extracted_metrics_json TEXT NOT NULL,
                tags_json TEXT NOT NULL,
                content_sha256 TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS financial_statements (
                statement_id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL,
                issuer_ticker TEXT NOT NULL,
                fiscal_period TEXT NOT NULL,
                period_type TEXT NOT NULL,
                period_end_date TEXT NOT NULL,
                published_at_utc TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                content_sha256 TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS market_snapshots (
                snapshot_id TEXT PRIMARY KEY,
                issuer_ticker TEXT NOT NULL,
                as_of_utc TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                content_sha256 TEXT NOT NULL
            );

            CREATE TRIGGER IF NOT EXISTS prevent_doc_update
            BEFORE UPDATE ON source_documents
            BEGIN
                SELECT RAISE(ABORT, 'source_documents is immutable');
            END;

            CREATE TRIGGER IF NOT EXISTS prevent_doc_delete
            BEFORE DELETE ON source_documents
            BEGIN
                SELECT RAISE(ABORT, 'source_documents is immutable');
            END;

            CREATE TRIGGER IF NOT EXISTS prevent_fs_update
            BEFORE UPDATE ON financial_statements
            BEGIN
                SELECT RAISE(ABORT, 'financial_statements is immutable');
            END;

            CREATE TRIGGER IF NOT EXISTS prevent_fs_delete
            BEFORE DELETE ON financial_statements
            BEGIN
                SELECT RAISE(ABORT, 'financial_statements is immutable');
            END;

            CREATE TRIGGER IF NOT EXISTS prevent_mkt_update
            BEFORE UPDATE ON market_snapshots
            BEGIN
                SELECT RAISE(ABORT, 'market_snapshots is immutable');
            END;

            CREATE TRIGGER IF NOT EXISTS prevent_mkt_delete
            BEFORE DELETE ON market_snapshots
            BEGIN
                SELECT RAISE(ABORT, 'market_snapshots is immutable');
            END;
            """
        )
        self._conn.commit()

        if self._duckdb_conn is not None:
            self._duckdb_conn.execute(
                """
                CREATE TABLE IF NOT EXISTS source_documents (
                    document_id VARCHAR,
                    issuer_ticker VARCHAR,
                    published_at_utc VARCHAR,
                    source_type VARCHAR,
                    content_sha256 VARCHAR
                )
                """
            )

    def ingest_document(self, doc: SourceDocument) -> SourceDocument:
        expected_hash = doc.compute_hash()
        hashed_doc = SourceDocument(
            document_id=doc.document_id,
            issuer_ticker=doc.issuer_ticker,
            company_name=doc.company_name,
            source_type=doc.source_type,
            source_name=doc.source_name,
            authority_rank=doc.authority_rank,
            fiscal_period=doc.fiscal_period,
            published_at_utc=doc.published_at_utc,
            ingested_at_utc=doc.ingested_at_utc,
            title=doc.title,
            body=doc.body,
            entitlement=doc.entitlement,
            url=doc.url,
            extracted_metrics=dict(doc.extracted_metrics),
            tags=tuple(doc.tags),
            content_sha256=expected_hash,
        )

        existing = self._conn.execute(
            "SELECT content_sha256 FROM source_documents WHERE document_id = ?",
            (hashed_doc.document_id,),
        ).fetchone()
        if existing is not None:
            if existing["content_sha256"] != expected_hash:
                raise EvidenceImmutabilityError(
                    f"Document {hashed_doc.document_id!r} already exists with different content hash."
                )
            return hashed_doc

        self._conn.execute(
            """
            INSERT INTO source_documents (
                document_id, issuer_ticker, company_name, source_type, source_name,
                authority_rank, fiscal_period, published_at_utc, ingested_at_utc,
                title, body, entitlement, url, extracted_metrics_json, tags_json, content_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                hashed_doc.document_id,
                hashed_doc.issuer_ticker,
                hashed_doc.company_name,
                hashed_doc.source_type.value,
                hashed_doc.source_name,
                hashed_doc.authority_rank,
                hashed_doc.fiscal_period,
                format_utc(hashed_doc.published_at_utc),
                format_utc(hashed_doc.ingested_at_utc),
                hashed_doc.title,
                hashed_doc.body,
                hashed_doc.entitlement,
                hashed_doc.url,
                json.dumps({k: str(v) for k, v in sorted(hashed_doc.extracted_metrics.items())}),
                json.dumps(list(hashed_doc.tags)),
                hashed_doc.content_sha256,
            ),
        )
        self._conn.commit()

        if self._duckdb_conn is not None:
            self._duckdb_conn.execute(
                "INSERT INTO source_documents VALUES (?, ?, ?, ?, ?)",
                [
                    hashed_doc.document_id,
                    hashed_doc.issuer_ticker,
                    format_utc(hashed_doc.published_at_utc),
                    hashed_doc.source_type.value,
                    hashed_doc.content_sha256,
                ],
            )
        return hashed_doc

    def ingest_financial_statement(self, stmt: FinancialStatement) -> FinancialStatement:
        expected_hash = stmt.compute_hash()
        hashed_stmt = FinancialStatement(
            statement_id=stmt.statement_id,
            source_id=stmt.source_id,
            issuer_ticker=stmt.issuer_ticker,
            fiscal_period=stmt.fiscal_period,
            period_type=stmt.period_type,
            period_end_date=stmt.period_end_date,
            published_at_utc=stmt.published_at_utc,
            accounting_standard=stmt.accounting_standard,
            currency=stmt.currency,
            revenue_m=stmt.revenue_m,
            cost_of_sales_m=stmt.cost_of_sales_m,
            gross_profit_m=stmt.gross_profit_m,
            operating_profit_m=stmt.operating_profit_m,
            adjusted_operating_profit_m=stmt.adjusted_operating_profit_m,
            depreciation_amortisation_m=stmt.depreciation_amortisation_m,
            finance_costs_m=stmt.finance_costs_m,
            profit_before_tax_m=stmt.profit_before_tax_m,
            tax_expense_m=stmt.tax_expense_m,
            net_income_m=stmt.net_income_m,
            operating_cash_flow_m=stmt.operating_cash_flow_m,
            capex_m=stmt.capex_m,
            total_assets_m=stmt.total_assets_m,
            current_assets_m=stmt.current_assets_m,
            cash_and_equivalents_m=stmt.cash_and_equivalents_m,
            total_liabilities_m=stmt.total_liabilities_m,
            current_liabilities_m=stmt.current_liabilities_m,
            total_debt_m=stmt.total_debt_m,
            total_equity_m=stmt.total_equity_m,
            diluted_shares_m=stmt.diluted_shares_m,
            dividend_per_share_gbx=stmt.dividend_per_share_gbx,
            content_sha256=expected_hash,
        )

        existing = self._conn.execute(
            "SELECT content_sha256 FROM financial_statements WHERE statement_id = ?",
            (hashed_stmt.statement_id,),
        ).fetchone()
        if existing is not None:
            if existing["content_sha256"] != expected_hash:
                raise EvidenceImmutabilityError(
                    f"Financial statement {hashed_stmt.statement_id!r} already exists with different hash."
                )
            return hashed_stmt

        payload = {
            "statement_id": hashed_stmt.statement_id,
            "source_id": hashed_stmt.source_id,
            "issuer_ticker": hashed_stmt.issuer_ticker,
            "fiscal_period": hashed_stmt.fiscal_period,
            "period_type": hashed_stmt.period_type,
            "period_end_date": hashed_stmt.period_end_date,
            "published_at_utc": format_utc(hashed_stmt.published_at_utc),
            "accounting_standard": hashed_stmt.accounting_standard,
            "currency": hashed_stmt.currency,
            "revenue_m": str(hashed_stmt.revenue_m),
            "cost_of_sales_m": str(hashed_stmt.cost_of_sales_m),
            "gross_profit_m": str(hashed_stmt.gross_profit_m),
            "operating_profit_m": str(hashed_stmt.operating_profit_m),
            "adjusted_operating_profit_m": str(hashed_stmt.adjusted_operating_profit_m),
            "depreciation_amortisation_m": str(hashed_stmt.depreciation_amortisation_m),
            "finance_costs_m": str(hashed_stmt.finance_costs_m),
            "profit_before_tax_m": str(hashed_stmt.profit_before_tax_m),
            "tax_expense_m": str(hashed_stmt.tax_expense_m),
            "net_income_m": str(hashed_stmt.net_income_m),
            "operating_cash_flow_m": str(hashed_stmt.operating_cash_flow_m),
            "capex_m": str(hashed_stmt.capex_m),
            "total_assets_m": str(hashed_stmt.total_assets_m),
            "current_assets_m": str(hashed_stmt.current_assets_m),
            "cash_and_equivalents_m": str(hashed_stmt.cash_and_equivalents_m),
            "total_liabilities_m": str(hashed_stmt.total_liabilities_m),
            "current_liabilities_m": str(hashed_stmt.current_liabilities_m),
            "total_debt_m": str(hashed_stmt.total_debt_m),
            "total_equity_m": str(hashed_stmt.total_equity_m),
            "diluted_shares_m": str(hashed_stmt.diluted_shares_m),
            "dividend_per_share_gbx": str(hashed_stmt.dividend_per_share_gbx),
        }

        self._conn.execute(
            """
            INSERT INTO financial_statements (
                statement_id, source_id, issuer_ticker, fiscal_period, period_type,
                period_end_date, published_at_utc, payload_json, content_sha256
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                hashed_stmt.statement_id,
                hashed_stmt.source_id,
                hashed_stmt.issuer_ticker,
                hashed_stmt.fiscal_period,
                hashed_stmt.period_type,
                hashed_stmt.period_end_date,
                format_utc(hashed_stmt.published_at_utc),
                json.dumps(payload, sort_keys=True),
                hashed_stmt.content_sha256,
            ),
        )
        self._conn.commit()
        return hashed_stmt

    def ingest_market_snapshot(self, snap: MarketSnapshot) -> MarketSnapshot:
        expected_hash = snap.compute_hash()
        hashed_snap = MarketSnapshot(
            snapshot_id=snap.snapshot_id,
            issuer_ticker=snap.issuer_ticker,
            as_of_utc=snap.as_of_utc,
            share_price_gbx=snap.share_price_gbx,
            diluted_shares_m=snap.diluted_shares_m,
            source_name=snap.source_name,
            content_sha256=expected_hash,
        )
        existing = self._conn.execute(
            "SELECT content_sha256 FROM market_snapshots WHERE snapshot_id = ?",
            (hashed_snap.snapshot_id,),
        ).fetchone()
        if existing is not None:
            if existing["content_sha256"] != expected_hash:
                raise EvidenceImmutabilityError(
                    f"Market snapshot {hashed_snap.snapshot_id!r} already exists with different hash."
                )
            return hashed_snap

        payload = {
            "snapshot_id": hashed_snap.snapshot_id,
            "issuer_ticker": hashed_snap.issuer_ticker,
            "as_of_utc": format_utc(hashed_snap.as_of_utc),
            "share_price_gbx": str(hashed_snap.share_price_gbx),
            "diluted_shares_m": str(hashed_snap.diluted_shares_m),
            "source_name": hashed_snap.source_name,
        }
        self._conn.execute(
            """
            INSERT INTO market_snapshots (
                snapshot_id, issuer_ticker, as_of_utc, payload_json, content_sha256
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                hashed_snap.snapshot_id,
                hashed_snap.issuer_ticker,
                format_utc(hashed_snap.as_of_utc),
                json.dumps(payload, sort_keys=True),
                hashed_snap.content_sha256,
            ),
        )
        self._conn.commit()
        return hashed_snap

    def _row_to_document(self, row: sqlite3.Row) -> SourceDocument:
        raw_metrics = json.loads(row["extracted_metrics_json"])
        doc = SourceDocument(
            document_id=row["document_id"],
            issuer_ticker=row["issuer_ticker"],
            company_name=row["company_name"],
            source_type=SourceType(row["source_type"]),
            source_name=row["source_name"],
            authority_rank=int(row["authority_rank"]),
            fiscal_period=row["fiscal_period"],
            published_at_utc=parse_utc(row["published_at_utc"]),
            ingested_at_utc=parse_utc(row["ingested_at_utc"]),
            title=row["title"],
            body=row["body"],
            entitlement=row["entitlement"],
            url=row["url"],
            extracted_metrics={k: to_decimal(v, k) for k, v in raw_metrics.items()},
            tags=tuple(json.loads(row["tags_json"])),
            content_sha256=row["content_sha256"],
        )
        if doc.compute_hash() != row["content_sha256"]:
            raise EvidenceImmutabilityError(
                f"Tamper detected for document {doc.document_id!r}: hash mismatch."
            )
        return doc

    def _row_to_statement(self, row: sqlite3.Row) -> FinancialStatement:
        p = json.loads(row["payload_json"])
        stmt = FinancialStatement(
            statement_id=p["statement_id"],
            source_id=p["source_id"],
            issuer_ticker=p["issuer_ticker"],
            fiscal_period=p["fiscal_period"],
            period_type=p["period_type"],
            period_end_date=p["period_end_date"],
            published_at_utc=parse_utc(p["published_at_utc"]),
            accounting_standard=p["accounting_standard"],
            currency=p["currency"],
            revenue_m=to_decimal(p["revenue_m"], "revenue_m"),
            cost_of_sales_m=to_decimal(p["cost_of_sales_m"], "cost_of_sales_m"),
            gross_profit_m=to_decimal(p["gross_profit_m"], "gross_profit_m"),
            operating_profit_m=to_decimal(p["operating_profit_m"], "operating_profit_m"),
            adjusted_operating_profit_m=to_decimal(p["adjusted_operating_profit_m"], "adjusted_operating_profit_m"),
            depreciation_amortisation_m=to_decimal(p["depreciation_amortisation_m"], "depreciation_amortisation_m"),
            finance_costs_m=to_decimal(p["finance_costs_m"], "finance_costs_m"),
            profit_before_tax_m=to_decimal(p["profit_before_tax_m"], "profit_before_tax_m"),
            tax_expense_m=to_decimal(p["tax_expense_m"], "tax_expense_m"),
            net_income_m=to_decimal(p["net_income_m"], "net_income_m"),
            operating_cash_flow_m=to_decimal(p["operating_cash_flow_m"], "operating_cash_flow_m"),
            capex_m=to_decimal(p["capex_m"], "capex_m"),
            total_assets_m=to_decimal(p["total_assets_m"], "total_assets_m"),
            current_assets_m=to_decimal(p["current_assets_m"], "current_assets_m"),
            cash_and_equivalents_m=to_decimal(p["cash_and_equivalents_m"], "cash_and_equivalents_m"),
            total_liabilities_m=to_decimal(p["total_liabilities_m"], "total_liabilities_m"),
            current_liabilities_m=to_decimal(p["current_liabilities_m"], "current_liabilities_m"),
            total_debt_m=to_decimal(p["total_debt_m"], "total_debt_m"),
            total_equity_m=to_decimal(p["total_equity_m"], "total_equity_m"),
            diluted_shares_m=to_decimal(p["diluted_shares_m"], "diluted_shares_m"),
            dividend_per_share_gbx=to_decimal(p["dividend_per_share_gbx"], "dividend_per_share_gbx"),
            content_sha256=row["content_sha256"],
        )
        if stmt.compute_hash() != row["content_sha256"]:
            raise EvidenceImmutabilityError(
                f"Tamper detected for statement {stmt.statement_id!r}: hash mismatch."
            )
        return stmt

    def _row_to_snapshot(self, row: sqlite3.Row) -> MarketSnapshot:
        p = json.loads(row["payload_json"])
        snap = MarketSnapshot(
            snapshot_id=p["snapshot_id"],
            issuer_ticker=p["issuer_ticker"],
            as_of_utc=parse_utc(p["as_of_utc"]),
            share_price_gbx=to_decimal(p["share_price_gbx"], "share_price_gbx"),
            diluted_shares_m=to_decimal(p["diluted_shares_m"], "diluted_shares_m"),
            source_name=p["source_name"],
            content_sha256=row["content_sha256"],
        )
        if snap.compute_hash() != row["content_sha256"]:
            raise EvidenceImmutabilityError(
                f"Tamper detected for market snapshot {snap.snapshot_id!r}: hash mismatch."
            )
        return snap

    def query_documents(
        self,
        issuer_ticker: str,
        as_of_utc: datetime,
    ) -> Tuple[List[SourceDocument], int]:
        """Return (documents published <= as_of_utc, count of excluded future documents).

        Never leaks future document content—only returns an integer count for audit visibility.
        """
        as_of_iso = format_utc(as_of_utc)
        rows = self._conn.execute(
            """
            SELECT * FROM source_documents
            WHERE issuer_ticker = ? AND published_at_utc <= ?
            ORDER BY published_at_utc ASC, document_id ASC
            """,
            (issuer_ticker, as_of_iso),
        ).fetchall()
        future_row = self._conn.execute(
            """
            SELECT COUNT(*) AS cnt FROM source_documents
            WHERE issuer_ticker = ? AND published_at_utc > ?
            """,
            (issuer_ticker, as_of_iso),
        ).fetchone()
        docs = [self._row_to_document(r) for r in rows]
        # Defensive double-check in Python on parsed UTC datetimes
        docs = [d for d in docs if d.published_at_utc <= as_of_utc]
        excluded_count = int(future_row["cnt"]) if future_row else 0
        return docs, excluded_count

    def search_documents(
        self,
        issuer_ticker: str,
        as_of_utc: datetime,
        query: str,
        top_k: int = 10,
    ) -> Tuple[List[Tuple[SourceDocument, float]], int]:
        """Point-in-time filtered TF-IDF search over evidence documents."""
        docs, excluded_count = self.query_documents(issuer_ticker, as_of_utc)
        if not docs:
            return [], excluded_count
        corpus = [f"{d.title}\n{d.body}\n{' '.join(d.tags)}" for d in docs]
        scores = compute_tfidf_scores(query, corpus)
        ranked = sorted(
            zip(docs, scores),
            key=lambda pair: (-pair[1], pair[0].authority_rank, pair[0].document_id),
        )
        return ranked[:top_k], excluded_count

    def query_financial_statements(
        self,
        issuer_ticker: str,
        as_of_utc: datetime,
    ) -> List[FinancialStatement]:
        as_of_iso = format_utc(as_of_utc)
        rows = self._conn.execute(
            """
            SELECT * FROM financial_statements
            WHERE issuer_ticker = ? AND published_at_utc <= ?
            ORDER BY period_end_date ASC, statement_id ASC
            """,
            (issuer_ticker, as_of_iso),
        ).fetchall()
        stmts = [self._row_to_statement(r) for r in rows]
        return [s for s in stmts if s.published_at_utc <= as_of_utc]

    def query_latest_market_snapshot(
        self,
        issuer_ticker: str,
        as_of_utc: datetime,
    ) -> Optional[MarketSnapshot]:
        as_of_iso = format_utc(as_of_utc)
        row = self._conn.execute(
            """
            SELECT * FROM market_snapshots
            WHERE issuer_ticker = ? AND as_of_utc <= ?
            ORDER BY as_of_utc DESC, snapshot_id DESC
            LIMIT 1
            """,
            (issuer_ticker, as_of_iso),
        ).fetchone()
        if row is None:
            return None
        snap = self._row_to_snapshot(row)
        return snap if snap.as_of_utc <= as_of_utc else None

    def get_document_by_id(self, document_id: str) -> Optional[SourceDocument]:
        row = self._conn.execute(
            "SELECT * FROM source_documents WHERE document_id = ?",
            (document_id,),
        ).fetchone()
        return self._row_to_document(row) if row else None

    def snapshot_digest(self, issuer_ticker: str, as_of_utc: datetime) -> str:
        """Compute deterministic SHA-256 digest of all point-in-time visible inputs."""
        docs, _ = self.query_documents(issuer_ticker, as_of_utc)
        stmts = self.query_financial_statements(issuer_ticker, as_of_utc)
        snap = self.query_latest_market_snapshot(issuer_ticker, as_of_utc)
        return sha256_canonical(
            {
                "issuer_ticker": issuer_ticker,
                "as_of_utc": format_utc(as_of_utc),
                "document_hashes": [d.content_sha256 for d in docs],
                "statement_hashes": [s.content_sha256 for s in stmts],
                "market_snapshot_hash": snap.content_sha256 if snap else None,
            }
        )

    def load_documents_fixture(
        self,
        path: Path,
        ingested_at_utc: Optional[datetime] = None,
    ) -> List[SourceDocument]:
        raw = json.loads(path.read_text(encoding="utf-8"))
        ingest_ts = ingested_at_utc or utc_now()
        loaded: List[SourceDocument] = []
        for item in raw.get("documents", []):
            metrics = {
                k: to_decimal(v, k)
                for k, v in item.get("extracted_metrics", {}).items()
            }
            doc = SourceDocument(
                document_id=str(item["document_id"]),
                issuer_ticker=str(item["issuer_ticker"]),
                company_name=str(item["company_name"]),
                source_type=SourceType(item["source_type"]),
                source_name=str(item["source_name"]),
                authority_rank=int(item.get("authority_rank", 2)),
                fiscal_period=str(item.get("fiscal_period", "UNSPECIFIED")),
                published_at_utc=parse_utc(item["published_at_utc"]),
                ingested_at_utc=ingest_ts,
                title=str(item["title"]),
                body=str(item["body"]),
                entitlement=str(item.get("entitlement", "synthetic_redistributable")),
                url=str(item.get("url", "")),
                extracted_metrics=metrics,
                tags=tuple(item.get("tags", [])),
            )
            loaded.append(self.ingest_document(doc))
        return loaded

    def load_financials_fixture(self, path: Path) -> Tuple[List[FinancialStatement], List[MarketSnapshot]]:
        raw = json.loads(path.read_text(encoding="utf-8"))
        stmts: List[FinancialStatement] = []
        for item in raw.get("financial_statements", []):
            stmt = FinancialStatement(
                statement_id=str(item["statement_id"]),
                source_id=str(item["source_id"]),
                issuer_ticker=str(item["issuer_ticker"]),
                fiscal_period=str(item["fiscal_period"]),
                period_type=str(item["period_type"]),
                period_end_date=str(item["period_end_date"]),
                published_at_utc=parse_utc(item["published_at_utc"]),
                accounting_standard=str(item["accounting_standard"]),
                currency=str(item.get("currency", "GBP")),
                revenue_m=to_decimal(item["revenue_m"], "revenue_m"),
                cost_of_sales_m=to_decimal(item["cost_of_sales_m"], "cost_of_sales_m"),
                gross_profit_m=to_decimal(item["gross_profit_m"], "gross_profit_m"),
                operating_profit_m=to_decimal(item["operating_profit_m"], "operating_profit_m"),
                adjusted_operating_profit_m=to_decimal(
                    item["adjusted_operating_profit_m"], "adjusted_operating_profit_m"
                ),
                depreciation_amortisation_m=to_decimal(
                    item["depreciation_amortisation_m"], "depreciation_amortisation_m"
                ),
                finance_costs_m=to_decimal(item["finance_costs_m"], "finance_costs_m"),
                profit_before_tax_m=to_decimal(item["profit_before_tax_m"], "profit_before_tax_m"),
                tax_expense_m=to_decimal(item["tax_expense_m"], "tax_expense_m"),
                net_income_m=to_decimal(item["net_income_m"], "net_income_m"),
                operating_cash_flow_m=to_decimal(item["operating_cash_flow_m"], "operating_cash_flow_m"),
                capex_m=to_decimal(item["capex_m"], "capex_m"),
                total_assets_m=to_decimal(item["total_assets_m"], "total_assets_m"),
                current_assets_m=to_decimal(item["current_assets_m"], "current_assets_m"),
                cash_and_equivalents_m=to_decimal(item["cash_and_equivalents_m"], "cash_and_equivalents_m"),
                total_liabilities_m=to_decimal(item["total_liabilities_m"], "total_liabilities_m"),
                current_liabilities_m=to_decimal(item["current_liabilities_m"], "current_liabilities_m"),
                total_debt_m=to_decimal(item["total_debt_m"], "total_debt_m"),
                total_equity_m=to_decimal(item["total_equity_m"], "total_equity_m"),
                diluted_shares_m=to_decimal(item["diluted_shares_m"], "diluted_shares_m"),
                dividend_per_share_gbx=to_decimal(item["dividend_per_share_gbx"], "dividend_per_share_gbx"),
            )
            stmts.append(self.ingest_financial_statement(stmt))

        snaps: List[MarketSnapshot] = []
        for item in raw.get("market_snapshots", []):
            snap = MarketSnapshot(
                snapshot_id=str(item["snapshot_id"]),
                issuer_ticker=str(item["issuer_ticker"]),
                as_of_utc=parse_utc(item["as_of_utc"]),
                share_price_gbx=to_decimal(item["share_price_gbx"], "share_price_gbx"),
                diluted_shares_m=to_decimal(item["diluted_shares_m"], "diluted_shares_m"),
                source_name=str(item["source_name"]),
            )
            snaps.append(self.ingest_market_snapshot(snap))
        return stmts, snaps
