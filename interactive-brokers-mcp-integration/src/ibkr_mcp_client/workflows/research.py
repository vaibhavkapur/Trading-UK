"""Timestamped security research workflow with prompt-injection quarantine."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Sequence, Tuple

from ibkr_mcp_client.adapters.portfolio_research import ReadOnlyPortfolioResearchAdapter
from ibkr_mcp_client.models import ProvenanceCitation, QuarantinedToolItem, ResearchItem
from ibkr_mcp_client.security.auth import AuthSession


@dataclass(frozen=True)
class ResearchReport:
    requested_symbols: Tuple[str, ...]
    accepted_items: Tuple[ResearchItem, ...]
    quarantined_items: Tuple[QuarantinedToolItem, ...]
    citation: ProvenanceCitation


def run_research_workflow(
    adapter: ReadOnlyPortfolioResearchAdapter,
    symbols: Sequence[str],
    session: Optional[AuthSession],
) -> ResearchReport:
    """Fetch read-only research notes with timestamped citations and quarantine injected items."""
    ordered = tuple(sorted(set(symbols)))
    accepted, quarantined, citation = adapter.fetch_research(ordered, session)
    return ResearchReport(
        requested_symbols=ordered,
        accepted_items=accepted,
        quarantined_items=quarantined,
        citation=citation,
    )
