"""Wall-clock latency and exact Decimal token/cost tracking for multi-agent stages."""

from __future__ import annotations

import time
from contextlib import contextmanager
from decimal import Decimal
from typing import Iterator, List

from investment_research.models import (
    CostModelConfig,
    RunTelemetry,
    StageTelemetry,
    round_cost,
)


def estimate_tokens(text: str) -> int:
    """Deterministic lightweight token approximation (~4 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


class TelemetryTracker:
    """Tracks per-stage wall-clock latency (ms) and exact Decimal cost estimates."""

    def __init__(self, cost_model: CostModelConfig) -> None:
        self._cost_model = cost_model
        self._stages: List[StageTelemetry] = []
        self._run_start_ns: int = time.perf_counter_ns()

    def record_stage(
        self,
        stage_name: str,
        elapsed_ns: int,
        input_tokens_est: int,
        output_tokens_est: int,
    ) -> StageTelemetry:
        latency_ms = (Decimal(elapsed_ns) / Decimal("1000000")).quantize(Decimal("0.001"))
        in_k = Decimal(input_tokens_est) / Decimal("1000")
        out_k = Decimal(output_tokens_est) / Decimal("1000")

        actual_cost = round_cost(
            in_k * self._cost_model.input_cost_per_1k_tokens_gbp
            + out_k * self._cost_model.output_cost_per_1k_tokens_gbp
        )
        simulated_cost = round_cost(
            in_k * self._cost_model.simulated_llm_input_per_1k_gbp
            + out_k * self._cost_model.simulated_llm_output_per_1k_gbp
        )

        record = StageTelemetry(
            stage_name=stage_name,
            latency_ms=latency_ms,
            input_tokens_est=input_tokens_est,
            output_tokens_est=output_tokens_est,
            actual_cost_gbp=actual_cost,
            simulated_llm_cost_gbp=simulated_cost,
        )
        self._stages.append(record)
        return record

    @contextmanager
    def measure(self, stage_name: str) -> Iterator[dict]:
        ctx = {"input_tokens": 0, "output_tokens": 0}
        start_ns = time.perf_counter_ns()
        try:
            yield ctx
        finally:
            elapsed_ns = time.perf_counter_ns() - start_ns
            self.record_stage(
                stage_name=stage_name,
                elapsed_ns=elapsed_ns,
                input_tokens_est=int(ctx["input_tokens"]),
                output_tokens_est=int(ctx["output_tokens"]),
            )

    def finalize(self) -> RunTelemetry:
        total_elapsed_ns = time.perf_counter_ns() - self._run_start_ns
        total_ms = (Decimal(total_elapsed_ns) / Decimal("1000000")).quantize(Decimal("0.001"))
        total_in = sum(s.input_tokens_est for s in self._stages)
        total_out = sum(s.output_tokens_est for s in self._stages)
        total_actual = round_cost(sum((s.actual_cost_gbp for s in self._stages), Decimal("0")))
        total_sim = round_cost(sum((s.simulated_llm_cost_gbp for s in self._stages), Decimal("0")))
        return RunTelemetry(
            total_latency_ms=total_ms,
            total_input_tokens_est=total_in,
            total_output_tokens_est=total_out,
            total_actual_cost_gbp=total_actual,
            total_simulated_llm_cost_gbp=total_sim,
            stages=tuple(self._stages),
        )
