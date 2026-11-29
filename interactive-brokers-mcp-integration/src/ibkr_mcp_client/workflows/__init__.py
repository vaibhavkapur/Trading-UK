"""Domain workflows: portfolio analytics, timestamped research, and paper-only rebalance proposals."""

from __future__ import annotations

from ibkr_mcp_client.workflows.analytics import analyze_portfolio
from ibkr_mcp_client.workflows.rebalance import (
    PolicyViolationError,
    ReconciliationRequiredError,
    generate_paper_rebalance_proposal,
)
from ibkr_mcp_client.workflows.research import ResearchReport, run_research_workflow

__all__ = [
    "analyze_portfolio",
    "ResearchReport",
    "run_research_workflow",
    "PolicyViolationError",
    "ReconciliationRequiredError",
    "generate_paper_rebalance_proposal",
]
