"""Phase 1 tests: immutable evidence store, UTC validation, tamper detection, as-of filtering, and TF-IDF search."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path

from investment_research.evidence_store import ImmutableEvidenceStore
from investment_research.models import (
    EvidenceImmutabilityError,
    SourceDocument,
    SourceType,
    parse_utc,
)

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


class TestImmutableEvidenceStore(unittest.TestCase):
    def setUp(self) -> None:
        self.store = ImmutableEvidenceStore(":memory:")
        self.ingest_ts = parse_utc("2026-11-01T00:00:00Z")
        self.store.load_documents_fixture(FIXTURES / "albion_documents.json", ingested_at_utc=self.ingest_ts)
        self.store.load_financials_fixture(FIXTURES / "albion_financials.json")

    def tearDown(self) -> None:
        self.store.close()

    def test_rejects_naive_timestamps(self) -> None:
        with self.assertRaises(ValueError):
            parse_utc("2026-03-19T07:00:00")

    def test_idempotent_reingest_and_mutation_rejection(self) -> None:
        doc = self.store.get_document_by_id("RNS-ALB-2026-0319")
        self.assertIsNotNone(doc)
        assert doc is not None

        # Identical re-ingest succeeds idempotently
        same = self.store.ingest_document(doc)
        self.assertEqual(same.content_sha256, doc.content_sha256)

        # Mutated body with same ID must fail
        altered = SourceDocument(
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
            body="TAMPERED BODY CONTENT",
            entitlement=doc.entitlement,
            url=doc.url,
            extracted_metrics=doc.extracted_metrics,
            tags=doc.tags,
        )
        with self.assertRaises(EvidenceImmutabilityError):
            self.store.ingest_document(altered)

    def test_sql_triggers_block_update_and_delete(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._conn.execute(
                "UPDATE source_documents SET body = 'hacked' WHERE document_id = 'RNS-ALB-2026-0319'"
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.store._conn.execute(
                "DELETE FROM source_documents WHERE document_id = 'RNS-ALB-2026-0319'"
            )

    def test_as_of_filter_excludes_future_announcements_and_statements(self) -> None:
        # Historical cutoff before H1 2026 (Aug 2026) and Q3 2026 profit warning (Oct 2026)
        cutoff = parse_utc("2026-04-01T17:00:00Z")
        docs, excluded_count = self.store.query_documents("ALB.L", cutoff)
        doc_ids = [d.document_id for d in docs]

        self.assertEqual(excluded_count, 2)
        self.assertIn("RNS-ALB-2025-0318", doc_ids)
        self.assertIn("RNS-ALB-2026-0319", doc_ids)
        self.assertNotIn("RNS-ALB-2026-0812", doc_ids)
        self.assertNotIn("RNS-ALB-2026-1022", doc_ids)

        stmts = self.store.query_financial_statements("ALB.L", cutoff)
        stmt_periods = [s.fiscal_period for s in stmts]
        self.assertEqual(stmt_periods, ["FY2024", "FY2025"])

        snap = self.store.query_latest_market_snapshot("ALB.L", cutoff)
        self.assertIsNotNone(snap)
        assert snap is not None
        self.assertEqual(snap.snapshot_id, "MKT-ALB-2026-0331")

    def test_tfidf_search_respects_as_of_cutoff(self) -> None:
        cutoff = parse_utc("2026-09-15T17:00:00Z")
        ranked, excluded = self.store.search_documents(
            issuer_ticker="ALB.L",
            as_of_utc=cutoff,
            query="profit warning contract deferral restructuring operating margin",
            top_k=10,
        )
        self.assertEqual(excluded, 1)
        returned_ids = [doc.document_id for doc, _ in ranked]
        self.assertNotIn("RNS-ALB-2026-1022", returned_ids)
        self.assertIn("RNS-ALB-2026-0319", returned_ids)


if __name__ == "__main__":
    unittest.main()
