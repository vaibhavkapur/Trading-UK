"""Application orchestration service with correlation IDs, audit logging, golden-case checks, and drills."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence
import uuid

from ..adapters.json_loader import (
    compute_input_fingerprint,
    load_json_dataset,
    parse_normalized_dataset,
)
from ..adapters.reporters import (
    write_csv_reports,
    write_html_dashboard,
    write_json_report,
    write_markdown_report,
)
from ..domain.aggregator import (
    build_all_aggregations,
    build_venue_attribution,
    compare_schedules,
)
from ..domain.calculator import TCACalculator
from ..domain.config import TCAConfig
from ..domain.fx import FxConverter
from ..domain.market_data import MarketTapeIndex
from ..domain.models import DataQualityStatus, TCARunReport
from ..domain.reconciliation import reconcile_orders_and_fills
from ..domain.simulator import generate_failure_and_recovery_datasets
from ..ports import TCARepositoryPort


class TCAPipelineService:
    """High-level application service decoupling orchestration from CLI/HTTP transports."""

    def __init__(
        self,
        config: TCAConfig,
        store: Optional[TCARepositoryPort] = None,
    ) -> None:
        self._config = config
        self._store = store

    @property
    def config(self) -> TCAConfig:
        return self._config

    def run_from_payload(
        self,
        payload: Mapping[str, Any],
        *,
        run_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        schedule_a_id: Optional[str] = None,
        schedule_b_id: Optional[str] = None,
        extra_audit_notes: Sequence[str] = (),
    ) -> TCARunReport:
        now_utc = datetime.now(timezone.utc)
        resolved_run_id = run_id or f"tca-{now_utc.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
        resolved_corr_id = correlation_id or f"corr-{uuid.uuid4().hex[:12]}"
        input_fp = compute_input_fingerprint(payload)
        config_fp = self._config.fingerprint()

        if self._store is not None:
            self._store.record_audit_event(
                run_id=resolved_run_id,
                correlation_id=resolved_corr_id,
                event_type="RUN_STARTED",
                severity="INFO",
                details={
                    "dataset_name": payload.get("dataset_name", "inline_payload"),
                    "config_version": self._config.config_version,
                    "config_fingerprint": config_fp,
                    "input_fingerprint": input_fp,
                },
            )

        parents, fills, quotes, trades, fx_rates = parse_normalized_dataset(payload, self._config)
        reconciled_orders, global_issues = reconcile_orders_and_fills(parents, fills, self._config)

        tape = MarketTapeIndex(quotes=quotes, trades=trades, config=self._config)
        fx = FxConverter(rates=fx_rates, config=self._config)
        calc = TCACalculator(tape=tape, fx=fx, config=self._config)

        parent_results = tuple(calc.evaluate_order(rec) for rec in reconciled_orders)
        aggregations = build_all_aggregations(parent_results, self._config)
        venue_attribution = build_venue_attribution(parent_results, self._config)
        sched_comparison = compare_schedules(
            aggregations.get("schedule", ()),
            self._config,
            schedule_a_id=schedule_a_id,
            schedule_b_id=schedule_b_id,
        )

        summary_counts = {
            "total_orders": len(parent_results),
            "valid_orders": sum(1 for p in parent_results if p.status == DataQualityStatus.VALID),
            "degraded_orders": sum(1 for p in parent_results if p.status == DataQualityStatus.DEGRADED),
            "insufficient_data_orders": sum(
                1 for p in parent_results if p.status == DataQualityStatus.INSUFFICIENT_DATA
            ),
            "quarantined_orders": sum(1 for p in parent_results if p.status == DataQualityStatus.QUARANTINED),
            "total_child_fills": sum(len(p.child_metrics) for p in parent_results),
            "global_reconciliation_issues": len(global_issues),
        }

        audit_notes: List[str] = list(extra_audit_notes)
        for issue in global_issues:
            audit_notes.append(f"[{issue.severity}] {issue.code}: {issue.message}")
            if self._store is not None:
                self._store.record_audit_event(
                    run_id=resolved_run_id,
                    correlation_id=resolved_corr_id,
                    event_type=issue.code,
                    severity=issue.severity,
                    details=issue.to_dict(),
                )

        for p in parent_results:
            if p.status != DataQualityStatus.VALID and self._store is not None:
                self._store.record_audit_event(
                    run_id=resolved_run_id,
                    correlation_id=resolved_corr_id,
                    event_type="ORDER_QUALITY_FLAG",
                    severity="ERROR" if p.status == DataQualityStatus.QUARANTINED else "WARNING",
                    details={
                        "parent_order_id": p.parent_order_id,
                        "status": p.status.value,
                        "reason_codes": list(p.reason_codes),
                    },
                )

        report = TCARunReport(
            run_id=resolved_run_id,
            correlation_id=resolved_corr_id,
            created_at_utc=now_utc,
            config_version=self._config.config_version,
            config_fingerprint=config_fp,
            input_fingerprint=input_fp,
            reporting_currency=self._config.reporting_currency,
            parent_results=parent_results,
            aggregations=aggregations,
            venue_attribution=venue_attribution,
            schedule_comparison=sched_comparison,
            summary_counts=summary_counts,
            audit_notes=tuple(audit_notes),
        )

        if self._store is not None:
            self._store.save_run(report)
            self._store.record_audit_event(
                run_id=resolved_run_id,
                correlation_id=resolved_corr_id,
                event_type="RUN_COMPLETED",
                severity="INFO",
                details=summary_counts,
            )

        return report

    def run_from_json_file(
        self,
        dataset_path: Path,
        *,
        run_id: Optional[str] = None,
        correlation_id: Optional[str] = None,
        schedule_a_id: Optional[str] = None,
        schedule_b_id: Optional[str] = None,
    ) -> TCARunReport:
        payload = load_json_dataset(dataset_path)
        return self.run_from_payload(
            payload,
            run_id=run_id,
            correlation_id=correlation_id,
            schedule_a_id=schedule_a_id,
            schedule_b_id=schedule_b_id,
        )

    def export_report_bundle(self, report: TCARunReport, output_dir: Path) -> Dict[str, Path]:
        output_dir.mkdir(parents=True, exist_ok=True)
        paths: Dict[str, Path] = {
            "json_report": write_json_report(report, output_dir / "tca_report.json"),
            "markdown_report": write_markdown_report(report, output_dir / "tca_report.md"),
            "html_dashboard": write_html_dashboard(report, output_dir / "dashboard.html"),
        }
        paths.update(write_csv_reports(report, output_dir))
        return paths

    def verify_golden_cases(self, golden_fixture_path: Path) -> Dict[str, Any]:
        """Run golden-case fixtures and compare every computed metric against hand-calculated analytical truth."""
        raw = load_json_dataset(golden_fixture_path)
        expected_map: Dict[str, Dict[str, Any]] = raw.get("expected_results", {})
        report = self.run_from_payload(raw, run_id="golden-verification-run", correlation_id="corr-golden-cases")

        by_id = {p.parent_order_id: p for p in report.parent_results}
        checks: List[Dict[str, Any]] = []
        all_passed = True

        for order_id, exp in expected_map.items():
            actual = by_id.get(order_id)
            if actual is None:
                all_passed = False
                checks.append({"order_id": order_id, "passed": False, "error": "Missing parent order result"})
                continue

            mismatches: List[str] = []
            if "status" in exp and actual.status.value != exp["status"]:
                mismatches.append(f"status: got {actual.status.value}, expected {exp['status']}")

            is_m = actual.implementation_shortfall
            field_lookup = {
                "delay_cost_bps": (is_m.delay_cost_bps, self._config.bps_abs_tolerance),
                "execution_cost_bps": (is_m.execution_cost_bps, self._config.bps_abs_tolerance),
                "explicit_fees_bps": (is_m.explicit_fees_bps, self._config.bps_abs_tolerance),
                "opportunity_cost_bps": (is_m.opportunity_cost_bps, self._config.bps_abs_tolerance),
                "total_is_bps": (is_m.total_is_bps, self._config.bps_abs_tolerance),
                "arrival_slippage_bps": (actual.arrival_slippage_bps, self._config.bps_abs_tolerance),
                "vwap_slippage_bps": (actual.vwap_slippage_bps, self._config.bps_abs_tolerance),
                "twap_slippage_bps": (actual.twap_slippage_bps, self._config.bps_abs_tolerance),
                "close_slippage_bps": (actual.close_slippage_bps, self._config.bps_abs_tolerance),
                "total_is_reporting": (is_m.total_is_reporting, self._config.money_abs_tolerance),
                "benchmark_notional_reporting": (
                    is_m.benchmark_notional_reporting,
                    self._config.money_abs_tolerance,
                ),
            }
            for key, (got_val, tol) in field_lookup.items():
                if key not in exp:
                    continue
                exp_val = exp[key]
                if exp_val is None:
                    if got_val is not None:
                        mismatches.append(f"{key}: got {got_val}, expected None")
                else:
                    exp_dec = Decimal(str(exp_val))
                    if got_val is None or abs(got_val - exp_dec) > tol:
                        mismatches.append(f"{key}: got {got_val}, expected {exp_dec} (tol {tol})")

            for req_reason in exp.get("required_reason_codes", []):
                if req_reason not in actual.reason_codes:
                    mismatches.append(f"missing reason_code {req_reason!r} in {actual.reason_codes}")

            passed = len(mismatches) == 0
            if not passed:
                all_passed = False
            checks.append(
                {
                    "order_id": order_id,
                    "description": exp.get("description", ""),
                    "passed": passed,
                    "status": actual.status.value,
                    "total_is_bps": str(is_m.total_is_bps) if is_m.total_is_bps is not None else None,
                    "mismatches": mismatches,
                }
            )

        return {
            "passed": all_passed,
            "run_id": report.run_id,
            "correlation_id": report.correlation_id,
            "config_fingerprint": report.config_fingerprint,
            "checked_orders": len(checks),
            "checks": checks,
            "report": report,
        }

    def run_failure_and_recovery_drill(self, output_dir: Path) -> Dict[str, Any]:
        """Execute a documented failure-and-recovery scenario demonstrating fault containment and clean replay."""
        faulty, remediated = generate_failure_and_recovery_datasets()
        drill_corr = f"corr-drill-{uuid.uuid4().hex[:8]}"

        faulty_report = self.run_from_payload(
            faulty,
            run_id="drill-phase1-degraded",
            correlation_id=drill_corr,
            extra_audit_notes=("Phase 1 of incident drill: degraded market tape, duplicate drop-copy, missing FX.",),
        )
        remediated_report = self.run_from_payload(
            remediated,
            run_id="drill-phase2-remediated",
            correlation_id=drill_corr,
            extra_audit_notes=("Phase 2 of incident drill: tape backfilled, FX loaded, clean drop-copy replayed.",),
        )

        summary = {
            "correlation_id": drill_corr,
            "phase1_degraded": {
                "run_id": faulty_report.run_id,
                "summary_counts": faulty_report.summary_counts,
                "orders": [
                    {
                        "parent_order_id": p.parent_order_id,
                        "status": p.status.value,
                        "filled_qty": str(p.filled_qty),
                        "total_is_bps": str(p.implementation_shortfall.total_is_bps)
                        if p.implementation_shortfall.total_is_bps is not None
                        else None,
                        "reason_codes": list(p.reason_codes),
                    }
                    for p in faulty_report.parent_results
                ],
            },
            "phase2_remediated": {
                "run_id": remediated_report.run_id,
                "summary_counts": remediated_report.summary_counts,
                "orders": [
                    {
                        "parent_order_id": p.parent_order_id,
                        "status": p.status.value,
                        "filled_qty": str(p.filled_qty),
                        "total_is_bps": str(p.implementation_shortfall.total_is_bps)
                        if p.implementation_shortfall.total_is_bps is not None
                        else None,
                        "reason_codes": list(p.reason_codes),
                    }
                    for p in remediated_report.parent_results
                ],
            },
        }

        output_dir.mkdir(parents=True, exist_ok=True)
        drill_path = output_dir / "failure_recovery_drill.json"
        drill_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        summary["artifact_path"] = str(drill_path)
        return summary
