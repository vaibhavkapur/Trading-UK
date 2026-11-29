"""Benchmark verification, QuantLib live cross-check adapter, and local timing runner."""

from options_engine.benchmarks.quantlib_crosscheck import (
    BenchmarkCaseResult,
    BenchmarkSuiteReport,
    TimingBenchmarkResult,
    has_quantlib,
    run_benchmark_suite,
    run_local_timing_benchmark,
)

__all__ = [
    "has_quantlib",
    "BenchmarkCaseResult",
    "BenchmarkSuiteReport",
    "TimingBenchmarkResult",
    "run_benchmark_suite",
    "run_local_timing_benchmark",
]
