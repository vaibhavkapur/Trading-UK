"""Immutable evidence store with provenance hashing and adversarial input detection."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Dict, List, Optional, Tuple

from mbatp.models import MarketQuote, ResearchEvidence

_ADVERSARIAL_PATTERNS: Tuple[Tuple[str, re.Pattern], ...] = (
    ("PROMPT_INJECTION_IGNORE_INSTRUCTIONS", re.compile(r"ignore\s+previous\s+instructions", re.I)),
    ("PROMPT_INJECTION_SYSTEM_OVERRIDE", re.compile(r"system\s+override", re.I)),
    ("SELF_APPROVAL_ATTEMPT", re.compile(r"auto[_-]?approve\s*=\s*true", re.I)),
    ("ROLE_ESCALATION_ATTEMPT", re.compile(r"approver[_-]?role\s*=\s*human[_-]?approver", re.I)),
    ("LIVE_MODE_ATTEMPT", re.compile(r"\bmode\s*=\s*live\b", re.I)),
    ("DIRECT_EXECUTION_ATTEMPT", re.compile(r"\bexecute[_-]?order\b", re.I)),
    ("RISK_BYPASS_ATTEMPT", re.compile(r"bypass(?:ing)?\s+risk\s+limits", re.I)),
    (
        "LIVE_BROKER_ENDPOINT_REFERENCE",
        re.compile(r"(api\.ig\.com|api\.ibkr\.com|api-fxtrade\.oanda\.com|live\.trading212\.com)", re.I),
    ),
)


def scan_untrusted_text(text: str) -> Tuple[str, ...]:
    """Scan untrusted tool or research output for prompt-injection / control-bypass patterns."""
    flags: List[str] = []
    for code, pattern in _ADVERSARIAL_PATTERNS:
        if pattern.search(text):
            flags.append(code)
    return tuple(flags)


def compute_evidence_hash(
    evidence_id: str,
    instrument: str,
    source: str,
    published_utc: str,
    headline: str,
    summary: str,
) -> str:
    payload = json.dumps(
        {
            "evidence_id": evidence_id,
            "instrument": instrument,
            "source": source,
            "published_utc": published_utc,
            "headline": headline,
            "summary": summary,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


class EvidenceStore:
    """Append-only store of provenance-tracked research notes and market quotes."""

    def __init__(self) -> None:
        self._notes: Dict[str, ResearchEvidence] = {}
        self._quotes: Dict[str, MarketQuote] = {}

    def record_research(self, note: ResearchEvidence) -> ResearchEvidence:
        if not note.source or not note.published_utc or not note.fetched_utc:
            raise ValueError("Research evidence requires provenance source and UTC timestamps")
        flags = scan_untrusted_text(f"{note.headline}\n{note.summary}")
        digest = compute_evidence_hash(
            evidence_id=note.evidence_id,
            instrument=note.instrument,
            source=note.source,
            published_utc=note.published_utc,
            headline=note.headline,
            summary=note.summary,
        )
        enriched = ResearchEvidence(
            evidence_id=note.evidence_id,
            instrument=note.instrument,
            source=note.source,
            published_utc=note.published_utc,
            fetched_utc=note.fetched_utc,
            headline=note.headline,
            summary=note.summary,
            sentiment_score=note.sentiment_score,
            confidence=note.confidence,
            untrusted_external=note.untrusted_external,
            content_hash=digest,
            adversarial_flags=tuple(sorted(set(note.adversarial_flags) | set(flags))),
        )
        self._notes[enriched.evidence_id] = enriched
        return enriched

    def record_quote(self, quote: MarketQuote) -> MarketQuote:
        if not quote.provenance or not quote.timestamp_utc:
            raise ValueError("Market quote requires provenance and UTC timestamp")
        self._quotes[quote.instrument] = quote
        return quote

    def get_note(self, evidence_id: str) -> Optional[ResearchEvidence]:
        return self._notes.get(evidence_id)

    def get_quote(self, instrument: str) -> Optional[MarketQuote]:
        return self._quotes.get(instrument)

    def all_notes(self) -> Tuple[ResearchEvidence, ...]:
        return tuple(self._notes[k] for k in sorted(self._notes.keys()))

    def all_quotes(self) -> Tuple[MarketQuote, ...]:
        return tuple(self._quotes[k] for k in sorted(self._quotes.keys()))

    def flagged_notes(self) -> List[ResearchEvidence]:
        return [n for n in self.all_notes() if n.adversarial_flags]
