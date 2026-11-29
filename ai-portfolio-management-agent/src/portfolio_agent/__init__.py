"""AI Portfolio Management Agent — deterministic GBP portfolio analysis and rebalance assistant."""

from portfolio_agent.audit import AuditLogger, generate_rebalance_proposal
from portfolio_agent.baselines import compute_equal_weight_allocation, evaluate_strategy_summary
from portfolio_agent.io_loader import (
    load_market_data_file,
    load_policy_file,
    load_portfolio_file,
    load_scenarios_file,
)
from portfolio_agent.llm import DeterministicNarrator, NarrativeGuard, OpenAICompatibleNarrator
from portfolio_agent.optimizer import optimize_rebalance
from portfolio_agent.risk import compute_risk_metrics, evaluate_constraints
from portfolio_agent.scenarios import run_scenario_suite
from portfolio_agent.valuation import evaluate_portfolio_valuation

__all__ = [
    "AuditLogger",
    "DeterministicNarrator",
    "NarrativeGuard",
    "OpenAICompatibleNarrator",
    "compute_equal_weight_allocation",
    "compute_risk_metrics",
    "evaluate_constraints",
    "evaluate_portfolio_valuation",
    "evaluate_strategy_summary",
    "generate_rebalance_proposal",
    "load_market_data_file",
    "load_policy_file",
    "load_portfolio_file",
    "load_scenarios_file",
    "optimize_rebalance",
    "run_scenario_suite",
]
