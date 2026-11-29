"""Performance analytics, walk-forward validation, cost sensitivity, and experiment registry."""

from __future__ import annotations

from ftse_quant.analytics.metrics import (
    BenchmarkComparison,
    DrawdownEpisode,
    PerformanceMetrics,
    compare_to_benchmark,
    compute_drawdown_episodes,
    compute_performance_metrics,
)

__all__ = [
    "BenchmarkComparison",
    "ChronologicalSplitReport",
    "CostSensitivityRow",
    "DrawdownEpisode",
    "ExperimentRegistry",
    "PerformanceMetrics",
    "PublishedArtifacts",
    "WalkForwardFoldResult",
    "WalkForwardReport",
    "compare_to_benchmark",
    "compute_drawdown_episodes",
    "compute_performance_metrics",
    "run_chronological_split",
    "run_cost_sensitivity",
    "run_walk_forward",
]


def __getattr__(name: str):  # pragma: no cover - lazy re-export avoids circular import with engine
    if name in ("ExperimentRegistry", "PublishedArtifacts"):
        from ftse_quant.analytics import registry

        return getattr(registry, name)
    if name in (
        "ChronologicalSplitReport",
        "CostSensitivityRow",
        "WalkForwardFoldResult",
        "WalkForwardReport",
        "run_chronological_split",
        "run_cost_sensitivity",
        "run_walk_forward",
    ):
        from ftse_quant.analytics import walk_forward

        return getattr(walk_forward, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
